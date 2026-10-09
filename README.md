# prima-batched

**Faster first responses for LLMs running on a cluster of everyday devices.**

This is our CSC490 (Fall 2026) project. We build on [prima.cpp](https://github.com/Lizonghang/prima.cpp), which runs 30–70B language models across a home cluster of laptops, desktops and phones over Wi-Fi. prima.cpp is fast at generating each token once it gets going. But the wait before the **first** token (time-to-first-token, or TTFT) can be long, and it grows with prompt length. Our goal is to cut that wait.

> **Status:** early development. Infrastructure is being built on the `infra/part4` branch. The research changes haven't started yet. See [Project status](#project-status).

---

## Contents

1. [The idea in one minute](#the-idea-in-one-minute)
2. [How prima.cpp works](#how-primacpp-works)
3. [Repository layout](#repository-layout)
4. [Quick start (local, 5 minutes)](#quick-start-local-5-minutes)
5. [Our environments: dev and prod](#our-environments-dev-and-prod)
6. [Development workflow](#development-workflow)
7. [How prod works](#how-prod-works)
8. [Team rules](#team-rules)
9. [Project status](#project-status)
10. [Credits and license](#credits-and-license)

---

## The idea in one minute

prima.cpp splits a model's layers across devices arranged in a ring. A prompt travels around the ring, and each device runs its share of the layers.

Today, the prompt goes around the ring **as one block**, so while one device works, every other device waits:

```
Today (one chunk at a time)           Our approach (chunks in a pipeline)

time →  t1   t2   t3   t4   t5   t6   time →  t1   t2   t3   t4
Dev A  [p1]           [p2]            Dev A  [c1] [c2] [c3]
Dev B       [p1]           [p2]       Dev B       [c1] [c2] [c3]
Dev C            [p1]           [p2]  Dev C            [c1] [c2] [c3]
```

We're making two changes:

1. **Pipelined prompt processing.** Split long prompts into chunks so devices work at the same time instead of taking turns. This doesn't change the output: each chunk still sees everything before it, through the KV cache on each device.
2. **Compressed activations.** Devices currently send each other uncompressed 32-bit numbers. Sending 16-bit or 8-bit values instead cuts network time 2–4×.

The hard part: prima.cpp deliberately processes one chunk at a time, to avoid fighting over memory and disk when a model doesn't fit in RAM. Our system has to decide **when pipelining is safe** (weights fit in memory) and fall back when it isn't.

## How prima.cpp works

The basics you need to know before touching the code:

- **Ring of devices.** Each device (a *rank*) runs some of the model's layers, then passes the intermediate results (*activations*) to the next device. Rank 0 is the *master*: it takes the prompt and produces the output.
- **Rounds.** If the model is too big, each device holds a small *window* of layers per round, and the ring makes several rounds per token.
- **Weights load from disk on demand** (`mmap`), so devices with little RAM still work. They read the next window while others compute (*prefetching*).
- **Halda** is the scheduler on rank 0. It profiles every device (CPU speed, RAM, disk speed) and solves an optimization problem to decide how many layers each device gets. It may even drop slow devices entirely.

Where things live in the code:

| What | Where |
|---|---|
| Ring send/receive, per-device decode loop | `src/llama.cpp` (`llama_decode_internal`, `llama_send_tensors`, `llama_recv_tensors`) |
| Halda scheduler | `common/common.cpp` (`assign_layers_to_device`) |
| Device profiler | `common/profiler.cpp` |
| Command-line program | `examples/main/main.cpp` (`llama-cli`) |

## Repository layout

Most of this repo is upstream prima.cpp / llama.cpp code. Our additions:

```
.devops/prima-node.Dockerfile   # the image every node runs (one image for all ranks)
infra/
  node/                         # scripts that run inside each node (start-ring, throttling, idle shutdown)
  local/ring-check.sh           # 3-node ring smoke test on your laptop
  bootstrap/  modules/  envs/   # Terraform for AWS (in progress)
  profiles/                     # cluster presets (e.g. hetero-4)
docs/infra-plan.md              # full infrastructure plan
docs/infra.md                   # infrastructure guide: setup, daily use, troubleshooting
penv                            # one command for everything (./penv help)
```

## Quick start (local, 5 minutes)

Run a 3-device ring on your laptop and chat with it. No cloud account needed.

**You need:** Docker Desktop (with at least 8 GB of memory allocated) and git. Until `infra/part4` is merged, run `git checkout infra/part4` first.

```bash
./penv local start                         # build from your code, start a 3-node ring
./penv local prompt "Why is the sky blue?"  # ask a question
./penv local chat                          # or have a conversation
./penv local stop
```

`start` downloads a small default model (Qwen2.5 0.5B, ~470 MB), splits its 24 layers 8/8/8 across three containers, and waits until it's ready:

```
starting a 3-node ring: qwen2.5-0.5b-instruct-q4_k_m.gguf, layers 8,8,8
rank 0: Using window size: 8, GPU layers: 0
rank 1: Using window size: 8, GPU layers: 0
rank 2: Using window size: 8, GPU layers: 0
ready at http://127.0.0.1:8080
```

**Other models:**

```bash
./penv local models                        # what you have + presets
./penv local models add llama3.2-3b        # or any Hugging Face .gguf link
./penv local start MODEL=llama3.2-3b NODES=4
```

Each container gets its own CPU and memory limits and simulated Wi-Fi delay, like a small home cluster. They all share your laptop's CPU, though, so treat the speeds as rough. Real measurements happen on AWS.

Before opening a PR that touches the C++ code, run `./penv local check`. It's the same pass/fail ring test CI runs.

> Models go in `download/`, which git ignores. Never commit `.gguf` files.

## Our environments: dev and prod

Everything runs on **AWS**, created by Terraform. There are two kinds of environment:

| | **prod** | **dev-\<your-name\>** |
|---|---|---|
| What it's for | Official benchmark results for our report | Testing your own changes |
| How many | One, shared by the team | One per teammate, so nobody conflicts |
| Cluster | `hetero-4` profile | **Same** `hetero-4` profile |
| Machines | Regular EC2 (stable timings) | Spot EC2 (same machines, ~70% cheaper; AWS can reclaim them) |
| When idle | Keeps running | Deleted after 60 min (no disk left to pay for; `./penv up` recreates it) |
| Database | Managed Postgres (RDS) | Postgres container |
| Backups | Nightly | None |
| Who changes it | Only via merged PRs + approval | You, anytime |

**Rule of thumb:** dev and prod run *the same cluster*, the same image and the same scripts. They differ only in things that affect cost, not behaviour. If it works in your dev env, it should work in prod.

**Simulating home devices.** AWS machines are all similar, so we make them behave like a home cluster. Each node gets its own CPU, memory, disk-speed and network limits (e.g. a "phone" node with 3 GB RAM, a slow disk and the worst Wi-Fi link). These settings live in `infra/profiles/*.tfvars`, so changing the simulated cluster means editing a file, not code.

## Development workflow

```
branch ─► local check ─► your dev env ─► PR + CI ─► merge ─► approve ─► prod ─► benchmarks
```

1. **Create a branch:** `git checkout -b feat/my-change`
2. **Check locally (free):** `./penv local start` and `./penv local prompt "..."` to try your change, or `./penv local check` for the pass/fail CI test. Local timings mean little.
3. **Test on real machines:** push your branch. CI builds an image tagged with your commit. Then:
   ```bash
   ./penv up              # create/update dev-<you> with your commit's image
   ./penv run PROMPT="..."  # run a prompt across the ring; log saved to S3
   ./penv down            # destroy it when you're done
   ```
4. **Open a pull request.** CI builds the code, runs the 3-node ring check, and (for `infra/` changes) shows exactly what would change in prod.
5. **Merge**, after a teammate reviews.
6. **Deploy to prod:** a teammate clicks **Approve** on the deploy in GitHub Actions. Prod then updates to the new code.

## How prod works

- **Deploys need one approval.** Prod is where our official experiments run, so nothing changes it mid-benchmark. Every deploy waits for a teammate to approve it.
- **Every result records the code version.** Each benchmark row stores the git commit of the image that produced it, so we can always say which code made which numbers.
- **Results flow into our data pipeline.** Raw logs go to an S3 bucket, and cleaned results go to Postgres, where the analysis reads them.
- **Backups live outside prod.** Nightly database dumps and result copies go to a separate backup bucket that isn't part of prod's Terraform. If prod is deleted, the data survives.
- **Prod can be rebuilt from scratch.** `./penv prod-destroy` followed by `./penv prod-apply` recreates the network, machines, permissions and database, and restores the data from the latest backup.
- **No open SSH ports.** You reach machines with `./penv ssh <n>`, which goes through AWS Systems Manager. Nodes only accept ring traffic from each other.

## Team rules

1. **Destroy your dev env when you're done** (`./penv down`). Idle dev nodes delete themselves after an hour, but don't rely on it.
2. **Never run benchmarks you'll report on in dev.** Official numbers come from prod.
3. **Don't change prod by hand** in the AWS console. Change the Terraform and open a PR.
4. **Don't commit models, credentials or `.tfstate` files.**
5. **Run the ring check before opening a PR** that touches `src/`, `common/` or `ggml/`.

## Project status

| Piece | Status |
|---|---|
| Node image, local sandbox (`./penv local`) and ring check | ✅ Done |
| Node scripts: CPU/memory/disk/network limits, idle shutdown, backups | ✅ Done |
| CI: image build + ring check, script and Terraform tests, prod deploy | ✅ Done (deploy waits for AWS) |
| Terraform: bootstrap, network, nodes, data store, dev/prod | ✅ Written and tested offline; ⏳ not yet applied (AWS credits being set up) |
| `./penv` command | ✅ Done (AWS commands untested until credits work) |
| Benchmark suites | ⏳ Planned |
| Pipelined prompt processing | ⏳ Not started |
| Compressed activations | ⏳ Not started |

Infrastructure work is on the `infra/part4` branch until merged. See [`docs/infra.md`](docs/infra.md) for how to use it and [`docs/infra-plan.md`](docs/infra-plan.md) for the plan and costs.

## Running prima.cpp by hand

Useful for debugging. Build with `make USE_HIGHS=1 -j` (rank 0 needs HiGHS), then run one process per device:

```bash
# on each device, with its own rank and the next device's IP
./llama-cli -m model.gguf --world 3 --rank 0 --master <rank0-ip> --next <rank1-ip> --prefetch -p "Hello"
./llama-cli -m model.gguf --world 3 --rank 1 --master <rank0-ip> --next <rank2-ip> --prefetch
./llama-cli -m model.gguf --world 3 --rank 2 --master <rank0-ip> --next <rank0-ip> --prefetch
```

- Add `--layer-window 8,8,8` on rank 0 to fix the layer split instead of letting Halda decide.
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
