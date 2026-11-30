"""Tests for prima control (standard library only):

    cd app && python -m unittest discover -s tests -v

The unit tests cover what the app sends over SSH and how it reads the answers. The flow
tests drive the whole app against the demo cluster (prima_control/demo.py), which answers
the same commands and writes logs in prima.cpp's formats.
"""

import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prima_control import demo, models, ring  # noqa: E402
from prima_control.controller import Controller  # noqa: E402
from prima_control.devices import parse_probe, probe_command, sh_path  # noqa: E402

demo.SPEED = 400  # make the simulated cluster fast for tests


def wait(cond, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    raise AssertionError("timed out")


class Paths(unittest.TestCase):
    def test_home_paths_expand_on_the_device(self):
        self.assertEqual(sh_path("~/prima.cpp"), '"$HOME/prima.cpp"')
        self.assertEqual(sh_path("~/my models"), '"$HOME/my models"')
        self.assertEqual(sh_path('~/a"b$c'), '"$HOME/a\\"b\\$c"')  # no breaking out of the quotes
        self.assertEqual(sh_path("/opt/prima"), "/opt/prima")
        self.assertEqual(sh_path("/opt/my prima"), "'/opt/my prima'")

    def test_probe_uses_the_given_folders(self):
        cmd = probe_command("~/src/prima", "/data/models")
        self.assertIn('D="$HOME/src/prima"', cmd)
        self.assertIn("for f in /data/models/*.gguf", cmd)


class ProbeParsing(unittest.TestCase):
    def test_linux_with_highs_and_models(self):
        p = parse_probe("os=Linux\narch=x86_64\ndistro=Ubuntu 24.04 LTS\ncores=12\nmem_total_kb=33554432\n"
                        "mem_avail_kb=27367833\nprima_cli=1\nprima_server=1\nhighs=1\n"
                        "model=Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf\t4920739232\nhome=/home/prima\nprobe=done\n")
        self.assertTrue(p.ok and p.prima and p.highs and not p.windows)
        self.assertEqual((p.distro, p.cores, round(p.mem_total_gb), round(p.mem_avail_gb, 1)), ("Ubuntu 24.04 LTS", 12, 32, 26.1))
        self.assertEqual(p.models, {"Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf": 4920739232})
        self.assertEqual(p.home, "/home/prima")

    def test_mac_without_prima(self):
        p = parse_probe("os=Darwin\ndistro=macOS 14.6\ncores=8\nmem_total_kb=8388608\nmem_avail_kb=4823449\nhome=/Users/x\nprobe=done\n")
        self.assertTrue(p.ok)
        self.assertFalse(p.prima)
        self.assertEqual(p.distro, "macOS 14.6")

    def test_llama_cli_is_enough_to_join_a_ring(self):
        p = parse_probe("os=Linux\nprima_cli=1\nprobe=done\n")
        self.assertTrue(p.prima)  # every rank runs llama-cli; only rank 0 needs llama-server
        self.assertFalse(p.prima_server)
        self.assertFalse(parse_probe("os=Linux\nprima_server=1\nprobe=done\n").prima)

    def test_probe_runs_with_sh_on_any_device(self):
        # a Mac's SSH runs zsh, which stops a whole script at a pattern that matches nothing,
        # so a Mac with no models yet would never finish its check
        cmd = probe_command("~/prima.cpp", "~/models")
        self.assertTrue(cmd.startswith("sh -c "))
        self.assertEqual(shlex.split(cmd)[:2], ["sh", "-c"])

    def test_windows_openssh(self):
        p = parse_probe("", "'uname' is not recognized as an internal or external command,\r\noperable program or batch file.\r\n")
        self.assertTrue(p.windows)
        self.assertTrue(parse_probe("os=MINGW64_NT-10.0\nprobe=done\n").windows)

    def test_a_cut_off_answer_is_not_ok(self):
        self.assertFalse(parse_probe("os=Linux\ncores=4\n").ok)

    def test_distro_falls_back_to_the_os(self):
        self.assertEqual(parse_probe("os=Linux\nprobe=done\n").distro, "Linux")


class Commands(unittest.TestCase):
    def setUp(self):
        self.ring = [ring.Member("10.0.0.1", "~/prima.cpp", "~/models", 12),
                     ring.Member("10.0.0.2", "~/prima.cpp", "~/models", 8),
                     ring.Member("10.0.0.3", "/opt/prima", "/data/models", 4)]
        self.s = ring.RingSettings("M.gguf", layer_window=[12, 12, 8], pipelining=True, chunk=256, depth=4, ctx=4096)

    def test_rank0_runs_the_server_with_the_split(self):
        prog, args = ring.rank_args(self.ring, 0, self.s)
        self.assertEqual(prog, "llama-server")
        self.assertEqual(args, ["-m", "~/models/M.gguf", "--world", "3", "--rank", "0", "--master", "10.0.0.1",
                                "--next", "10.0.0.2", "-t", "12", "--prefetch", "-ub", "256", "-c", "4096",
                                "--host", "0.0.0.0", "--port", "8080", "--layer-window", "12,12,8"])
        self.assertEqual(ring.rank_env(0, self.s), {"PRIMA_PIPELINE": "1", "PRIMA_PIPELINE_DEPTH": "4"})

    def test_workers_and_the_ring_closing(self):
        prog, args = ring.rank_args(self.ring, 2, self.s)
        self.assertEqual(prog, "llama-cli")
        self.assertIn("--next", args)
        self.assertEqual(args[args.index("--next") + 1], "10.0.0.1")  # last rank hands back to rank 0
        self.assertEqual(args[args.index("--master") + 1], "10.0.0.1")
        self.assertNotIn("--layer-window", args)  # only rank 0 takes the split
        self.assertEqual(args[args.index("-ub") + 1], "256")  # every rank uses the same chunk size
        self.assertEqual(ring.rank_env(2, self.s), {})  # pipelining is set on rank 0 only

    def test_halda_leaves_out_the_window(self):
        s = ring.RingSettings("M.gguf", layer_window=None)
        self.assertNotIn("--layer-window", ring.rank_args(self.ring, 0, s)[1])

    def test_pipelining_off_sets_nothing(self):
        s = ring.RingSettings("M.gguf", pipelining=False)
        self.assertEqual(ring.rank_env(0, s), {})

    def test_big_chunks_raise_the_batch_too(self):
        s = ring.RingSettings("M.gguf", chunk=4096)
        args = ring.rank_args(self.ring, 1, s)[1]
        self.assertEqual(args[args.index("-b") + 1], "4096")  # as start-ring.sh does

    def test_benchmark_rank0_uses_the_cli_with_stage_timing(self):
        prog, args = ring.rank_args(self.ring, 0, self.s, "cli", n_predict=16, prompt_file="/home/p/.prima-control/prompt.txt")
        self.assertEqual(prog, "llama-cli")
        self.assertEqual(args[args.index("-f") + 1], "/home/p/.prima-control/prompt.txt")
        self.assertIn("PRIMA_STAGE_TIMING=1", ring.launch_command(self.ring, 0, self.s, "cli", stage_timing=True,
                                                                  prompt_file="/p.txt"))

    def test_launch_is_detached_and_logged(self):
        cmd = ring.launch_command(self.ring, 1, self.s)
        # only prima.cpp goes in the background, so $! is its pid and not a subshell's
        self.assertTrue(cmd.startswith('mkdir -p "$HOME/.prima-control" && cd "$HOME/prima.cpp" || exit 1; nohup env'))
        self.assertIn('> "$HOME/.prima-control/rank1.log" 2>&1 < /dev/null & '
                      'echo $! > "$HOME/.prima-control/rank1.pid"; echo $!', cmd)
        self.assertIn('-m "$HOME/models/M.gguf"', cmd)

    def test_the_pid_printed_is_prima_cpps_own(self):
        # run the launch command's shape with sleep standing in for prima.cpp, in sh and zsh
        import shutil
        import subprocess
        for shell in [s for s in ("sh", "bash", "zsh") if shutil.which(s)]:
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as tmp:
                cmd = (f"mkdir -p {tmp}/state && cd {tmp} || exit 1; "
                       f"nohup env A=1 sleep 30 > {tmp}/state/log 2>&1 < /dev/null & echo $! > {tmp}/state/pid; echo $!")
                pid = int(subprocess.run([shell, "-c", cmd], capture_output=True, text=True, timeout=10).stdout.split()[-1])
                try:
                    time.sleep(0.5)  # nohup execs env, which execs the program: the same pid throughout
                    name = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout
                    self.assertTrue(name.strip().endswith("sleep"), name)
                    self.assertEqual(Path(tmp, "state", "pid").read_text().strip(), str(pid))
                finally:
                    subprocess.run(["kill", str(pid)])

    def test_free_ports_covers_each_ranks_ports(self):
        cmd = ring.free_ports_command(0)
        self.assertTrue(cmd.startswith("sh -c "))
        self.assertIn("for port in 9000 10000 8080;", cmd)  # rank 0 also frees the chat server's port
        self.assertIn("for port in 9002 10002;", ring.free_ports_command(2))
        self.assertIn("for port in 9102 10202;", ring.free_ports_command(2, 9100, 10200))
        self.assertIn('"$HOME/.prima-control"/rank*.pid', cmd)

    def test_free_ports_answer(self):
        freed, busy = ring.parse_free_ports("freed=pid 812\nfreed=9000 812\nfreed=10001 901\nbusy=8080 python3\nfree=done\n")
        self.assertEqual(freed, ["812", "901"])  # one pid can hold several ports
        self.assertEqual(busy, [("8080", "python3")])

    def test_free_ports_script_stops_only_prima(self):
        # the real script, on this computer: a fake llama-cli holding a port is stopped,
        # another program on a port is reported and left running
        import shutil
        import socket
        import subprocess
        if not (shutil.which("lsof") and shutil.which("cc")):
            self.skipTest("needs lsof and a C compiler")
        with tempfile.TemporaryDirectory() as tmp:
            listen = ("import socket, sys, time; s = socket.socket(); "
                      "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); "
                      "s.bind(('127.0.0.1', int(sys.argv[1]))); s.listen(); time.sleep(60)")
            # a small program named llama-cli that listens on a port stands in for prima.cpp
            Path(tmp, "listen.c").write_text(
                "#include <arpa/inet.h>\n#include <stdlib.h>\n#include <sys/socket.h>\n#include <unistd.h>\n"
                "int main(int c, char **v) { int s = socket(AF_INET, SOCK_STREAM, 0), on = 1;"
                " setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);"
                " struct sockaddr_in a = {0}; a.sin_family = AF_INET; a.sin_port = htons(atoi(v[1]));"
                " a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);"
                " if (bind(s, (struct sockaddr *) &a, sizeof a) || listen(s, 1)) return 1; sleep(60); return 0; }\n")
            fake = Path(tmp, "llama-cli")
            subprocess.run(["cc", "-o", str(fake), str(Path(tmp, "listen.c"))], check=True, timeout=60)
            ports = []
            for _ in range(2):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    ports.append(s.getsockname()[1])
            prima = subprocess.Popen([str(fake), str(ports[0])])
            other = subprocess.Popen([sys.executable, "-c", listen, str(ports[1])])
            try:
                time.sleep(1)
                script = ring.FREE_PORTS.replace("__STATE__", tmp).replace("__PORTS__", f"{ports[0]} {ports[1]}")
                out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30).stdout
                freed, busy = ring.parse_free_ports(out)
                self.assertEqual(freed, [str(prima.pid)])
                self.assertEqual([p for p, _ in busy], [str(ports[1])])
                self.assertIsNotNone(prima.wait(timeout=10))  # stopped
                self.assertIsNone(other.poll())               # left alone
            finally:
                for p in (prima, other):
                    p.kill()

    def test_log_status_explains_known_errors(self):
        st = ring.log_status("libc++abi: terminating due to uncaught exception of type std::runtime_error: "
                             "Engine posixaio and sync not loadable, fio test failed\n")
        self.assertIn("-t 8", st["error"])
        self.assertTrue(ring.log_status("...\nNo layer is assigned to me, exit.\n")["left_out"])
        self.assertFalse(ring.log_status("Using window size: 16, GPU layers: 0\n")["left_out"])

    def test_extra_flags_pass_through_but_cannot_inject(self):
        s = ring.RingSettings("M.gguf", extra_args="--data-port 9100 '; rm -rf ~'")
        cmd = ring.launch_command(self.ring, 1, s)
        self.assertIn("--data-port 9100", cmd)
        self.assertIn(shlex.quote("; rm -rf ~"), cmd)  # one quoted argument, not a shell command

    def test_stop_and_status_commands_take_numbers_only(self):
        self.assertEqual(ring.stop_command("123"), "kill 123 2>/dev/null; sleep 1; kill -9 123 2>/dev/null; true")
        with self.assertRaises(ValueError):
            ring.stop_command("1; reboot")

    def test_log_status(self):
        self.assertEqual(ring.log_status("...\nUsing window size: 12, GPU layers: 0\n")["window"], 12)
        st = ring.log_status("llama_model_load: error loading model: failed to open M.gguf\n")
        self.assertIn("error loading model", st["error"])
        self.assertIsNone(ring.log_status("starting\n")["window"])

    def test_ports(self):
        self.assertEqual(ring.ports_line(4), "9000-9003 and 10000-10003")


