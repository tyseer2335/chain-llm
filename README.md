# Chain LLM

**Faster first responses for large language models running on a ring of everyday devices, and a desktop app to run them.**

We build on [prima.cpp](https://github.com/Lizonghang/prima.cpp), which runs 30-70B language models across a home cluster of laptops, desktops and phones over Wi-Fi by splitting the model's layers across them. We had two goals:

1. **Cut the wait for the first token.** prima.cpp is fast at generating each token once it gets going, but the wait before the **first** token (time to first token, TTFT) can be long, and it grows with prompt length, because the prompt goes around the ring one chunk at a time while every other device waits. Chain LLM lets the devices work on different chunks of the same prompt at once, with the output unchanged.
2. **Put a UI on a command-line tool.** prima.cpp only has a command line: you start it by hand on every device, each with its own rank, addresses and flags. Our desktop app does that for you over SSH from one computer, and adds a chat window and a benchmark.

| | Without pipelining | With Chain LLM | |
|---|---|---|---|
| **Model too big for memory** (Llama-3.1-8B, 1024-token prompt) | 400 s | 130 s | **3.07× faster**, each device reads its layers from disk once instead of 5-8 times |
| **Model fits in memory** (Llama-3.1-8B, 833-token prompt) | 207-210 s | 144-147 s | **1.41-1.46× faster** with only two chunks |
| **Output** | | | Identical in every cluster run |

<p align="center">
  <img src="app/docs/screenshots/05-starting-dark.png" width="820" alt="the Chain LLM desktop app starting a two-device ring: the ring drawn as a loop with each device's status, a checklist per device, and the live log">
  <br><em>The desktop app starting a ring (demo mode)</em>
</p>

---

## Contents

1. [The idea in one minute](#the-idea-in-one-minute)
2. [Results](#results)
3. [Try it](#try-it)
4. [The desktop app](#the-desktop-app)
5. [How prima.cpp works](#how-primacpp-works)
6. [Repository layout](#repository-layout)
7. [Run the tests](#run-the-tests)
8. [Project status](#project-status)
9. [Documentation](#documentation)
10. [Running prima.cpp by hand](#running-primacpp-by-hand)
11. [Credits and license](#credits-and-license)

---

## The idea in one minute

prima.cpp splits a model's layers across devices arranged in a ring. A prompt travels around the ring, and each device runs its share of the layers. Today the prompt goes around **one chunk at a time**, so while one device works, every other device waits:

```
Today (one chunk at a time)           Chain LLM (chunks in a pipeline)

time →  t1   t2   t3   t4   t5   t6   time →  t1   t2   t3   t4
Dev A  [c1]           [c2]            Dev A  [c1] [c2] [c3]
Dev B       [c1]           [c2]       Dev B       [c1] [c2] [c3]
Dev C            [c1]           [c2]  Dev C            [c1] [c2] [c3]
```

Each chunk still sees every chunk before it (through each device's KV cache), so the output does not change. Three things make that work:

- **Round order.** When a model is too big for memory, each device runs a small *window* of layers per pass, and the ring makes several passes. We send every chunk through pass 1 before any enters pass 2. Each device then needs one window in memory at a time, and reads each window from disk once per prompt instead of once per chunk, which is where the 3.07× comes from.
- **Per-chunk state.** Overlapping chunks naively makes llama.cpp's KV cache silently produce garbage, with no error. Every device keeps a table of chunks and restores each chunk's place in the cache before working on it.
- **Tagged messages.** Every message between devices says which chunk and pass it is. Workers just follow the tags; only rank 0 decides what to send next.

The full design is in [docs/pipelining-design.md](docs/pipelining-design.md).

## Results

The first two results come from four simulated home devices: cloud machines limited to the memory, CPU, disk speed and Wi-Fi of a desktop, two laptops and a phone. All runs are CPU only.

- **Low memory.** Four devices with 0.75-1.5 GB each run Llama-3.1-8B (4.9 GB), so they must stream weights from disk. Without pipelining every worker re-read its layers for each of the 8 chunks (5-8 GB per device); with round order each read them once (about 1 GB), and prompt time fell from 400 s to 130 s, three runs each way. The slowest device was busy 121 of the 130 s, so the ring ran at its bottleneck.
- **Fits in memory.** 1.41× on a one-pass split and 1.46× on a two-pass split, two runs each. Each device's compute time did not change; the gain is entirely less waiting.
- **Two real MacBooks.** An 833-token prompt went from 25 s to 14-15 s (1.74×), two runs.
- **Correctness.** On five laptop rings covering the protocol's edge cases, pipelined output matched the original in 82 of 83 runs. The unmodified system itself differs in about 2 of 60 runs at temperature 0, so these runs can't tell the two rates apart.

Settings for each run are in [docs/pipelining-implementation-plan.md](docs/pipelining-implementation-plan.md).

## Try it

There are three ways to try it, from quickest to closest to real use.

### 1. The desktop app, simulated devices (2 minutes)

```bash
app/run.sh --demo          # macOS or Linux
app\run.bat --demo         # Windows
```

The first run sets up Python (3.12 or newer) and the app's packages. Every screen works against a simulated cluster, with no devices or prima.cpp needed. See [the desktop app](#the-desktop-app).

### 2. A real ring on your laptop (Docker, 5 minutes)

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) with at least 8 GB of memory allocated.

```bash
./chain start                          # build from your code, start a 3-node ring
./chain prompt "Why is the sky blue?"  # ask a question
./chain chat                           # or have a conversation
./chain stop
```

`start` downloads a small model (Qwen2.5 0.5B, ~470 MB), splits its 24 layers 8/8/8 across three containers, and waits until it's ready:

```
starting a 3-node ring: qwen2.5-0.5b-instruct-q4_k_m.gguf, layers 8,8,8
rank 0: Using window size: 8, GPU layers: 0
rank 1: Using window size: 8, GPU layers: 0
rank 2: Using window size: 8, GPU layers: 0
ready at http://127.0.0.1:8080
```

Turn on pipelining with `./chain start PIPELINE_PROMPT=1`. Other models: `./chain models` lists them, and `./chain start MODEL=llama3.2-3b NODES=4` uses one. All containers share your laptop's CPU, so treat speeds as rough.

> Models go in `download/`, which git ignores. Never commit `.gguf` files.

### 3. Real laptops

Run the desktop app without `--demo` and add each laptop by IP address. Each laptop needs macOS or Linux, prima.cpp built, and SSH turned on with your key; the app's [README](app/README.md) has the steps.

## The desktop app

Chain LLM has a desktop app for macOS, Windows and Linux that runs prima.cpp across your own laptops, so you don't type the ring commands on each one. You run it on **one** computer; the other laptops just need SSH and prima.cpp.

```mermaid
flowchart LR
    app["Your computer<br/>Chain LLM (the only UI)"]
    a["Laptop A · rank 0<br/>chat server"]
    b["Laptop B · rank 1"]
    c["Laptop C · rank 2"]
    app -- "SSH: check, copy model,<br/>start, stop, read logs" --> a & b & c
    app -- "chat" --> a
    a --> b --> c --> a
```

<table>
  <tr>
    <td width="50%"><img src="app/docs/screenshots/01-devices-dark.png" alt="Devices screen: add laptops by IP; each row shows its OS, memory, prima.cpp and models, and a status such as Ready or Can't connect"></td>
    <td width="50%"><img src="app/docs/screenshots/03-model-and-ring-light.png" alt="Model and ring screen: pick a model and see which devices have it, then the ring order and layer split"></td>
  </tr>
  <tr>
    <td><b>1. Devices.</b> Add laptops by IP. The app checks each over SSH: OS, cores, free memory, prima.cpp, models.</td>
    <td><b>2. Model and ring.</b> Get the model onto every device (download, copy, or upload from this computer), then set the ring order, layer split and pipelining.</td>
  </tr>
  <tr>
    <td><img src="app/docs/screenshots/06-running-light.png" alt="Start the ring screen with both devices ready and the ring drawn in blue"></td>
    <td><img src="app/docs/screenshots/07-chat-and-benchmark-dark.png" alt="Chat and benchmark screen: a chat reply and a benchmark result comparing pipelining off and on"></td>
  </tr>
  <tr>
    <td><b>3. Start the ring.</b> Workers start first, then rank 0. The ring shows each device's status live.</td>
    <td><b>4. Chat and benchmark.</b> Chat through rank 0, or compare pipelining off and on on the same prompt.</td>
  </tr>
</table>

It has light and dark modes (System follows your computer), and runs plain prima.cpp commands, which "Show commands" displays. Screenshots are from demo mode. Details: [app/README.md](app/README.md).

## How prima.cpp works

The basics you need before touching the code:

- **Ring of devices.** Each device (a *rank*) runs some of the model's layers, then passes the intermediate results (*activations*) to the next device. Rank 0 is the *master*: it takes the prompt and produces the output.
- **Rounds.** If the model is too big, each device holds a small *window* of layers per round, and the ring makes several rounds per token.
- **Weights load from disk on demand** (`mmap`), so devices with little RAM still work. They read the next window while others compute (*prefetching*).
- **Halda** is the scheduler on rank 0. It profiles every device (CPU speed, RAM, disk speed) and solves an optimization problem to decide how many layers each device gets. It may drop slow devices entirely.

Where things live in the code:

| What | Where |
|---|---|
| Ring send/receive, per-device decode loop, **our pipelining** | `src/llama.cpp` (`llama_decode_internal`, `llama_send_tensors`, `llama_recv_tensors`) |
| Halda scheduler | `common/common.cpp` (`assign_layers_to_device`) |
| Device profiler | `common/profiler.cpp` |
| Command-line program | `examples/main/main.cpp` (`llama-cli`) |

## Repository layout

Most of this repo is upstream prima.cpp and llama.cpp code. Ours:

```
src/llama.cpp                   # the pipelining engine (about 1,080 added lines)
app/                            # the desktop app
chain                           # rings of Docker containers on your computer: ./chain help
local/                          # scripts behind ./chain, the ring check, correctness and low-memory tests
.devops/chain-node.Dockerfile   # the image every container runs
.github/workflows/              # CI: app tests + lint, ring check
docs/
  pipelining-design.md          # design, cost model and checks for the engine
  pipelining-implementation-plan.md   # every engine step with its tests and results
```

## Run the tests

| What | Command | In CI |
|---|---|---|
| **Desktop app** (against a simulated cluster, plus the log reader) | `python3 -m pip install paramiko httpx`, then<br/>`cd app && python3 -m unittest discover -s tests` | `app.yml` |
| **Lint** (undefined names, unused imports) | `pip install ruff && ruff check --isolated --select F,E9 app` | `app.yml` |
| **Engine ring check** (3-node ring in Docker) | `./chain check` | `ring-check.yml` |
| **Engine correctness** (same text with pipelining off and on, on 5 ring shapes) | `local/correctness-test.sh` (about 3 minutes; needs `./chain models add llama3.2-1b`) | Run by hand |

Run `./chain check` before opening a PR that touches the C++ code.

**Measure it yourself**

- **Disk reads vs. memory:** `PIPE=0 RAM=280m local/lowmem-test.sh`, then `PIPE=1`; vary `RAM=` (220m-1g).
- **Per-device timing:** run rank 0 with `PRIMA_STAGE_TIMING=1`, save its log, then `cd app && python3 -m chain_llm.stages rank0.log`.

## Project status

| Piece | Status |
|---|---|
| Pipelining engine: round order, per-chunk state, tagged messages, any number of rounds | Done; off by default, on with `PRIMA_PIPELINE=1` |
| Low-memory rings | Measured: 3.07× faster, each device reads its layers once |
| Rings that fit in memory | Measured: 1.41-1.46× with two chunks |
| Desktop app | Done, and run on two real Macs (1.74× on an 833-token prompt) |
| GPU support | Not started; every ring so far is CPU only |
| Automatic chunk size, and a layer split tuned for pipelining | Not started |
| Compressed activations | Not started |

## Documentation

| Document | What's in it |
|---|---|
| [docs/pipelining-design.md](docs/pipelining-design.md) | The engine's design, the cost model, and the checks behind it |
| [docs/pipelining-implementation-plan.md](docs/pipelining-implementation-plan.md) | Each engine step with its tests, settings and results |
| [app/README.md](app/README.md) | The desktop app: setup on each system, what each laptop needs |

## Running prima.cpp by hand

Useful for debugging. Build with `make USE_HIGHS=1 -j` (rank 0 needs HiGHS), then run one process per device:

```bash
# on each device, with its own rank and the next device's IP
./llama-cli -m model.gguf --world 3 --rank 0 --master <rank0-ip> --next <rank1-ip> --prefetch -p "Hello"
./llama-cli -m model.gguf --world 3 --rank 1 --master <rank0-ip> --next <rank2-ip> --prefetch
./llama-cli -m model.gguf --world 3 --rank 2 --master <rank0-ip> --next <rank0-ip> --prefetch
```

- Add `--layer-window 8,8,8` on rank 0 to fix the layer split instead of letting Halda decide.
- Set `PRIMA_PIPELINE=1` on rank 0 to turn on pipelined prompt processing.
- Ports `9000 + rank` and `10000 + rank` must be reachable between devices.

See the [upstream prima.cpp README](https://github.com/Lizonghang/prima.cpp#readme) for all options, supported models and the FAQ.

## Credits and license

This project is a fork of **prima.cpp** by Zonghang Li et al., which is built on [llama.cpp](https://github.com/ggerganov/llama.cpp). All credit for the original system goes to its authors:

```bibtex
@inproceedings{li2026primacpp,
  title={Prima.cpp: Fast 30-70B LLM Inference on Heterogeneous and Low-Resource Home Clusters},
  author={Li, Zonghang and Li, Tao and Feng, Wenjiao and Xiao, Rongxing and She, Jianshu and Huang, Hong and Guizani, Mohsen and Yu, Hongfang and Ho, Qirong and Xiang, Wei and Liu, Xue},
  booktitle={14th International Conference on Learning Representations},
  year={2026},
  url={https://iclr.cc/virtual/2026/poster/10008093}
}
```

Licensed under the MIT License, same as upstream. See [LICENSE](LICENSE).
