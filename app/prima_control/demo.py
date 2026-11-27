"""Demo mode (--demo): a simulated home cluster, for trying the app without devices and
for its tests. It answers the same SSH commands and HTTP calls a real cluster would,
and writes logs in prima.cpp's print formats, so the real parsers read them.
Nothing here runs in normal use.
"""

import os
import re
import threading
import time

from .ssh import SSHError

SPEED = 25  # demo seconds per real second: a 200 s prompt takes 8 s here

# host -> what that device is like; "cost" is relative time per layer
DEVICES = {
    "192.168.1.20": dict(label="Ubuntu desktop", user="prima", os="Linux", distro="Ubuntu 24.04 LTS", cores=12,
                         total=32, avail=26.1, prima=True, highs=True, cost=1.0,
                         models={"Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf": 4920739232, "qwen2.5-3b-instruct-q4_k_m.gguf": 2104931648}),
    "192.168.1.23": dict(label="MacBook Air", user="prima", os="Darwin", distro="macOS 14.6", cores=8,
                         total=8, avail=4.6, prima=True, highs=False, cost=1.2,
                         models={"Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf": 4920739232}),
    "192.168.1.31": dict(label="ThinkPad", user="prima", os="Linux", distro="Fedora Linux 40", cores=4,
                         total=8, avail=5.2, prima=False, build_on_recheck=True, highs=False, cost=1.6, models={}),
    "192.168.1.44": dict(label="Android phone", user="termux", port=8022, os="Linux", distro="Android (Termux)", cores=8,
                         total=8, avail=2.9, prima=True, highs=False, cost=3.0, models={}, refuse_first=True),
    "192.168.1.40": dict(label="Old desktop", user="admin", windows=True),
}
DEFAULT = dict(os="Linux", distro="Debian GNU/Linux 12", cores=4, total=8, avail=6.0, prima=True, highs=False, cost=1.5, models={})

PROMPT_SEC_PER_TOKEN = 207 / 833  # our measured run: 833 tokens, 207 s, pipelining off, 4 devices
LAYERS = {"Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf": 32, "qwen2.5-3b-instruct-q4_k_m.gguf": 36,
          "Llama-3.2-3B-Instruct-Q4_K_M.gguf": 28, "Llama-3.2-1B-Instruct-Q4_K_M.gguf": 16}
REPLY = ("This is the demo cluster answering. On real devices, rank 0's llama-server writes the reply here, "
         "word by word, after the ring has read your prompt.")


