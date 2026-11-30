"""The app's state and everything it does, behind the UI.

The UI calls the action methods (add_device, start_ring, send_chat, ...) and polls
snapshot(), which returns plain data ready to show. Slow work (SSH, starting the ring,
chat, benchmarks, model copies) runs in background threads; every change bumps
`version`, so the UI only redraws when something changed.
"""

import json
import re
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import models as model_lib
from . import ring as ring_lib
from .devices import Probe, parse_probe, probe_command, sh_path
from .ssh import Connection, SSHError, app_dir

# the data pipeline's log parsers (pipeline/prima_pipeline), shared with the benchmarks
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pipeline"))
from prima_pipeline import parse_log, prompts, stages  # noqa: E402

BUILD_STEPS = ("# on the device, after installing the dependencies listed in the README\n"
               "git clone https://github.com/UofT-CSC490-F2026/prima-batched.git ~/prima.cpp\n"
               "cd ~/prima.cpp && make -j\n"
               "# rank 0 runs Halda, which needs HiGHS:\n"
               "make USE_HIGHS=1 -j")
START_TIMEOUT = 15 * 60   # seconds for a ring to come up (big models load slowly from disk)
BENCH_TIMEOUT = 60 * 60


HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")


class _Cancelled(Exception):
    """Stop was pressed during a benchmark."""


@dataclass
class Device:
    id: str
    label: str
    host: str
    user: str
    port: int = 22
    prima_dir: str = "~/prima.cpp"
    models_dir: str = "~/models"
    status: str = "new"   # new, checking, ready, noprima, unreachable, windows
    error: str = ""
    probe: Probe = field(default_factory=Probe)
    show_build: bool = False

    def saved(self):
        return {k: getattr(self, k) for k in ("id", "label", "host", "user", "port", "prima_dir", "models_dir")}

    def remote(self, path):
        """An absolute path for SFTP (which doesn't expand ~)."""
        if path.startswith("~/") and self.probe.home:
            return self.probe.home.rstrip("/") + path[1:]
        return path


