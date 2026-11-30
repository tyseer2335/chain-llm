"""What the app learns about a device over SSH, with one POSIX sh script.

The script runs as-is on Linux, macOS and Android (Termux) and prints key=value lines.
A Windows OpenSSH server answers with cmd.exe errors instead, which is how Windows is
recognised: prima.cpp has no Windows build, so such a device can't join a ring.
"""

import re
import shlex
from dataclasses import dataclass, field


def sh_path(path):
    """A path for a remote sh command: a leading ~/ becomes $HOME (which ~ inside quotes
    would not), and the rest is quoted."""
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        rest = path[2:].replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
        return '"$HOME/' + rest + '"'
    return shlex.quote(path)


PROBE = r"""
echo "os=$(uname -s 2>/dev/null)"
echo "arch=$(uname -m 2>/dev/null)"
if [ -n "$TERMUX_VERSION" ]; then
  echo "distro=Android (Termux)"
elif [ "$(uname -s)" = Darwin ]; then
  echo "distro=macOS $(sw_vers -productVersion 2>/dev/null)"
elif [ -r /etc/os-release ]; then
  . /etc/os-release; echo "distro=$PRETTY_NAME"
fi
if [ "$(uname -s)" = Darwin ]; then
  echo "cores=$(sysctl -n hw.ncpu)"
  echo "mem_total_kb=$(( $(sysctl -n hw.memsize) / 1024 ))"
  vm_stat | awk -v ps="$(pagesize)" '/Pages free/{gsub(/\./,"",$3);f=$3} /Pages inactive/{gsub(/\./,"",$3);i=$3} /Pages speculative/{gsub(/\./,"",$3);s=$3} END{print "mem_avail_kb=" int((f+i+s)*ps/1024)}'
else
  echo "cores=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN)"
  awk '/^MemTotal:/{print "mem_total_kb="$2} /^MemAvailable:/{print "mem_avail_kb="$2}' /proc/meminfo
fi
D=__DIR__
[ -x "$D/llama-cli" ] && echo "prima_cli=1"
[ -x "$D/llama-server" ] && echo "prima_server=1"
if [ -x "$D/llama-cli" ]; then
  if (ldd "$D/llama-cli" 2>/dev/null || otool -L "$D/llama-cli" 2>/dev/null) | grep -qi highs; then echo "highs=1"; fi
fi
for f in __MODELS__/*.gguf; do
  [ -f "$f" ] && echo "model=$(basename "$f")	$(wc -c < "$f" | tr -d ' ')"
done
echo "home=$HOME"
echo "probe=done"
"""


def as_sh(script):
    """Run a script with sh, whatever shell the device's SSH uses. A Mac's is zsh, which
    stops the whole script at a file pattern that matches nothing (an empty models folder)."""
    return "sh -c " + shlex.quote(script)


def probe_command(prima_dir, models_dir):
    return as_sh(PROBE.replace("__DIR__", sh_path(prima_dir)).replace("__MODELS__", sh_path(models_dir)))


@dataclass
class Probe:
    """The result of PROBE on one device."""
    ok: bool = False              # the script ran to the end
    windows: bool = False
    os: str = ""
    distro: str = ""
    cores: int = 0
    mem_total_gb: float = 0.0
    mem_avail_gb: float = 0.0
    prima_cli: bool = False
    prima_server: bool = False
    highs: bool = False
    home: str = ""
    models: dict = field(default_factory=dict)  # file name -> bytes

    @property
    def prima(self):
        """Can join a ring. Every rank runs llama-cli; llama-server is only needed on rank 0
        (the chat server), which start_problems checks for the device in that place."""
        return self.prima_cli


def parse_probe(out, err=""):
    p = Probe()
    if re.search(r"is not recognized as an internal or external command|'uname' is not recognized", out + err, re.I) \
            or (not out.strip() and re.search(r"windows|cmd\.exe|powershell", err, re.I)):
        p.windows = True
        return p
    for line in out.splitlines():
        key, _, value = line.partition("=")
        value = value.strip()
        if key == "os":
            p.os = value
        elif key == "distro" and value:
            p.distro = value
        elif key == "cores":
            p.cores = int(value) if value.isdigit() else 0
        elif key == "mem_total_kb" and value.isdigit():
            p.mem_total_gb = int(value) / 1024 ** 2
        elif key == "mem_avail_kb" and value.isdigit():
            p.mem_avail_gb = int(value) / 1024 ** 2
        elif key == "prima_cli":
            p.prima_cli = True
        elif key == "prima_server":
            p.prima_server = True
        elif key == "highs":
            p.highs = True
        elif key == "home":
            p.home = value
        elif key == "model":
            name, _, size = value.partition("\t")
            p.models[name] = int(size) if size.isdigit() else 0
        elif key == "probe" and value == "done":
            p.ok = True
    if p.os.startswith(("MINGW", "MSYS", "CYGWIN")) or p.os == "Windows_NT":
        p.windows = True
    if not p.distro:
        p.distro = {"Linux": "Linux", "Darwin": "macOS"}.get(p.os, p.os)
    return p
