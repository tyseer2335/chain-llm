# Chain LLM desktop app

A desktop app (macOS, Windows and Linux) for running prima.cpp on your own laptops, instead of typing commands on each one. You add the laptops by IP address; the app connects to them over SSH, checks them, gets the model onto each, starts prima.cpp as a ring, and gives you a chat window and a pipelining benchmark.

prima.cpp itself is unchanged: the app runs the same `llama-cli` / `llama-server` commands that `local/node/start-ring.sh` builds, and the "Show commands" panel shows them.

It has a light and a dark mode (System follows your computer's setting; the switch is at the bottom of the sidebar and the choice is remembered). Screenshots of each screen, taken in demo mode, are in [docs/screenshots](docs/screenshots/). The fonts (Host Grotesk, Atkinson Hyperlegible Mono, both under the SIL Open Font License) ship in `chain_llm/ui/fonts/`, so the app needs no internet connection.

## Start it

The first start sets up a Python environment in `app/.venv` (Python 3.12 or newer) and installs what the app needs; after that it opens straight away.

**macOS or Linux**, from a terminal:

```
app/run.sh            the app
app/run.sh --demo     simulated laptops, to try every screen without devices
```

On macOS the window uses the system's WebKit (macOS 13 or newer). On Linux it needs GTK (`sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1`, then recreate `.venv` with `--system-site-packages`) or Qt (`app/.venv/bin/pip install "pywebview[qt]"`); without either, the app opens in your browser instead.

**Windows**: double-click `app\run.bat`, or run `run.bat --demo` from a terminal. The window uses Edge WebView2, which Windows 10 and 11 have.

Settings (devices, last choices, the colour mode) are kept in `~/Library/Application Support/chain-llm` on macOS, `~/.config/chain-llm` on Linux and `%APPDATA%\chain-llm` on Windows.

`--browser` opens the same UI in your web browser instead of a window (at http://127.0.0.1:8765, reachable from this computer only).

## What each laptop needs (once)

The computer running the app can be a Mac, a Linux machine or a Windows PC, and a Mac or Linux machine can also be one of the laptops in the ring. The laptops in the ring need:

- **macOS, Linux, or Android with Termux.** prima.cpp has no Windows build, so a Windows laptop can control the ring but not be in it.
- **SSH on, with your key.** macOS: System Settings > General > Sharing > Remote Login. Linux: `sudo apt install openssh-server`. Termux: `pkg install openssh && sshd` (port 8022). Then copy your public key into `~/.ssh/authorized_keys` on the device (`ssh-copy-id user@ip` from a Mac or Linux machine). The app uses your keys from ssh-agent or your `.ssh` folder and never stores passwords.
- **prima.cpp built** in `~/prima.cpp` (or the folder you give when adding the device). The app shows the build steps if it's missing. Every device needs `llama-cli`; rank 0 also needs `llama-server` (the chat server), and HiGHS (`make USE_HIGHS=1`) when Halda picks the split.
- **Ports 9000+ and 10000+** (one each per device in the ring) open between the devices, and port 8080 on rank 0 for the chat.

## The screens

1. **Devices.** Add a laptop by IP, SSH user and port. The app checks it over SSH: OS, cores, free memory, whether prima.cpp is built (and with HiGHS), and which models are in its models folder. Devices are remembered between runs.
2. **Model and ring.** Every device needs its own copy of the model. "Download" makes each device fetch it from Hugging Face; for a file with no link, "Copy" sends it through this computer. If you already have the `.gguf` on this computer, "Upload from this computer" copies it over SSH to every device in the ring that's missing it (useful when a device has slow or no internet); the file name must match the model's. Then set the ring order (rank 0 runs the chat server), the layer split (Halda, or `--layer-window` by hand), pipelining (`PRIMA_PIPELINE`), the chunk size (`-ub`), the depth and the context size. "Extra prima.cpp flags" passes anything else straight through.
3. **Start the ring.** The app starts prima.cpp on every device (the others first, rank 0 last), follows each device's log, and waits for rank 0's `/health`. With Halda it shows the measurements and split from rank 0's log; a device Halda gives no layers leaves the ring, and the app shows it as left out rather than failed. Cancel stops everything.
4. **Chat and benchmark.** Chat streams replies from rank 0's chat server and shows the time to first word. Benchmark runs a prompt with pipelining off and then on (pipelining is fixed when prima.cpp starts, so it restarts the ring for each run), with stage timing on, and shows both times, whether the outputs match, and each device's busy and waiting time. Its numbers come from rank 0's log, read by `chain_llm/parse_log.py` and `stages.py`. Rank 0's log from each run, and the result, are saved in the settings folder under `benchmarks/<date-time>/`.

**Starting again.** Change any setting and press Start: if a ring is running, the app stops it first (the button reads "Restart with these settings"). Before any ring starts, each device stops prima.cpp left running from before (the app closed mid-run, a crash, or a ring started by hand), so a new ring doesn't fail with "Address already in use". If some other program holds one of the ports, the app names it instead of starting. Stop works at any time, including during a benchmark, and the ring then stays stopped.

Closing the app stops prima.cpp on every device.

On each device the app keeps its logs in `~/.chain-llm/` (`rank<N>.log`), which is the first place to look when a device fails to start.

## How it's built

| Part | File |
|---|---|
| SSH (paramiko; a new host's key is remembered and then checked) | `chain_llm/ssh.py` |
| The device check script (Linux, macOS, Termux; recognises Windows) | `chain_llm/devices.py` |
| prima.cpp commands, as `start-ring.sh` builds them | `chain_llm/ring.py` |
| Chat with rank 0's llama-server | `chain_llm/chat.py` |
| State, background jobs, benchmark | `chain_llm/controller.py` |
| What each screen shows | `chain_llm/view.py` |
| The window and the UI | `chain_llm/__main__.py`, `api.py`, `ui/` |
| Reading rank 0's log, and the benchmark prompts | `chain_llm/parse_log.py`, `stages.py`, `prompts.py` |
| The simulated cluster behind `--demo` and the tests | `chain_llm/demo.py` |

Tests: `cd app && .venv/bin/python -m unittest discover -s tests -v` in the environment `run.sh` sets up, or `python3` after `python3 -m pip install paramiko httpx` (as CI does). They take about three minutes. They check the commands sent over SSH and how the answers are read, and run the whole flow against the simulated cluster.

## On real devices

The app has run a two-Mac ring (an M3 and an M2 Pro, Llama 3.1 8B, 16 layers each) over a phone hotspot: 833 tokens in 7 chunks went from 25 s to 14–15 s with pipelining (1.74×, the same output both ways, in two runs).

Those first runs found what the simulated cluster had missed, all fixed now and covered by tests:

- **"Address already in use" after a restart.** Start on a running ring started a second one on the same ports, and left the first running where the app couldn't stop it; a benchmark carried on, and restarted the chat server, after Stop. Start now stops the running ring, every start first stops prima.cpp left on the devices, and Stop ends a benchmark. The launch command also puts only prima.cpp in the background, so the pid the app records is prima.cpp's own with sh and bash as well as zsh (`a && b &` backgrounds a subshell running both).
- **A Mac with no models failed its check.** A Mac's SSH runs zsh, which stops a script at a file pattern that matches nothing. The device check and the port cleanup now run with `sh`.
- **Halda's disk test failed on a 10-core Mac.** fio, which prima.cpp runs to measure the disk, keeps every job in one shared memory segment, and macOS allows 4 MB by default: more than 8 threads didn't fit. prima.cpp now runs at most 8 fio jobs on macOS (`common/profiler.cpp`); a device still on an older build gets a hint to add `-t 8`.
- **Halda leaving a device out failed the ring.** With a model that fits on one Mac, Halda put every layer there and the other Mac exited; that is now shown as "left out".
- **Every device needed `llama-server`**, though only rank 0 runs it.
- **The benchmark's logs were lost** when the chat server restarted after it; the app now keeps rank 0's logs.

The simulated cluster now models the ring's ports, so a second ring on the same ports fails there as it does on real devices.