class Controller:
    def __init__(self, demo=False, state_file=None):
        self.lock = threading.RLock()
        self.version = 0
        self.demo = demo
        if demo:
            from . import demo as demo_lib
            self.cluster = demo_lib.Cluster()
            from .demo import FakeConnection, FakeHttp
            self._connect = lambda d: FakeConnection(self.cluster, d.host, d.user, d.port)
            self.http = FakeHttp(self.cluster)
        else:
            from .chat import Http
            self._connect = lambda d: Connection(d.host, d.user, d.port)
            self.http = Http()
        self.state_file = Path(state_file) if state_file else (None if demo else app_dir() / "state.json")
        self.conns = {}
        self.devices = []
        self.selected = set()
        self.order = []
        self.model_file = model_lib.PRESETS[0].file
        self.extra_models = []          # Model objects added by the user
        self.split_mode = "manual"
        self.windows = {}
        self.pipelining = True
        self.chunk = 512
        self.depth = 8
        self.ctx = 4096
        self.extra_args = ""
        self.add_msg = None
        self.model_msg = None
        self.chat_msg = None
        self.copy = None                # {file, pct, label, error}
        self.ring = {"status": "idle", "members": [], "settings": None, "halda": None, "measured": None, "error": ""}
        self.log = deque(maxlen=400)
        self.chat_messages = []
        self.chat_busy = False
        self.chat_stop = threading.Event()
        self.bench = {"busy": False, "line": "", "pct": 0, "msg": "", "result": None}
        self.bench_cancel = threading.Event()   # set by Stop: the benchmark ends and doesn't restart the ring
        # rank 0's log from each benchmark run, kept here because the next start overwrites it on the device
        self.bench_dir = None if demo else app_dir() / "benchmarks"
        self._ring_gen = 0              # bumps when a ring is started or stopped
        self._load()
        if demo:
            self._demo_devices()
        for d in self.devices:
            self.check(d.id)

    # ------------------------------------------------------------- persistence
    def _load(self):
        if not self.state_file or not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return
        self.devices = [Device(**d) for d in data.get("devices", [])]
        self.selected = set(data.get("selected", []))
        self.order = data.get("order", [])
        s = data.get("settings", {})
        self.model_file = s.get("model_file", self.model_file)
        self.extra_models = [model_lib.Model(**m) for m in s.get("extra_models", [])]
        self.split_mode = s.get("split_mode", self.split_mode)
        self.windows = s.get("windows", {})
        self.pipelining = s.get("pipelining", True)
        self.chunk = s.get("chunk", 512)
        self.depth = s.get("depth", 8)
        self.ctx = s.get("ctx", 4096)
        self.extra_args = s.get("extra_args", "")

    def _save(self):
        if not self.state_file:
            return
        data = {"devices": [d.saved() for d in self.devices], "selected": sorted(self.selected), "order": self.order,
                "settings": {"model_file": self.model_file, "extra_models": [asdict(m) for m in self.extra_models],
                             "split_mode": self.split_mode, "windows": self.windows, "pipelining": self.pipelining,
                             "chunk": self.chunk, "depth": self.depth, "ctx": self.ctx, "extra_args": self.extra_args}}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(self.state_file)

    def _demo_devices(self):
        from .demo import DEVICES
        if self.devices:
            return
        for host, d in DEVICES.items():
            self.devices.append(Device(id=uuid.uuid4().hex[:8], label=d["label"], host=host, user=d["user"], port=d.get("port", 22)))
        self.selected = {d.id for d in self.devices if d.label in ("Ubuntu desktop", "MacBook Air", "ThinkPad", "Android phone")}

    def _changed(self, save=False):
        with self.lock:
            self.version += 1
            if save:
                self._save()

    def _log(self, line):
        with self.lock:
            self.log.append(time.strftime("%H:%M:%S ") + line)
            self.version += 1

    def _conn(self, d):
        with self.lock:
            key = (d.host, d.user, d.port)
            if key not in self.conns:
                self.conns[key] = self._connect(d)
            return self.conns[key]

    def _device(self, device_id):
        return next((d for d in self.devices if d.id == device_id), None)

    def _thread(self, fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    # ------------------------------------------------------------- devices
    def add_device(self, host, user, port, prima_dir="~/prima.cpp", models_dir="~/models", label=""):
        host, user = (host or "").strip(), (user or "").strip()
        ip = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})", host)
        if not (ip and all(int(n) <= 255 for n in ip.groups())) and not (not ip and HOST_RE.match(host)):
            return self._msg("add_msg", "Enter an IP address like 192.168.1.50, or a host name.", False)
        if not user or not re.fullmatch(r"[\w.-]+", user):
            return self._msg("add_msg", "Enter the SSH user on that device.", False)
        try:
            port = int(port)
            assert 1 <= port <= 65535
        except (TypeError, ValueError, AssertionError):
            return self._msg("add_msg", "The SSH port must be a number from 1 to 65535.", False)
        with self.lock:
            if any(d.host == host and d.port == port for d in self.devices):
                return self._msg("add_msg", f"{host} is already in the list.", False)
            d = Device(id=uuid.uuid4().hex[:8], label=(label or "").strip() or host, host=host, user=user, port=port,
                       prima_dir=(prima_dir or "").strip() or "~/prima.cpp", models_dir=(models_dir or "").strip() or "~/models")
            self.devices.append(d)
            self.selected.add(d.id)
        self._msg("add_msg", f"Connecting to {user}@{host} over SSH...", True)
        self._changed(save=True)
        self.check(d.id)
        return True

    def remove_device(self, device_id):
        with self.lock:
            if self.ring["status"] in ("starting", "running") and any(m["id"] == device_id for m in self.ring["members"]):
                return self._msg("add_msg", "Stop the ring before removing a device that's in it.", False)
            self.devices = [d for d in self.devices if d.id != device_id]
            self.selected.discard(device_id)
        self._changed(save=True)
        return True

    def rename_device(self, device_id, label):
        d = self._device(device_id)
        if d and label.strip():
            d.label = label.strip()[:40]
            self._changed(save=True)

    def toggle_build_steps(self, device_id):
        d = self._device(device_id)
        if d:
            d.show_build = not d.show_build
            self._changed()

    def check(self, device_id):
        d = self._device(device_id)
        if not d or d.status == "checking":
            return
        d.status, d.error = "checking", ""
        self._changed()
        self._thread(self._check, d)

    def check_all(self):
        for d in list(self.devices):
            self.check(d.id)

    def _check(self, d):
        try:
            code, out, err = self._conn(d).run(probe_command(d.prima_dir, d.models_dir), timeout=30)
            p = parse_probe(out, err)
            d.probe = p
            if p.windows:
                d.status = "windows"
            elif not p.ok:
                d.status, d.error = "unreachable", (err.strip() or "the device check didn't finish")[:200]
            elif not p.prima:
                d.status = "noprima"
            else:
                d.status = "ready"
        except SSHError as e:
            d.status, d.error = "unreachable", str(e)
        self._changed()

    def set_selected(self, device_id, on):
        with self.lock:
            (self.selected.add if on else self.selected.discard)(device_id)
        self._changed(save=True)

    # ------------------------------------------------------------- ring set-up
    def ready_selected(self):
        return [d for d in self.devices if d.status == "ready" and d.id in self.selected]

    def ring_devices(self):
        sel = self.ready_selected()
        ids = [d.id for d in sel]
        order = [i for i in self.order if i in ids] + [i for i in ids if i not in self.order]
        return [next(d for d in sel if d.id == i) for i in order]

    def move(self, device_id, step):
        ring = [d.id for d in self.ring_devices()]
        if device_id not in ring:
            return
        i = ring.index(device_id)
        j = i + int(step)
        if 0 <= j < len(ring):
            ring[i], ring[j] = ring[j], ring[i]
            self.order = ring + [x for x in self.order if x not in ring]
            self._changed(save=True)

    def all_models(self):
        seen = {m.file: m for m in model_lib.PRESETS}
        for m in self.extra_models:
            seen.setdefault(m.file, m)
        for d in self.devices:
            for f in d.probe.models:
                seen.setdefault(f, model_lib.for_file(f))
        return list(seen.values())

    def current_model(self):
        return next((m for m in self.all_models() if m.file == self.model_file), model_lib.PRESETS[0])

    def set_model(self, file):
        self.model_file = file
        self._changed(save=True)

    def add_model(self, spec):
        try:
            m = model_lib.resolve(spec)
        except ValueError as e:
            return self._msg("model_msg", str(e), False)
        if m.file not in {x.file for x in self.all_models()}:
            self.extra_models.append(m)
        self.model_file = m.file
        self._msg("model_msg", f"Added {m.file}. Press Download to fetch it on each device that's missing it.", True)
        self._changed(save=True)
        return True

    def set_split_mode(self, mode):
        if mode in ("halda", "manual"):
            self.split_mode = mode
            self._changed(save=True)

    def set_window(self, device_id, value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            v = 0
        self.windows[device_id] = max(0, min(999, v))
        self._changed(save=True)

    def window_for(self, d):
        return self.windows.get(d.id, 4)

    def set_option(self, name, value):
        try:
            self._set_option(name, value)
        except (TypeError, ValueError):
            pass
        self._changed(save=True)

    def _set_option(self, name, value):
        if name == "pipelining":
            self.pipelining = bool(value)
        elif name == "chunk" and int(value) in (32, 64, 128, 256, 512, 1024, 2048):
            self.chunk = int(value)
        elif name == "depth" and 1 <= int(value) <= 64:
            self.depth = int(value)
        elif name == "ctx" and 512 <= int(value) <= 131072:
            self.ctx = int(value)
        elif name == "extra_args":
            self.extra_args = str(value)[:500]

    def settings(self):
        ring = self.ring_devices()
        return ring_lib.RingSettings(
            model_file=self.model_file,
            layer_window=[self.window_for(d) for d in ring] if self.split_mode == "manual" else None,
            pipelining=self.pipelining, chunk=self.chunk, depth=self.depth, ctx=self.ctx, extra_args=self.extra_args)

    def members(self, ring):
        return [ring_lib.Member(host=d.host, prima_dir=d.prima_dir, models_dir=d.models_dir, cores=d.probe.cores) for d in ring]

    def start_problems(self):
        ring = self.ring_devices()
        model = self.current_model()
        if not ring:
            return "No devices selected."
        if problem := ring_lib.extra_args_problem(self.extra_args):
            return problem
        missing = [d.label for d in ring if model.file not in d.probe.models]
        if missing:
            return f"{model.label} is missing on {', '.join(missing)}."
        if not ring[0].probe.prima_server:
            return (f"{ring[0].label} is rank 0, which runs the chat server, but llama-server isn't built there "
                    f"(make llama-server). Build it, or move a device that has it to rank 0.")
        if self.split_mode == "halda" and not ring[0].probe.highs:
            return f"Halda runs on rank 0, which needs prima.cpp built with HiGHS; {ring[0].label} doesn't have it."
        if self.split_mode == "manual" and any(self.window_for(d) < 1 for d in ring):
            return "Every device needs at least 1 layer."
        if self.copy and not self.copy.get("error") and self.copy.get("pct", 0) < 100:
            return "Wait for the model copy to finish."
        if self.bench["busy"]:
            return "A benchmark is running."
        return ""

    # ------------------------------------------------------------- model copies
    def copy_model(self, file):
        ring = self.ring_devices()
        model = next((m for m in self.all_models() if m.file == file), None)
        targets = [d for d in ring if file not in d.probe.models]
        if not model or not targets or (self.copy and self.copy.get("pct", 0) < 100 and not self.copy.get("error")):
            return False
        source = next((d for d in ring if file in d.probe.models), None)
        how = "download" if model.url else "relay"
        if how == "relay" and not source:
            return self._msg("model_msg", "No device has this file and there's no download link for it.", False)
        self.copy = {"file": file, "pct": 0, "how": how, "error": "", "targets": [d.id for d in targets]}
        self._changed()
        self._thread(self._download if how == "download" else self._relay, model, targets, source)
        return True

    def upload_model(self, path, expected_file=""):
        """Copy a .gguf on this computer to every device in the ring that's missing it (SFTP,
        what scp would do). With expected_file, the file must be that model's file."""
        local = Path(str(path or "").strip().strip('"'))
        name = local.name
        if not str(path or "").strip():
            return self._msg("model_msg", "No file chosen.", False)
        if not model_lib.SAFE_FILE.match(name):
            return self._msg("model_msg", f"Pick a .gguf model file ({name or 'no file name'} isn't one).", False)
        if expected_file and name != expected_file:
            return self._msg("model_msg", f"That file is {name}, but this model is {expected_file}. "
                                          "Every device needs the same file name.", False)
        if not local.is_file():
            return self._msg("model_msg", f"Can't find {local} on this computer.", False)
        ring = self.ring_devices()
        if not ring:
            return self._msg("model_msg", "Pick devices first: the file goes to the devices in the ring.", False)
        if self.copy and self.copy.get("pct", 0) < 100 and not self.copy.get("error"):
            return self._msg("model_msg", "Wait for the current copy to finish.", False)
        model = next((m for m in self.all_models() if m.file == name), None) or model_lib.for_file(name)
        if model.file not in {m.file for m in self.all_models()}:
            self.extra_models.append(model)
        self.model_file = model.file
        targets = [d for d in ring if model.file not in d.probe.models]
        if not targets:
            self._msg("model_msg", f"Every device in the ring already has {model.file}.", True)
            self._changed(save=True)
            return True
        self.copy = {"file": model.file, "pct": 0, "how": "upload", "error": "", "targets": [d.id for d in targets]}
        self.model_msg = None
        self._changed(save=True)
        self._thread(self._upload, model, targets, local)
        return True

    def _upload(self, model, targets, local):
        """SFTP the file from this computer to each target, as .part, then rename it."""
        try:
            for k, d in enumerate(targets):
                def cb(sent, total, k=k):
                    self.copy["pct"] = min(99, int((k + (sent / total if total else 0)) / len(targets) * 100))
                    self._changed()
                final = f"{d.models_dir.rstrip('/')}/{model.file}"
                self._conn(d).run(f"mkdir -p {sh_path(d.models_dir)}")
                self._log(f"[{d.label}] uploading {model.file} from this computer")
                self._conn(d).put(local, d.remote(final + ".part"), cb)
                code, _, err = self._conn(d).run(f"mv {sh_path(final + '.part')} {sh_path(final)}")
                if code:
                    raise SSHError(f"{d.label}: couldn't move the file into place: {err.strip()}")
                self._log(f"[{d.label}] {model.file} uploaded")
        except (SSHError, OSError) as e:
            self.copy["error"] = str(e)
        self._finish_copy(targets)

    def _download(self, model, targets, _source):
        size = self._remote_size(model.url)
        jobs = {}
        try:
            if "'" in model.url or '"' in model.url or "`" in model.url or "$" in model.url:
                raise SSHError("unsafe characters in the download link")
            for d in targets:
                final = f"{d.models_dir.rstrip('/')}/{model.file}"
                cmd = (f"mkdir -p {sh_path(d.models_dir)} {sh_path(ring_lib.STATE_DIR)} && cd {sh_path(d.models_dir)} && "
                       f"nohup sh -c '(curl -L --fail -s -o {model.file}.part \"{model.url}\" || "
                       f"wget -q -O {model.file}.part \"{model.url}\") && mv {model.file}.part {model.file}' "
                       f"> {sh_path(ring_lib.STATE_DIR + '/download.log')} 2>&1 < /dev/null & echo $!")
                self._conn(d).run(cmd)
                jobs[d.id] = (sh_path(final + ".part"), sh_path(final))
                self._log(f"[{d.label}] downloading {model.file}")
            done = set()
            started = time.time()
            while len(done) < len(jobs):
                total = 0.0
                for d in targets:
                    if d.id in done:
                        total += 1
                        continue
                    part_q, final_q = jobs[d.id]
                    _, out, _ = self._conn(d).run(f"wc -c < {part_q} 2>/dev/null || (test -f {final_q} && echo done) || echo missing")
                    out = out.strip()
                    if out == "done":
                        done.add(d.id)
                        total += 1
                        self._log(f"[{d.label}] {model.file} downloaded")
                    elif out == "missing" and time.time() - started > 20:
                        raise SSHError(f"the download on {d.label} stopped; see ~/.prima-control/download.log there")
                    elif out.isdigit() and size:
                        total += min(1.0, int(out) / size)
                self.copy["pct"] = min(99, int(total / len(jobs) * 100))  # 100 only once re-checked
                self._changed()
                time.sleep(1)
        except SSHError as e:
            self.copy["error"] = str(e)
        self._finish_copy(targets)

    def _relay(self, model, targets, source):
        """No download link: copy the file through this laptop (SFTP down, then up)."""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                local = Path(tmp) / model.file
                steps = 1 + len(targets)

                def progress(k):
                    def cb(sent, total):
                        self.copy["pct"] = int((k + (sent / total if total else 0)) / steps * 100)
                        self._changed()
                    return cb
                self._conn(source).get(source.remote(f"{source.models_dir.rstrip('/')}/{model.file}"), local, progress(0))
                for k, d in enumerate(targets, 1):
                    self._conn(d).run(f"mkdir -p {sh_path(d.models_dir)}")
                    self._conn(d).put(local, d.remote(f"{d.models_dir.rstrip('/')}/{model.file}"), progress(k))
                    self._log(f"[{d.label}] copied {model.file} from {source.label}")
        except (SSHError, OSError) as e:
            self.copy["error"] = str(e)
        self._finish_copy(targets)

    def _finish_copy(self, targets):
        # re-check the devices first, so their model lists are fresh by the time the copy shows as done
        for d in targets:
            d.status = "new"
            self.check(d.id)
        if not self.copy.get("error"):
            self.copy["pct"] = 100
        self._changed()

    def _remote_size(self, url):
        if self.demo:
            return 4_900_000_000
        try:
            import httpx
            r = httpx.head(url, follow_redirects=True, timeout=15)
            return int(r.headers.get("content-length", 0)) or None
        except Exception:
            return None

    # ------------------------------------------------------------- the ring
    def start_ring(self):
        """Start the ring with the current settings. A ring that is already running or
        starting is stopped first, so Start also means "restart with these settings"."""
        problem = self.start_problems()
        if problem:
            return self._msg("model_msg", problem, False)
        ring = self.ring_devices()
        settings = self.settings()
        with self.lock:
            # the ring being replaced: its processes are stopped before the new one starts
            old = [(d, m["pid"]) for m in self.ring["members"] if m.get("pid") and (d := self._device(m["id"]))]
            self._ring_gen += 1
            gen = self._ring_gen
            self.ring = {"status": "starting", "settings": settings, "halda": None, "measured": None, "error": "",
                         "started": time.time(), "members": [
                             {"id": d.id, "label": d.label, "host": d.host, "pid": None, "stage": 0, "window": None, "error": ""}
                             for d in ring]}
            self.chat_stop.set()
        if old:
            self._log("stopping the running ring first")
        self._log(f"starting {settings.model_file} on {len(ring)} devices" +
                  (", Halda picks the split" if settings.layer_window is None else ", split " + ",".join(map(str, settings.layer_window))) +
                  (f", pipelining on (-ub {settings.chunk})" if settings.pipelining else f", pipelining off (-ub {settings.chunk})"))
        self._thread(self._run_ring, gen, ring, settings, "server", old)
        return True

    def _free_ports(self, gen, ring, settings):
        """Before any rank starts: on every device, stop prima.cpp left running from before (a
        closed app, a crash, or a ring started by hand), which would otherwise make the new
        ring fail with "Address already in use". Another program on a port stops the start."""
        extra = settings.extra_args or ""
        data = re.search(r"--data-port[ =](\d+)", extra)
        signal = re.search(r"--signal-port[ =](\d+)", extra)
        for i, d in enumerate(ring):
            if gen != self._ring_gen:
                return False
            cmd = ring_lib.free_ports_command(i, int(data[1]) if data else 9000, int(signal[1]) if signal else 10000)
            _, out, _ = self._conn(d).run(cmd, timeout=30)
            freed, busy = ring_lib.parse_free_ports(out)
            if freed:
                self._log(f"[{d.label}] stopped prima.cpp left running from before (pid {', '.join(freed)})")
            if busy:
                port, program = busy[0]
                raise SSHError(f"{d.label}: port {port} is in use by {program}, so prima.cpp can't start there. "
                               "Close that program, or choose other ports with --data-port and --signal-port "
                               "in Extra prima.cpp flags.")
        return True

    def _launch(self, gen, ring, settings, mode, **kw):
        """Free the ports, then start every rank (workers first, then rank 0), recording pids.
        Returns False if the ring was stopped meanwhile."""
        if not self._free_ports(gen, ring, settings):
            return False
        members = self.members(ring)
        for i in list(range(1, len(ring))) + [0]:
            if gen != self._ring_gen:
                return False
            d = ring[i]
            m = self.ring["members"][i]
            cmd = ring_lib.launch_command(members, i, settings, mode, **kw)
            _, out, err = self._conn(d).run(cmd)
            pid = out.strip().splitlines()[-1] if out.strip() else ""
            if not pid.isdigit():
                raise SSHError(f"{d.label}: couldn't start prima.cpp: {(err or out).strip()[:200]}")
            m["pid"], m["stage"] = int(pid), max(m["stage"], 2)
            self._log(f"[{d.label}] started {'llama-server' if (i == 0 and mode == 'server') else 'llama-cli'} --rank {i} (pid {pid})")
        return True

    def _poll(self, ring, mode):
        """One look at every rank: alive, its log, and rank 0's health. Returns (all loaded, failed member)."""
        loaded = True
        for i, d in enumerate(ring):
            m = self.ring["members"][i]
            conn = self._conn(d)
            _, alive, _ = conn.run(ring_lib.alive_command(m["pid"]))
            _, text, _ = conn.run(ring_lib.tail_command(i))
            st = ring_lib.log_status(text)
            if st["window"] and m["window"] is None:
                m["window"] = st["window"]
                m["stage"] = 3
                self._log(f"[{d.label}] Using window size: {st['window']}, GPU layers: 0")
            if i == 0 and self.ring["halda"] is None and parse_log.ALLOCATION in text:
                self._read_halda(ring, text)
            if st["left_out"]:  # Halda gave it no layers and it exited: the ring goes on without it
                if not m.get("left_out"):
                    m["left_out"], m["stage"] = True, 3
                    self._log(f"[{d.label}] Halda gave this device no layers, so it left the ring")
                continue
            if alive.strip() != "alive" and not (i == 0 and mode == "cli" and m["window"]):
                m["error"] = st["error"] or "prima.cpp exited; see ~/.prima-control/rank%d.log on the device" % i
                return False, m
            if m["window"] is None:
                loaded = False
        return loaded, None

    def _read_halda(self, ring, text):
        log = parse_log.parse(text)
        if not log["halda"]:
            return
        split = [log["halda"].get(i, (0, 0))[0] for i in range(len(ring))]
        rows = []
        for i, d in enumerate(ring):
            props = log["devices"].get(i, {})
            rows.append({"label": d.label, "gflops": props.get("CPU flops (Q4K x F32, GFLOPS)", "-"),
                         "mem": props.get("Physical Mem Available (GiB)", "-"),
                         "disk": props.get("Disk Read Seq Speed (GB/s)", "-"), "layers": str(split[i])})
        self.ring["halda"] = split
        self.ring["measured"] = rows
        self._log(f"[{ring[0].label}] Halda split: {', '.join(map(str, split))}")

    def _run_ring(self, gen, ring, settings, mode, old=()):
        try:
            self._kill(old)
            if not self._launch(gen, ring, settings, mode):
                return
            started = time.time()
            while gen == self._ring_gen:
                loaded, failed = self._poll(ring, mode)
                if failed:
                    raise SSHError(f"{failed['label']}: {failed['error']}")
                healthy = loaded and self.http.health(ring[0].host, ring_lib.SERVER_PORT)
                if healthy:
                    self.ring["members"][0]["stage"] = 4
                    self.ring["status"] = "running"
                    self._log(f"[{ring[0].label}] chat server ready on {ring[0].host}:{ring_lib.SERVER_PORT}")
                    self._changed()
                    break
                if time.time() - started > START_TIMEOUT:
                    raise SSHError("the ring didn't come up within 15 minutes")
                self._changed()
                time.sleep(1)
            while gen == self._ring_gen and self.ring["status"] == "running":   # keep an eye on it
                time.sleep(3)
                if gen != self._ring_gen:
                    break
                _, failed = self._poll(ring, mode)
                if failed:
                    raise SSHError(f"{failed['label']}: {failed['error']}")
        except SSHError as e:
            if gen == self._ring_gen:
                self._log("ring failed: " + str(e))
                # leave nothing half-started: this ring's own processes only, since another
                # copy of the app may have started a ring on these devices since
                self._kill([(d, m["pid"]) for d, m in zip(ring, self.ring["members"]) if m.get("pid")])
                for m in self.ring["members"]:
                    m["pid"] = None
                self.ring["status"], self.ring["error"] = "failed", str(e)
                self._changed()

    def _kill(self, targets):
        """Stop these processes, [(device, pid)]: one ring's own, and nothing else."""
        for d, pid in targets:
            try:
                self._conn(d).run(ring_lib.stop_command(pid))
            except SSHError:
                pass

    def _stop_processes(self, devices):
        """Stop prima.cpp on these devices (a ring, in rank order): every process the app
        started there (its pid files) and any prima.cpp still listening on the rank's ports,
        so nothing is left to block the next start. For Stop, which means everything."""
        for i, d in enumerate(devices):
            try:
                self._conn(d).run(ring_lib.free_ports_command(i), timeout=30)
            except SSHError:
                pass
            for m in self.ring["members"]:
                if m["id"] == d.id:
                    m["pid"] = None

    def stop_ring(self, final="stopped"):
        """The Stop and Cancel buttons, and closing the app: stop prima.cpp on every device,
        and end a running benchmark without it restarting the ring."""
        self.bench_cancel.set()
        return self._stop(final)

    def _stop(self, final):
        with self.lock:
            self._ring_gen += 1
            ring_ids = [m["id"] for m in self.ring["members"]]
            self.chat_stop.set()
        ring = [d for i in ring_ids if (d := self._device(i))]
        self._stop_processes(ring)
        self.ring["status"] = final
        self._log("stopped prima.cpp on every device")
        self._changed()
        return True

    # ------------------------------------------------------------- chat
    def send_chat(self, text):
        text = (text or "").strip()
        if not text:
            return self._msg("chat_msg", "Type a prompt first.", False)
        if self.ring["status"] != "running" or self.bench["busy"] or self.chat_busy:
            return self._msg("chat_msg", "The ring isn't ready for prompts.", False)
        ring = self.ring_devices_running()
        self.chat_stop = threading.Event()
        self.chat_messages.append({"role": "user", "content": text, "tokens": max(1, round(len(text) / 4))})
        reply = {"role": "assistant", "content": "", "sent": time.time(), "first": None, "error": ""}
        self.chat_messages.append(reply)
        self.chat_busy = True
        self.chat_msg = None
        self._changed()
        history = [{"role": m["role"], "content": m["content"]} for m in self.chat_messages[:-1] if not m.get("error")]
        self._thread(self._chat, ring[0].host, history, reply, self.chat_stop)
        return True

    def ring_devices_running(self):
        return [d for m in self.ring["members"] if (d := self._device(m["id"]))]

    def _chat(self, host, history, reply, stop):
        def on_delta(piece):
            if reply["first"] is None:
                reply["first"] = time.time() - reply["sent"]
            reply["content"] += piece
            self._changed()
        try:
            self.http.chat(host, ring_lib.SERVER_PORT, history, on_delta, stop)
        except ConnectionError as e:
            reply["error"] = str(e)
        self.chat_busy = False
        self._changed()

    def stop_chat(self):
        self.chat_stop.set()

    def clear_chat(self):
        if not self.chat_busy:
            self.chat_messages = []
            self._changed()

    # ------------------------------------------------------------- benchmark
    def run_benchmark(self, prompt_choice):
        if self.ring["status"] != "running" or self.chat_busy or self.bench["busy"]:
            return self._msg_bench("Start the ring first, and wait for any reply to finish.")
        if prompt_choice == "last":
            last = next((m["content"] for m in reversed(self.chat_messages) if m["role"] == "user"), None)
            if not last:
                return self._msg_bench("Send a chat prompt first, or pick another prompt.")
            text = last
        else:
            n = int(prompt_choice)
            with tempfile.TemporaryDirectory() as tmp:
                rec = prompts.synthetic(tmp, version="app", lengths=[n])[0]
                text = (Path(tmp) / "synthetic" / "app" / f"{rec['prompt_id']}.txt").read_text()
        ring = self.ring_devices_running()
        settings = self.ring["settings"]
        self.bench_cancel.clear()
        self.bench.update(busy=True, msg="", line="Uploading the prompt to rank 0", pct=2)
        self._changed()
        self._thread(self._bench, ring, settings, text)
        return True

    def _save_bench(self, stamp, name, text):
        """Keep a benchmark file in bench_dir/<stamp>/; returns that folder, or None."""
        if not self.bench_dir:
            return None
        folder = self.bench_dir / stamp
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
            return folder
        except OSError as e:
            self._log(f"couldn't save {name}: {e}")
            return None

    def _bench(self, ring, settings, text):
        results = {}
        steps = ["Restarting the ring with pipelining off", "Reading the prompt with pipelining off",
                 "Restarting the ring with pipelining on", "Reading the prompt with pipelining on",
                 "Restarting the chat server"]
        stamp = time.strftime("%Y%m%d-%H%M%S")
        cancelled = False
        try:
            r0 = ring[0]
            self._conn(r0).run(f"mkdir -p {sh_path(ring_lib.STATE_DIR)}")
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
                f.write(text)
                local = f.name
            remote_prompt = r0.remote(ring_lib.STATE_DIR + "/prompt.txt")
            self._conn(r0).put(local, remote_prompt)
            Path(local).unlink(missing_ok=True)
            for k, label in enumerate(["off", "on"]):
                s = ring_lib.RingSettings(**{**asdict(settings), "pipelining": label == "on"})
                self.bench.update(line=steps[2 * k], pct=5 + 40 * k)
                self._stop("benchmark")
                with self.lock:
                    if self.bench_cancel.is_set():
                        raise _Cancelled
                    self._ring_gen += 1
                    gen = self._ring_gen
                    self.ring.update(status="benchmark", members=[
                        {"id": d.id, "label": d.label, "host": d.host, "pid": None, "stage": 0, "window": None, "error": ""} for d in ring])
                if not self._launch(gen, ring, s, "cli", stage_timing=True, prompt_file=remote_prompt):
                    raise _Cancelled  # Stop was pressed while it started
                started = time.time()
                self.bench.update(line=steps[2 * k + 1], pct=15 + 40 * k)
                self._changed()
                while True:
                    if self.bench_cancel.is_set():
                        raise _Cancelled
                    loaded, failed = self._poll(ring, "cli")
                    _, alive, _ = self._conn(r0).run(ring_lib.alive_command(self.ring["members"][0]["pid"]))
                    if alive.strip() != "alive":
                        break
                    if failed:
                        raise SSHError(f"{failed['label']}: {failed['error']}")
                    if time.time() - started > BENCH_TIMEOUT:
                        raise SSHError("the benchmark run took over an hour")
                    time.sleep(1)
                _, log_text, _ = self._conn(r0).run(ring_lib.full_log_command(0), timeout=120)
                # the device's copy is overwritten when the ring restarts, so keep this one
                self._save_bench(stamp, f"pipelining-{label}-rank0.log", log_text)
                log = parse_log.parse(log_text)
                if log["prefill_ms"] is None:
                    raise SSHError("rank 0 printed no prompt timing; see ~/.prima-control/rank0.log on " + r0.label)
                results[label] = {"log": log, "summary": stages.summarize(log_text, log)}
                self._log(f"benchmark, pipelining {label}: {log['prefill_ms'] / 1000:.1f} s for {log['prompt_tokens']} tokens")
                self._stop("benchmark")
            result = self._bench_result(ring, results)
            saved = self._save_bench(stamp, "result.json", json.dumps(
                {"settings": asdict(settings), "devices": [d.label for d in ring], "prompt_tokens": result["tokens"],
                 "off_ms": result["off_ms"], "on_ms": result["on_ms"], "same_output": result["same"],
                 "chunks": result["chunks"], "charts": result["charts"]}, indent=2))
            result["saved"] = str(saved).replace(str(Path.home()), "~", 1) if saved else None
            self.bench["result"] = result
        except _Cancelled:
            cancelled = True
        except (SSHError, OSError) as e:
            self.bench["msg"] = "Benchmark failed: " + str(e)
            self._log("benchmark failed: " + str(e))
        self.ring["settings"] = settings
        if cancelled or self.bench_cancel.is_set():
            # Stop was pressed: leave the ring stopped, with nothing started just before it running
            self._stop_processes(ring)
            self.ring["status"] = "stopped"
            self.bench.update(busy=False, line="", pct=0, msg="Benchmark stopped.")
            self._log("benchmark stopped")
            self._changed()
            return
        self.bench.update(line=steps[4], pct=95)
        self._changed()
        self.bench["busy"] = False
        self.start_ring()

    def _bench_result(self, ring, results):
        off, on = results["off"]["log"], results["on"]["log"]
        so, sn = results["off"]["summary"], results["on"]["summary"]
        charts = []
        for label, log, summ in (("Pipelining off", off, so), ("Pipelining on", on, sn)):
            total = log["prefill_ms"]
            rows = []
            for i, d in enumerate(ring):
                dev = (summ or {}).get("devices", {}).get(i, {})
                busy = dev.get("busy_ms", 0.0)
                rows.append({"label": f"rank {i} {d.label}", "busy_ms": busy, "wait_ms": max(0.0, total - busy)})
            charts.append({"title": f"{label}, {total / 1000:.0f} s", "total_ms": total, "rows": rows})
        return {"tokens": off["prompt_tokens"], "off_ms": off["prefill_ms"], "on_ms": on["prefill_ms"],
                "same": off["output_sha256"] is not None and off["output_sha256"] == on["output_sha256"],
                "chunks": (sn or {}).get("chunks"), "charts": charts, "has_stages": bool(so and sn)}

    # ------------------------------------------------------------- messages
    def _msg(self, name, text, ok):
        setattr(self, name, {"text": text, "ok": ok})
        self._changed()
        return ok

    def _msg_bench(self, text):
        self.bench["msg"] = text
        self._changed()
        return False

    def snapshot(self):
        from .view import build
        with self.lock:
            return build(self)
