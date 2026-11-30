"""The commands that start a ring, built the way infra/node/start-ring.sh builds them.

Rank 0 runs llama-server (the chat API) or, for a benchmark run, llama-cli with a prompt
file. Every other rank runs llama-cli. All ranks need the same -ub. Pipelining and stage
timing are environment variables that rank 0 reads once when it starts.
"""

import re
import shlex
from dataclasses import dataclass

from .devices import as_sh, sh_path

STATE_DIR = "~/.prima-control"   # logs, pid files and benchmark prompts on each device
SERVER_PORT = 8080


@dataclass
class RingSettings:
    model_file: str
    layer_window: list | None = None  # None: Halda picks the split on rank 0
    pipelining: bool = True
    chunk: int = 512                  # -ub
    depth: int = 8                    # PRIMA_PIPELINE_DEPTH
    ctx: int = 4096
    prefetch: bool = True
    extra_args: str = ""              # passed through to every rank, as typed


@dataclass
class Member:
    """One device in the ring, in rank order."""
    host: str
    prima_dir: str
    models_dir: str
    cores: int = 0


def rank_args(ring, i, s, mode="server", n_predict=16, prompt_file=None):
    """The program and arguments for rank i ("server", or "cli" for a benchmark run)."""
    m = ring[i]
    nxt = ring[(i + 1) % len(ring)]
    args = ["-m", m.models_dir.rstrip("/") + "/" + s.model_file,
            "--world", str(len(ring)), "--rank", str(i),
            "--master", ring[0].host, "--next", nxt.host]
    if m.cores:
        args += ["-t", str(m.cores)]
    if s.prefetch:
        args.append("--prefetch")
    args += ["-ub", str(s.chunk)]
    if s.chunk > 2048:
        args += ["-b", str(s.chunk)]
    program = "llama-cli"
    if i == 0:
        if mode == "server":
            program = "llama-server"
            args += ["-c", str(s.ctx), "--host", "0.0.0.0", "--port", str(SERVER_PORT)]
        else:
            args += ["-c", str(s.ctx), "-n", str(n_predict), "-f", prompt_file, "--temp", "0", "--seed", "490"]
        if s.layer_window:
            args += ["--layer-window", ",".join(str(w) for w in s.layer_window)]
    if s.extra_args.strip():
        args += shlex.split(s.extra_args)
    return program, args


def extra_args_problem(text):
    """Why the "extra prima.cpp flags" text can't be split into flags (e.g. an unclosed
    quote), or "" when it can. rank_args would raise on such text."""
    try:
        shlex.split(text or "")
    except ValueError as e:
        return f"Extra prima.cpp flags: {e} (check your quotes)."
    return ""


def rank_env(i, s, stage_timing=False):
    env = {}
    if i == 0 and s.pipelining:
        env["PRIMA_PIPELINE"] = "1"
        env["PRIMA_PIPELINE_DEPTH"] = str(s.depth)
    if i == 0 and stage_timing:
        env["PRIMA_STAGE_TIMING"] = "1"
    return env


def display_command(ring, i, s, mode="server", **kw):
    """The command as a person would type it, for the "Show commands" panel."""
    program, args = rank_args(ring, i, s, mode, **kw)
    env = " ".join(f"{k}={v}" for k, v in rank_env(i, s, kw.get("stage_timing", False)).items())
    words = [ring[i].prima_dir.rstrip("/") + "/" + program] + args
    return (env + " " if env else "") + " ".join(shlex.quote(w) if not w.startswith("~/") else w for w in words)


def launch_command(ring, i, s, mode="server", stage_timing=False, **kw):
    """A remote sh command that starts rank i in the background, detached from the SSH
    session, logging to STATE_DIR/rank<i>.log, and prints its pid."""
    program, args = rank_args(ring, i, s, mode, **kw)
    m = ring[i]
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in rank_env(i, s, stage_timing).items())
    quoted = " ".join(sh_path(a) if a.startswith("~/") else shlex.quote(a) for a in args)
    log = sh_path(f"{STATE_DIR}/rank{i}.log")
    # Only prima.cpp goes in the background ("a && b & c" would background a subshell
    # running a and b, and $! would be that subshell, which kill doesn't pass on). The pid
    # file lets free_ports_command find it after the app is closed or restarted.
    return (f"mkdir -p {sh_path(STATE_DIR)} && cd {sh_path(m.prima_dir)} || exit 1; "
            f"nohup env {env} ./{program} {quoted} > {log} 2>&1 < /dev/null & "
            f"echo $! > {sh_path(f'{STATE_DIR}/rank{i}.pid')}; echo $!")


