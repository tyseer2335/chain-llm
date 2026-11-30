"""The commands that start a ring, built the way infra/node/start-ring.sh builds them.

Rank 0 runs llama-server (the chat API) or, for a benchmark run, llama-cli with a prompt
file. Every other rank runs llama-cli. All ranks need the same -ub. Pipelining and stage
timing are environment variables that rank 0 reads once when it starts.
"""

import re
import shlex
from dataclasses import dataclass

from .devices import sh_path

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
    return (f"mkdir -p {sh_path(STATE_DIR)} && cd {sh_path(m.prima_dir)} && "
            f"nohup env {env} ./{program} {quoted} > {log} 2>&1 < /dev/null & echo $!")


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


def log_status(text):
    """What a rank's log says so far: loaded (its window size line) and the last error."""
    m = WINDOW.search(text)
    errors = ERROR.findall(text)
    return {"window": int(m[1]) if m else None, "error": errors[-1].strip()[:200] if errors else None}


def ports_line(n):
    if n < 1:
        return ""
    return f"9000-{9000 + n - 1} and 10000-{10000 + n - 1}"