class Cluster:
    """The simulated devices and the prima.cpp processes running on them."""

    def __init__(self):
        self.lock = threading.RLock()
        self.devices = {h: {**DEFAULT, **d, "models": dict(d.get("models", {}))} for h, d in DEVICES.items()}
        self.procs = {}       # pid -> process dict
        self.next_pid = 4100
        self.downloads = {}   # (host, file) -> {start, size}
        self.probes = {}      # host -> times probed

    def device(self, host):
        with self.lock:
            return self.devices.setdefault(host, dict(DEFAULT, models={}))

    # ---- the ring ----
    def ring(self):
        procs = sorted((p for p in self.procs.values()), key=lambda p: p["rank"])
        return procs

    def windows(self):
        """Each rank's layer window: from --layer-window, else a Halda-like split by speed."""
        procs = self.ring()
        if not procs:
            return []
        r0 = next((p for p in procs if p["rank"] == 0), None)
        n = procs[0]["world"]
        layers = LAYERS.get(procs[0]["model"], 32)
        if r0 and r0["window"]:
            return r0["window"]
        costs = []
        for i in range(n):
            p = next((q for q in procs if q["rank"] == i), None)
            costs.append(self.device(p["host"])["cost"] if p else 2.0)
        weights = [1 / c for c in costs]
        raw = [w / sum(weights) * layers for w in weights]
        out = [max(1, int(r)) for r in raw]
        order = sorted(range(n), key=lambda i: raw[i] - int(raw[i]), reverse=True)
        k = 0
        while sum(out) < layers:
            out[order[k % n]] += 1
            k += 1
        return out

    def all_joined(self, world):
        return len([p for p in self.procs.values() if p["world"] == world]) == world

    def start(self, host, command):
        rank = int(re.search(r"--rank '?(\d+)", command)[1])
        world = int(re.search(r"--world '?(\d+)", command)[1])
        model = re.search(r"-m (\S+)", command)[1].strip("'\"").rsplit("/", 1)[-1]
        lw = re.search(r"--layer-window '?([\d,]+)", command)
        with self.lock:
            dev = self.device(host)
            if model not in dev["models"]:
                raise_later = True
            else:
                raise_later = False
            pid = self.next_pid
            self.next_pid += 37
            self.procs[pid] = dict(pid=pid, host=host, rank=rank, world=world, model=model,
                                   server="llama-server" in command, start=time.time(), log="",
                                   window=[int(x) for x in lw[1].split(",")] if lw else None,
                                   pipelining="PRIMA_PIPELINE=" in command and "PRIMA_PIPELINE='0'" not in command,
                                   stage="PRIMA_STAGE_TIMING=" in command,
                                   chunk=int(re.search(r"-ub '?(\d+)", command)[1]),
                                   prompt_tokens=getattr(self, "pending_prompt_tokens", 833),
                                   missing=raise_later, done=False)
            return pid

    def step(self):
        """Advance every process: load layers, then (rank 0 in cli mode) read the prompt."""
        with self.lock:
            now = time.time()
            wins = self.windows()
            for p in list(self.procs.values()):
                age = (now - p["start"]) * SPEED
                dev = self.device(p["host"])
                if p["missing"]:
                    if "model" not in p["log"]:
                        p["log"] += f"llama_model_load: error loading model: failed to open {p['model']}: No such file or directory\n"
                        p["done"] = True
                    continue
                if not p["log"]:
                    p["log"] += f"build: prima.cpp\nmain: llama backend init\nllm_load_print_meta: n_layer          = {LAYERS.get(p['model'], 32)}\n"
                world_ready = self.all_joined(p["world"])
                if world_ready and wins and "Using window size" not in p["log"] and age > 20 + 15 * dev["cost"]:
                    if p["rank"] == 0 and not p["window"]:
                        p["log"] += self.halda_block(wins)
                    p["log"] += f"Using window size: {wins[p['rank']]}, GPU layers: 0\n"
                if p["rank"] == 0 and not p["server"] and "Using window size" in p["log"] and not p["done"]:
                    everyone = all("Using window size" in q["log"] for q in self.procs.values() if q["world"] == p["world"])
                    if everyone:
                        p.setdefault("prefill_start", now)
                        secs = self.prompt_seconds(p, wins)
                        if (now - p["prefill_start"]) * SPEED >= secs:
                            p["log"] += self.cli_report(p, wins, secs)
                            p["done"] = True

    def halda_block(self, wins):
        procs = self.ring()
        cols = "".join(f"| Rank {i:<8}" for i in range(len(wins)))
        lines = ["", f"| Property                        {cols}"]
        def row(label, f):
            return f"| {label:<32}" + "".join(f"| {f(p):<13}" for p in procs)
        lines.append(row("Device Name", lambda p: p["host"]))
        lines.append(row("Number of CPU cores", lambda p: str(self.device(p["host"])["cores"])))
        lines.append(row("CPU flops (Q4K x F32, GFLOPS)", lambda p: f"{55 / self.device(p['host'])['cost']:.1f}"))
        lines.append(row("Physical Mem Available (GiB)", lambda p: f"{self.device(p['host'])['avail']:.2f}"))
        lines.append(row("Disk Read Seq Speed (GB/s)", lambda p: f"{2.4 / self.device(p['host'])['cost']:.2f}"))
        lines += ["", "----- Allocation Strategy (by HiGHS) -----", "", "Parameters:", "  - k = 1", f"  - W = {sum(wins)}", ""]
        for i, w in enumerate(wins):
            lines += [f"{procs[i]['host']}:", f"  - Device Index   : {i}", "  - Assignment Set : M4",
                      f"  - N Layer Window : {w}", "  - N GPU Layers   : 0", ""]
        return "\n".join(lines) + "\n"

    def stages(self, p, wins):
        procs = self.ring()
        layers = LAYERS.get(p["model"], 32)
        rounds = max(1, -(-layers // sum(wins)))
        st = [(i, wins[i] * self.device(procs[i]["host"])["cost"]) for _ in range(rounds) for i in range(len(wins))]
        chunks = max(1, -(-p["prompt_tokens"] // p["chunk"]))
        return st, chunks

    def prompt_seconds(self, p, wins):
        st, chunks = self.stages(p, wins)
        off = chunks * sum(t for _, t in st)
        free, on = [0.0] * len(wins), 0.0
        for _ in range(chunks):
            ready = 0.0
            for dev, t in st:
                start = max(ready, free[dev])
                free[dev] = ready = start + t
                on = max(on, ready)
        base = p["prompt_tokens"] * PROMPT_SEC_PER_TOKEN * LAYERS.get(p["model"], 32) / 32
        return base / (off / on) * 1.06 if (p["pipelining"] and chunks > 1) else base

    def cli_report(self, p, wins, secs):
        st, chunks = self.stages(p, wins)
        lines = []
        if p["pipelining"] and chunks > 1:
            lines.append(f"pipeline: on, {p['prompt_tokens']} tokens in chunks of up to {p['chunk']}, 1 rounds, depth 8")
        lines += ["generate: n_ctx = 4096, n_batch = 2048, n_predict = 16, n_keep = 1", "",
                  "[prompt] The ring printed the same sixteen tokens with pipelining off and on.", ""]
        lines += [f"llama_perf_context_print:        load time =     1834.70 ms",
                  f"llama_perf_context_print: prompt eval time = {secs * 1000:10.2f} ms / {p['prompt_tokens']:5d} tokens",
                  f"llama_perf_context_print:        eval time =     7200.00 ms /    15 runs",
                  f"llama_perf_context_print:       total time = {secs * 1000 + 9000:10.2f} ms"]
        if p["stage"]:
            # Compute time per device is the same with pipelining off and on; what changes
            # is how long each device waits (the prompt's total time minus its busy time)
            t0 = 1_700_000_000_000_000
            base = p["prompt_tokens"] * PROMPT_SEC_PER_TOKEN * LAYERS.get(p["model"], 32) / 32
            scale = base * 1e6 / (chunks * sum(t for _, t in st))
            records = {d: chunks * sum(1 for x, _ in st if x == d) for d in range(len(wins))}
            busy = {d: chunks * sum(t for x, t in st if x == d) * scale for d in range(len(wins))}
            tokens = [min(p["chunk"], p["prompt_tokens"] - c * p["chunk"]) for c in range(chunks)]
            for c in range(chunks):
                for dev, t in st:
                    us = int(t * scale)
                    wait = int(max(0.0, secs * 1e6 - busy[dev]) / records[dev])
                    lines.append(f"stage_timing: decode=0 chunk={c} rank={dev} sub=0 n_tokens={tokens[c]} prep_us=0 "
                                 f"wait_us={wait} compute_us={us} post_us=0 recv_wall_us={t0} send_wall_us={t0}")
        return "\n".join(lines) + "\n"


class FakeConnection:
    """Answers the commands the app sends, against Cluster."""

    def __init__(self, cluster, host, user, port=22):
        self.c, self.host, self.user, self.port = cluster, host, user, int(port)

    def run(self, command, timeout=60):
        c, host = self.c, self.host
        dev = c.device(host)
        time.sleep(0.15)
        if host.endswith(".99"):
            raise SSHError(f"No answer from {host}:{self.port} (timed out).")
        if "probe=done" in command:
            n = c.probes[host] = c.probes.get(host, 0) + 1
            if dev.get("refuse_first") and n == 1:
                raise SSHError(f"Can't connect to {host}:{self.port}: [Errno 111] Connection refused")
            if dev.get("windows"):
                return 1, "", "'uname' is not recognized as an internal or external command,\r\noperable program or batch file.\r\n"
            if dev.get("build_on_recheck") and n >= 2:
                dev["prima"] = True
            out = [f"os={dev['os']}", "arch=x86_64", f"distro={dev['distro']}", f"cores={dev['cores']}",
                   f"mem_total_kb={int(dev['total'] * 1024 ** 2)}", f"mem_avail_kb={int(dev['avail'] * 1024 ** 2)}"]
            if dev["prima"]:
                out += ["prima_cli=1", "prima_server=1"] + (["highs=1"] if dev["highs"] else [])
            out += [f"model={f}\t{size}" for f, size in dev["models"].items()]
            out += [f"home=/home/{self.user}", "probe=done"]
            return 0, "\n".join(out) + "\n", ""
        if "nohup env" in command and "llama-" in command:
            return 0, f"{c.start(host, command)}\n", ""
        if "nohup sh -c" in command and ".part" in command:  # model download
            f = re.search(r"-o ([\w.+-]+)\.part", command)[1]
            c.downloads[(host, f)] = {"start": time.time()}
            return 0, "9999\n", ""
        if m := re.search(r"wc -c < \S*?([\w.+-]+\.gguf)\.part", command):
            d = c.downloads.get((host, m[1]))
            if not d:
                return 0, "done\n", ""
            frac = min(1.0, (time.time() - d["start"]) / 6)
            if frac >= 1:
                dev["models"][m[1]] = 4_900_000_000
                del c.downloads[(host, m[1])]
                return 0, "done\n", ""
            return 0, f"{int(frac * 4_900_000_000)}\n", ""
        if m := re.match(r"mv \S*?([\w.+-]+\.gguf)\.part\S* ", command):
            size = dev.get("parts", {}).pop(m[1], None)
            if size is None:
                return 1, "", f"mv: cannot stat '{m[1]}.part': No such file or directory\n"
            dev["models"][m[1]] = size
            return 0, "", ""
        if m := re.search(r"kill -0 (\d+)", command):
            c.step()
            p = c.procs.get(int(m[1]))
            return 0, ("alive" if p and not p["done"] else "gone") + "\n", ""
        if m := re.search(r"^kill (\d+)", command):
            c.procs.pop(int(m[1]), None)
            return 0, "", ""
        if m := re.search(r"(?:tail -c \d+|cat) \S*rank(\d+)\.log", command):
            c.step()
            p = next((q for q in c.procs.values() if q["host"] == host and q["rank"] == int(m[1])), None)
            return 0, (p["log"] if p else ""), ""
        return 0, "", ""

    def put(self, local, remote, progress=None):
        if remote.endswith(".gguf.part"):  # upload from this computer; mv puts it in place
            self._fake_transfer(progress)
            self.c.device(self.host).setdefault("parts", {})[remote.rsplit("/", 1)[-1][:-5]] = os.path.getsize(local)
        elif remote.endswith(".gguf"):
            self._fake_transfer(progress)
            self.c.device(self.host)["models"][remote.rsplit("/", 1)[-1]] = 4_900_000_000
        elif remote.endswith("prompt.txt"):
            with open(local, encoding="utf-8") as f:
                text = f.read()
            self.c.pending_prompt_tokens = max(1, len(text.split()))  # about one token per word

    def get(self, remote, local, progress=None):
        self._fake_transfer(progress)
        with open(local, "wb") as f:
            f.write(b"demo")

    @staticmethod
    def _fake_transfer(progress):
        for i in range(1, 21):
            time.sleep(0.1)
            if progress:
                progress(i * 245_000_000, 4_900_000_000)

    def close(self):
        pass


class FakeHttp:
    """rank 0's llama-server, simulated."""

    def __init__(self, cluster):
        self.c = cluster

    def health(self, host, port):
        with self.c.lock:
            self.c.step()
            r0 = next((p for p in self.c.procs.values() if p["rank"] == 0 and p["host"] == host and p["server"]), None)
            if not r0:
                return False
            return all("Using window size" in p["log"] for p in self.c.procs.values() if p["world"] == r0["world"])

    def chat(self, host, port, messages, on_delta, stop_event):
        with self.c.lock:
            r0 = next((p for p in self.c.procs.values() if p["rank"] == 0 and p["server"]), None)
            wins = self.c.windows()
        if not r0:
            raise ConnectionError("rank 0's chat server is not running")
        tokens = max(1, len(messages[-1]["content"].split()))
        r0 = dict(r0, prompt_tokens=tokens)
        time.sleep(self.c.prompt_seconds(r0, wins) / SPEED)
        for word in REPLY.split(" "):
            if stop_event.is_set():
                return
            on_delta(word + " ")
            time.sleep(0.05)