class Models(unittest.TestCase):
    def test_presets_and_names(self):
        self.assertEqual(models.resolve("llama3.1-8b").file, "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf")
        m = models.resolve("bartowski/Foo-GGUF:Foo-Q4_K_M.gguf")
        self.assertEqual((m.file, m.url), ("Foo-Q4_K_M.gguf", "https://huggingface.co/bartowski/Foo-GGUF/resolve/main/Foo-Q4_K_M.gguf"))
        m = models.resolve("https://huggingface.co/a/b/blob/main/x.gguf")
        self.assertEqual(m.url, "https://huggingface.co/a/b/resolve/main/x.gguf")  # page links become download links
        self.assertEqual(models.resolve("https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/"
                                        "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf").label, "Llama 3.1 8B Instruct")

    def test_rejects(self):
        for bad in ("not a model", "a/b:file.bin", "https://huggingface.co/a/b/resolve/main/x$(id).gguf"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                models.resolve(bad)


class Flow(unittest.TestCase):
    """The whole app against the demo cluster."""

    def setUp(self):
        self.c = Controller(demo=True)
        wait(lambda: not any(d.status in ("new", "checking") for d in self.c.devices))

    def tearDown(self):
        self.c.stop_ring()

    def by(self, label):
        return next(d for d in self.c.devices if d.label == label)

    def fix_devices_and_model(self):
        c = self.c
        for d in c.devices:
            if d.status in ("unreachable", "noprima"):
                c.check(d.id)
        wait(lambda: not any(d.status in ("new", "checking") for d in c.devices))
        c.copy_model(c.model_file)
        wait(lambda: c.copy and c.copy["pct"] >= 100 and not any(d.status in ("new", "checking") for d in c.devices), 60)

    def test_first_check_finds_every_kind_of_device(self):
        s = {d.label: d.status for d in self.c.devices}
        self.assertEqual(s, {"Ubuntu desktop": "ready", "MacBook Air": "ready", "ThinkPad": "noprima",
                             "Android phone": "unreachable", "Old desktop": "windows"})
        snap = self.c.snapshot()
        row = next(r for r in snap["devices"] if r["label"] == "Android phone")
        self.assertEqual(row["status"], "Can't connect")
        self.assertIn("Connection refused", row["detail"])
        self.assertEqual(row["action"]["label"], "Retry")
        self.assertEqual(snap["selectedLine"], "2 devices selected")  # only ready ones count

    def test_add_device_validation(self):
        c = self.c
        for host, user, port, want in [("999.1.1.1", "u", 22, "IP address"), ("192.168.1.20", "u", 22, "already"),
                                       ("10.0.0.9", "", 22, "SSH user"), ("10.0.0.9", "u", 70000, "port"),
                                       ("10.0.0.9", "u; rm", 22, "SSH user")]:
            with self.subTest(host=host, user=user, port=port):
                self.assertFalse(c.add_device(host, user, port))
                self.assertIn(want, c.add_msg["text"])
        self.assertTrue(c.add_device("10.0.0.9", "prima", "22", label="Spare laptop"))
        wait(lambda: self.by("Spare laptop").status == "ready")
        self.assertIn(self.by("Spare laptop").id, c.selected)
        self.assertTrue(c.add_device("10.0.0.99", "prima", 22))
        wait(lambda: self.by("10.0.0.99").status == "unreachable")
        self.assertIn("timed out", self.by("10.0.0.99").error)
        c.remove_device(self.by("10.0.0.99").id)
        self.assertFalse(any(d.label == "10.0.0.99" for d in c.devices))

    def test_start_is_blocked_until_the_model_is_everywhere(self):
        c = self.c
        for d in c.devices:
            if d.status in ("unreachable", "noprima"):
                c.check(d.id)
        wait(lambda: not any(d.status in ("new", "checking") for d in c.devices))
        self.assertIn("missing on ThinkPad, Android phone", c.start_problems())
        self.assertFalse(c.start_ring())
        c.copy_model(c.model_file)
        wait(lambda: c.copy and c.copy["pct"] >= 100 and not any(d.status in ("new", "checking") for d in c.devices), 60)
        self.assertEqual(c.start_problems(), "")

    def local_gguf(self, name, size=1234):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / name
        path.write_bytes(b"\0" * size)
        return str(path)

    def test_upload_from_this_computer_goes_only_where_missing(self):
        c = self.c
        qwen = "qwen2.5-3b-instruct-q4_k_m.gguf"  # the Ubuntu desktop has it, the MacBook doesn't
        self.assertTrue(c.upload_model(self.local_gguf(qwen), qwen))
        self.assertEqual(c.model_file, qwen)
        self.assertEqual(c.copy["targets"], [self.by("MacBook Air").id])
        wait(lambda: c.copy["pct"] >= 100 and not any(d.status in ("new", "checking") for d in c.devices), 30)
        self.assertEqual(c.copy["error"], "")
        self.assertIn(qwen, self.by("MacBook Air").probe.models)
        self.assertEqual(c.start_problems(), "")
        self.assertTrue(any("uploaded" in line for line in c.log))

    def test_upload_of_a_file_not_in_the_list_adds_it(self):
        c = self.c
        name = "my-finetune-Q4_K_M.gguf"
        self.assertTrue(c.upload_model('"' + self.local_gguf(name, 777) + '"'))  # a pasted path keeps its quotes
        self.assertIn(name, [m.file for m in c.all_models()])
        wait(lambda: c.copy["pct"] >= 100 and not any(d.status in ("new", "checking") for d in c.devices), 30)
        for label in ("Ubuntu desktop", "MacBook Air"):
            self.assertEqual(c.cluster.device(self.by(label).host)["models"][name], 777)
        model = next(m for m in c.snapshot()["models"] if m["file"] == name)
        self.assertEqual(model["summary"], "On all 2 devices")

    def test_upload_refuses_bad_choices(self):
        c = self.c
        llama1b = "Llama-3.2-1B-Instruct-Q4_K_M.gguf"
        for args, want in [(("",), "No file chosen"),
                           ((self.local_gguf("notes.txt"),), "isn't one"),
                           ((self.local_gguf("other.gguf"), llama1b), "same file name"),
                           ((str(Path(self.local_gguf("x.gguf")).with_name("gone.gguf")),), "Can't find")]:
            with self.subTest(args=args):
                self.assertFalse(c.upload_model(*args))
                self.assertIn(want, c.model_msg["text"])
        self.assertIsNone(c.copy)
        c.set_selected(self.by("Ubuntu desktop").id, False)
        c.set_selected(self.by("MacBook Air").id, False)
        self.assertFalse(c.upload_model(self.local_gguf(llama1b), llama1b))
        self.assertIn("Pick devices first", c.model_msg["text"])

    def test_upload_button_shows_only_when_a_device_is_missing_the_model(self):
        c = self.c
        snap = {m["file"]: m for m in c.snapshot()["models"]}
        self.assertFalse(snap["Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"]["canUpload"])  # on both devices
        self.assertTrue(snap["Llama-3.2-1B-Instruct-Q4_K_M.gguf"]["canUpload"])

    def test_extra_flags_with_an_unclosed_quote_block_start_without_breaking_the_app(self):
        # Used to freeze the app: every snapshot raised "No closing quotation", and the
        # saved setting kept it frozen after a restart.
        self.fix_devices_and_model()
        c = self.c
        self.assertEqual(c.start_problems(), "")
        c.set_option("extra_args", '--note "test')
        self.assertEqual(c.extra_args, '--note "test')        # kept as typed, to fix in place
        snap = c.snapshot()                                     # the screens still build
        self.assertIn("check your quotes", snap["problem"])
        self.assertFalse(snap["canStart"])
        self.assertEqual(len(snap["commands"]), 1)
        self.assertIn("No closing quotation", snap["commands"][0])
        self.assertFalse(c.start_ring())                       # refused up front, no thread
        self.assertEqual(c.ring["status"], "idle")
        c.set_option("extra_args", '--note "test"')
        snap = c.snapshot()
        self.assertEqual(snap["problem"], "")
        self.assertTrue(snap["canStart"])
        self.assertIn("--note test", snap["commands"][0])

    def test_halda_needs_highs_on_rank0(self):
        self.fix_devices_and_model()
        c = self.c
        c.set_split_mode("halda")
        c.move(self.by("Ubuntu desktop").id, 1)  # MacBook (no HiGHS) becomes rank 0
        self.assertIn("HiGHS", c.start_problems())
        c.move(self.by("Ubuntu desktop").id, -1)
        self.assertEqual(c.start_problems(), "")
        c.set_split_mode("manual")
        c.set_window(self.by("ThinkPad").id, 0)
        self.assertIn("at least 1 layer", c.start_problems())

    def test_ring_chat_benchmark_and_stop(self):
        self.fix_devices_and_model()
        c = self.c
        for d, w in zip(c.ring_devices(), [12, 12, 6, 2]):
            c.set_window(d.id, w)
        snap = c.snapshot()
        self.assertIn("--layer-window 12,12,6,2", snap["commands"][0])
        self.assertIn("ssh termux@192.168.1.44 -p 8022", snap["commands"][3])
        self.assertTrue(c.start_ring())
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "running", c.ring["error"])
        self.assertEqual([m["window"] for m in c.ring["members"]], [12, 12, 6, 2])
        self.assertTrue(any("chat server ready" in line for line in c.log))
        # chat
        self.assertFalse(c.send_chat("   "))
        self.assertTrue(c.send_chat("hello " * 200))
        self.assertFalse(c.run_benchmark("833"))  # not while a reply is coming
        wait(lambda: not c.chat_busy, 30)
        reply = c.snapshot()["chat"]["messages"][-1]
        self.assertIn("first word after", reply["meta"])
        self.assertIn("demo cluster", reply["text"])
        # benchmark
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        c.bench_dir = Path(tmp.name)
        self.assertTrue(c.run_benchmark("833"))
        self.assertFalse(c.send_chat("hi"))  # chat pauses during a benchmark
        wait(lambda: not c.bench["busy"], 120)
        self.assertEqual(c.bench["msg"], "")
        res = c.snapshot()["bench"]["result"]
        # rank 0's logs are kept, since restarting the chat server overwrites them on the device
        saved = next(Path(tmp.name).iterdir())
        self.assertEqual(sorted(p.name for p in saved.iterdir()),
                         ["pipelining-off-rank0.log", "pipelining-on-rank0.log", "result.json"])
        self.assertIn("stage_timing:", (saved / "pipelining-on-rank0.log").read_text())
        self.assertIn("Logs saved in", res["note"])
        self.assertTrue(res["same"])
        self.assertGreater(c.bench["result"]["off_ms"], c.bench["result"]["on_ms"])
        self.assertAlmostEqual(c.bench["result"]["tokens"], 833, delta=10)  # the demo counts words as tokens
        self.assertEqual(len(res["charts"]), 2)
        self.assertEqual(len(res["charts"][0]["rows"]), 4)
        wait(lambda: c.ring["status"] == "running", 60)  # the chat server comes back
        # last prompt benchmark
        self.assertTrue(c.run_benchmark("last"))
        wait(lambda: not c.bench["busy"], 120)
        self.assertEqual(c.bench["result"]["tokens"], 200)
        wait(lambda: c.ring["status"] == "running", 60)
        # stop
        c.stop_ring()
        snap = c.snapshot()
        self.assertEqual(snap["ringStatus"], "stopped")
        self.assertFalse(snap["chat"]["canSend"])
        self.assertTrue(snap["sidebar"]["canRestart"])
        self.assertEqual(len(c.cluster.procs), 0)  # nothing left running on the devices

    def test_halda_ring_reads_the_split_from_rank0(self):
        self.fix_devices_and_model()
        c = self.c
        c.set_split_mode("halda")
        c.start_ring()
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "running", c.ring["error"])
        self.assertEqual(sum(c.ring["halda"]), 32)
        self.assertEqual([r["label"] for r in c.snapshot()["measured"]], [d.label for d in c.ring_devices()])

    def test_a_device_without_the_model_fails_the_ring_with_its_error(self):
        c = self.c
        for d in c.devices:
            if d.status in ("unreachable", "noprima"):
                c.check(d.id)
        wait(lambda: not any(d.status in ("new", "checking") for d in c.devices))
        # skip the app's own check, as if the file was deleted after the last device check
        c.start_problems = lambda: ""
        c.start_ring()
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "failed")
        self.assertIn("error loading model", c.ring["error"])
        self.assertEqual(len(c.cluster.procs), 0)  # the app stopped the ranks that did start

    def test_start_while_running_restarts_with_the_new_settings(self):
        # Start on a running ring used to launch a second one, which failed with "Address
        # already in use" and left the first one running where the app couldn't stop it
        self.fix_devices_and_model()
        c = self.c
        for d, w in zip(c.ring_devices(), [12, 12, 6, 2]):
            c.set_window(d.id, w)
        c.start_ring()
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        for d in c.ring_devices():
            c.set_window(d.id, 8)
        self.assertTrue(c.start_ring())
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "running", c.ring["error"])
        self.assertEqual([m["window"] for m in c.ring["members"]], [8, 8, 8, 8])
        self.assertEqual(len(c.cluster.procs), 4)  # the first ring's processes are gone
        self.assertTrue(any("stopping the running ring first" in line for line in c.log))
        self.assertEqual(c.snapshot()["startLabel"], "Restart with these settings")

    def test_prima_left_running_from_before_is_stopped_first(self):
        # from a closed app, a crash, or a ring started by hand: it holds rank 0's ports
        self.fix_devices_and_model()
        c = self.c
        r0 = c.ring_devices()[0]
        old = c.cluster.start(r0.host, "nohup env ./llama-server -m ~/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf "
                                       "--world 2 --rank 0 -ub 512")
        c.start_ring()
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "running", c.ring["error"])
        self.assertNotIn(old, c.cluster.procs)
        self.assertTrue(any("left running from before" in line for line in c.log))

    def test_a_port_held_by_another_program_is_named(self):
        self.fix_devices_and_model()
        c = self.c
        c.cluster.device(c.ring_devices()[0].host)["foreign"] = {8080: "python3"}
        c.start_ring()
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "failed")
        self.assertIn("port 8080 is in use by python3", c.ring["error"])
        self.assertEqual(len(c.cluster.procs), 0)  # nothing was started

    def test_stop_during_a_benchmark_stops_it_for_good(self):
        self.fix_devices_and_model()
        c = self.c
        c.start_ring()
        wait(lambda: c.ring["status"] == "running", 60)
        c.run_benchmark("833")
        wait(lambda: c.ring["status"] == "benchmark" and c.cluster.procs, 60)
        self.assertTrue(c.snapshot()["sidebar"]["canStop"])
        c.stop_ring()
        wait(lambda: not c.bench["busy"], 60)
        self.assertEqual(c.bench["msg"], "Benchmark stopped.")
        time.sleep(1)  # the benchmark used to carry on and restart the chat server after Stop
        self.assertEqual(c.ring["status"], "stopped")
        self.assertEqual(len(c.cluster.procs), 0)

    def test_halda_can_leave_a_slow_device_out(self):
        self.fix_devices_and_model()
        c = self.c
        c.set_split_mode("halda")
        slow = c.ring_devices()[-1]
        c.cluster.device(slow.host)["cost"] = 100  # too slow for even one layer
        c.start_ring()
        wait(lambda: c.ring["status"] in ("running", "failed"), 60)
        self.assertEqual(c.ring["status"], "running", c.ring["error"])  # not a failure
        self.assertTrue(c.ring["members"][-1].get("left_out"))
        self.assertEqual(c.ring["halda"][-1], 0)
        snap = c.snapshot()
        self.assertEqual(snap["members"][-1]["status"], "Left out")
        self.assertIn(f"Halda left out {slow.label}", snap["ringLine"])

    def test_rank0_needs_llama_server_but_workers_dont(self):
        self.fix_devices_and_model()
        c = self.c
        mac = self.by("MacBook Air")
        c.cluster.device(mac.host)["server"] = False
        c.check(mac.id)
        wait(lambda: mac.status not in ("new", "checking"))
        self.assertEqual(mac.status, "ready")  # still fine as a worker
        row = next(r for r in c.snapshot()["devices"] if r["label"] == "MacBook Air")
        self.assertIn("not rank 0", row["prima"])
        self.assertEqual(c.start_problems(), "")
        c.move(mac.id, -1)  # now it is rank 0
        self.assertIn("llama-server", c.start_problems())

    def test_benchmark_of_last_prompt_needs_one(self):
        self.fix_devices_and_model()
        c = self.c
        c.start_ring()
        wait(lambda: c.ring["status"] == "running", 60)
        self.assertFalse(c.run_benchmark("last"))
        self.assertIn("Send a chat prompt first", c.bench["msg"])