def bound_ports(i, data_port=9000, signal_port=10000):
    """The ports rank i listens on: data and signal port + i (src/llama.cpp,
    map_rank_to_port; 9000 and 10000 unless --data-port or --signal-port), and rank 0's chat server."""
    return [data_port + i, signal_port + i] + ([SERVER_PORT] if i == 0 else [])


FREE_PORTS = r"""
killed=""
stop() { kill "$1" 2>/dev/null && killed="$killed $1"; }
is_prima() { case "$(ps -o comm= -p "$1" 2>/dev/null)" in *llama-cli|*llama-server) return 0;; esac; return 1; }
for f in __STATE__/rank*.pid; do
  [ -f "$f" ] || continue
  p=$(cat "$f" 2>/dev/null)
  case "$p" in ''|*[!0-9]*) ;; *) if is_prima "$p"; then stop "$p" && echo "freed=pid $p"; fi;; esac
  rm -f "$f"
done
if command -v lsof >/dev/null 2>&1; then
  for port in __PORTS__; do
    for p in $(lsof -t -nP -iTCP:"$port" -sTCP:LISTEN 2>/dev/null); do
      if is_prima "$p"; then stop "$p" && echo "freed=$port $p"
      else n=$(ps -o comm= -p "$p" 2>/dev/null); echo "busy=$port ${n##*/}"; fi
    done
  done
fi
for _ in 1 2 3 4 5 6 7 8 9 10; do
  left=""
  for p in $killed; do kill -0 "$p" 2>/dev/null && left="$left $p"; done
  [ -z "$left" ] && break
  sleep 0.5
done
for p in $left; do kill -9 "$p" 2>/dev/null; done
echo "free=done"
"""


def free_ports_command(i, data_port=9000, signal_port=10000):
    """A remote sh command run before rank i starts on a device. It stops any prima.cpp the
    app started there before (from the pid files) and any prima.cpp listening on rank i's
    ports, left over from a closed app or a ring started some other way, so the new rank
    doesn't fail with "Address already in use". It prints "freed=<port or pid> <pid>" for each
    one it stopped, and "busy=<port> <program>" when some other program holds a port: the app
    reports that instead of starting. Without lsof (some Linux installs) only the pid files
    are used."""
    ports = " ".join(str(p) for p in bound_ports(i, int(data_port), int(signal_port)))
    return as_sh(FREE_PORTS.replace("__STATE__", sh_path(STATE_DIR)).replace("__PORTS__", ports))


def parse_free_ports(out):
    """free_ports_command's answer -> (pids stopped, [(port, program) held by others])."""
    freed, busy = [], []
    for line in out.splitlines():
        key, _, value = line.partition("=")
        parts = value.split(" ", 1)
        if key == "freed" and len(parts) == 2 and parts[1].strip() not in freed:  # a pid can hold several ports
            freed.append(parts[1].strip())
        elif key == "busy" and len(parts) == 2:
            busy.append((parts[0], parts[1].strip() or "another program"))
    return freed, busy


def stop_command(pid):
    pid = int(pid)
    return f"kill {pid} 2>/dev/null; sleep 1; kill -9 {pid} 2>/dev/null; true"


def alive_command(pid):
    return f"kill -0 {int(pid)} 2>/dev/null && echo alive || echo gone"


def tail_command(i, nbytes=60000):
    return f"tail -c {int(nbytes)} {sh_path(f'{STATE_DIR}/rank{i}.log')} 2>/dev/null"


def full_log_command(i):
    return f"cat {sh_path(f'{STATE_DIR}/rank{i}.log')} 2>/dev/null"


WINDOW = re.compile(r"Using window size: (\d+), GPU layers: (\d+)")
ERROR = re.compile(r"(?im)^(?:.*\b(?:error|failed|abort(?:ed)?|segmentation fault|terminate called)\b.*)$")


# Printed by a rank that Halda gave no layers (src/llama.cpp); it then exits on purpose
LEFT_OUT = "No layer is assigned to me"
# Errors with a known cause, and what to do about them
HINTS = {
    "fio test failed": "Halda's disk test (fio) fails on macOS with more than 8 threads: rebuild prima.cpp "
                       "on this device, or add -t 8 to Extra prima.cpp flags.",
}


def log_status(text):
    """What a rank's log says so far: loaded (its window size line), left out of the ring by
    Halda, and the last error, with what to do about it when the cause is known."""
    m = WINDOW.search(text)
    errors = ERROR.findall(text)
    error = errors[-1].strip()[:200] if errors else None
    if error:
        hint = next((h for key, h in HINTS.items() if key in error), None)
        error = f"{error} ({hint})" if hint else error
    return {"window": int(m[1]) if m else None, "left_out": LEFT_OUT in text, "error": error}


def ports_line(n):
    if n < 1:
        return ""
    return f"9000-{9000 + n - 1} and 10000-{10000 + n - 1}"