class Settings(unittest.TestCase):
    def test_settings_persist(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "state.json"
            c = Controller(state_file=f)
            c.add_device("10.1.1.1", "prima", 22, label="A")
            c.set_option("chunk", 256)
            c.set_option("chunk", "nonsense")  # ignored, not a crash
            c.set_split_mode("halda")
            c2 = Controller(state_file=f)
            self.assertEqual([d.label for d in c2.devices], ["A"])
            self.assertEqual((c2.chunk, c2.split_mode), (256, "halda"))

    def test_settings_folder_on_each_platform(self):
        from unittest import mock
        from prima_control import ssh
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.object(ssh.sys, "platform", "darwin"), mock.patch.object(ssh.Path, "home", return_value=home):
                self.assertEqual(ssh.app_dir(), home / "Library" / "Application Support" / "prima-control")
            with mock.patch.object(ssh.sys, "platform", "linux"), mock.patch.object(ssh.Path, "home", return_value=home), \
                    mock.patch.dict(ssh.os.environ, {"XDG_CONFIG_HOME": ""}):
                self.assertEqual(ssh.app_dir(), home / ".config" / "prima-control")
            with mock.patch.object(ssh.sys, "platform", "win32"), mock.patch.dict(ssh.os.environ, {"APPDATA": str(home / "AppData")}):
                self.assertEqual(ssh.app_dir(), home / "AppData" / "prima-control")
            self.assertTrue((home / "Library" / "Application Support" / "prima-control").is_dir())

    def test_the_window_remembers_light_or_dark(self):
        from prima_control.api import Api
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "ui.json"
            api = Api(Controller(demo=True), prefs_file=f)
            self.assertIsNone(api.get_pref("mode"))  # nothing saved yet: the UI follows Windows
            for mode in ("dark", "light", "system"):
                self.assertTrue(api.set_pref("mode", mode))
                self.assertEqual(Api(None, prefs_file=f).get_pref("mode"), mode)  # a new window reads it back
            self.assertFalse(api.set_pref("mode", "neon"))  # only the three choices
            self.assertFalse(api.set_pref("anything", "dark"))  # only known keys
            self.assertEqual(api.get_pref("mode"), "system")
            f.write_text("not json")
            self.assertIsNone(api.get_pref("mode"))  # a broken file is ignored, not a crash
            self.assertTrue(api.set_pref("mode", "dark"))
            self.assertEqual(api.get_pref("mode"), "dark")


if __name__ == "__main__":
    unittest.main()
