# prima-batched

[![Data pipeline test coverage](https://github.com/UofT-CSC490-F2026/prima-batched/raw/python-coverage-comment-action-data/badge.svg)](https://github.com/UofT-CSC490-F2026/prima-batched/tree/python-coverage-comment-action-data)

**Faster first responses for LLMs running on a cluster of everyday devices.**

This is our CSC490 (Fall 2026) project. We build on [prima.cpp](https://github.com/Lizonghang/prima.cpp), which runs 30–70B language models across a home cluster of laptops, desktops and phones over Wi-Fi. prima.cpp is fast at generating each token once it gets going. But the wait before the **first** token (time-to-first-token, or TTFT) can be long, and it grows with prompt length. Our goal is to cut that wait.

> **Status:** early development. Infrastructure is being built on the `infra/part4` branch. The research changes haven't started yet. See [Project status](#project-status).

---

## Contents

1. [The idea in one minute](#the-idea-in-one-minute)
2. [How prima.cpp works](#how-primacpp-works)
3. [Repository layout](#repository-layout)
4. [Architecture](#architecture)
5. [Team member setup](#team-member-setup)
6. [Quick start (local, 5 minutes)](#quick-start-local-5-minutes)
7. [Our environments: dev and prod](#our-environments-dev-and-prod)
8. [Development workflow](#development-workflow)
9. [How prod works](#how-prod-works)
10. [Team rules](#team-rules)
11. [Project status](#project-status)
12. [Work plan: who does what](#work-plan-who-does-what)
13. [Credits and license](#credits-and-license)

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
  local/                        # ./penv local: the ring on your laptop, and the CI ring check
  bootstrap/  modules/  envs/   # Terraform for AWS
  profiles/                     # cluster presets (e.g. hetero-4), each with a boot model
  models.sh                     # model presets used by ./penv local models and ./penv models
pipeline/                       # data pipeline: run logs in S3 -> Postgres tables (see pipeline/README.md)
docs/infra-plan.md              # full infrastructure plan
docs/infra.md                   # infrastructure guide: setup, daily use, troubleshooting
penv                            # one command for everything (./penv help)
```

## Architecture

Three pictures: where everything lives, what's inside one environment, and what happens when you run a prompt.

### The big picture

```mermaid
flowchart TB
    subgraph laptop["Your laptop"]
        penv["./penv"] --> sandbox["Local sandbox<br/>2–4 Docker containers, free"]
    end

    subgraph github["GitHub: UofT-CSC490-F2026/prima-batched"]
        repo["Repo and PRs"] --> actions["GitHub Actions<br/>build and test every push"]
        actions --> ghcr[("GHCR<br/>prima-node image")]
    end

    subgraph aws["AWS"]
        subgraph prodacct["Prod owner's account (000000000000)"]
            prod["prod<br/>4 nodes, on-demand, RDS"]
            pdev["dev-prithviseran<br/>4 nodes, spot"]
        end
        subgraph teamacct["Each teammate's own account"]
            tdev["dev-NAME<br/>4 nodes, spot"]
        end
    end

    laptop -- "git push" --> github
    laptop -- "./penv up · run · models · prod-*" --> aws
    actions -- "deploy-prod (manual)" --> prod
    ghcr -. "nodes pull the image at boot" .-> aws
```

- **Code goes to GitHub, machines run on AWS.** CI builds one Docker image (`prima-node`) per code version, and every node of every env runs it.
- **Each teammate has their own AWS account** with its own $100 of credits, and runs their dev env there.
- **Every account has the same one-time setup** (`./penv bootstrap`): a bucket for Terraform state, a model library, a budget alert and the GHCR pull token. The prod account also has the backups bucket and the roles CI uses.
- **Prod lives in one account.** Teammates reach it by assuming the `prima-team` role from their own account (`./penv prod-access`), so nobody shares AWS keys.
- **CI never deploys by itself.** On a PR, it shows what would change in prod. Prod changes only when someone runs `deploy-prod` or `./penv prod-apply`.

### Inside one environment

Dev and prod are built from the same Terraform module and profile, so this picture is the same for both. Where they differ, the box says so (dev: / prod:).

```mermaid
flowchart TB
    subgraph vpc["VPC 10.42.0.0/16, one per environment (no inbound internet access)"]
        subgraph ring["Ring: each rank sends activations to the next"]
            n0["rank 0 · desktop<br/>10.42.1.10 · m7i-flex.large<br/>master: takes the prompt"]
            n1["rank 1 · laptop1<br/>10.42.1.11 · m7i-flex.large"]
            n2["rank 2 · laptop2<br/>10.42.1.12 · c7i-flex.large"]
            n3["rank 3 · phone<br/>10.42.1.13 · t3.small"]
            n0 --> n1 --> n2 --> n3 --> n0
        end
        db[("Postgres<br/>dev: container on rank 0<br/>prod: RDS")]
    end

    ssm["AWS Systems Manager<br/>./penv ssh · run · models"]
    models[("Model library<br/>s3://prima-models-ACCOUNT")]
    results[("Results bucket<br/>run logs")]
    backups[("Backups bucket<br/>outside the env")]

    ssm -.-> ring
    models -. "boot model + ./penv models load" .-> ring
    n0 -- "each run's log" --> results
    db -. "prod only: nightly pg_dump, restore on rebuild" .-> backups
```

**One node, up close.** Each box in the ring is an EC2 instance running one Docker container from the `prima-node` image:

```mermaid
flowchart LR
    subgraph ec2["EC2 instance (one ring node)"]
        disk[("/var/lib/prima/models<br/>40 GB disk, several models")]
        env["/etc/prima/node.env<br/>rank, neighbours, limits"]
        subgraph container["prima-node container"]
            prima["llama-cli / llama-server<br/>prima.cpp, built with HiGHS"]
        end
        idle["idle-shutdown timer (dev)"]
    end
    disk -- "mounted read-only as /models, mmap'd" --> prima
    env --> container
    limits["Limits that make it act like a home device:<br/>memory · CPU · disk read speed · Wi-Fi delay and bandwidth"] -.-> container
```

- **Simulated home devices.** AWS machines are all fast and alike, so each container gets limits from the profile (`infra/profiles/hetero-4.tfvars`): the "phone" has 1 GB of RAM, 1 CPU, a slow disk and the worst link. The network limits apply only to ring traffic, so downloads stay fast.
- **Models live on each node's disk.** Every node keeps its own copy, and prima.cpp memory-maps it, reading only its share of the layers. The profile's model is loaded at boot, and `./penv models load` adds others.
- **No SSH keys or open ports.** `./penv` reaches nodes through AWS Systems Manager, and nodes accept ring traffic only from nodes in the same env.

### What happens when you run a prompt

```mermaid
sequenceDiagram
    actor you as You
    participant penv as ./penv
    participant ssm as AWS Systems Manager
    participant w as Ranks 1–3
    participant r0 as Rank 0
    participant s3 as Results bucket

    you->>penv: ./penv run MODEL=qwen2.5-3b PROMPT="..."
    penv->>ssm: check every node has the model
    penv->>ssm: start the workers
    ssm->>w: launch.sh: start container, wait for rank 0
    penv->>ssm: start rank 0 with the prompt
    ssm->>r0: launch.sh: start container
    r0->>w: Halda: profile every device, assign layers
    loop each token
        r0->>w: activations around the ring
        w->>r0: back to rank 0
    end
    r0->>s3: save the full log
    r0-->>penv: output (through Systems Manager)
    penv-->>you: output, tokens/s, log location
```

`./penv up` does the setup part: Terraform creates the network, permissions and machines. Each node then installs Docker, pulls the image, writes `node.env` and fetches the profile's model (about 5 minutes). Details are in [docs/infra.md](docs/infra.md#how-it-works).

## Team member setup

Do this once, in order. Each step builds on the one before, and you can stop after any step. Only step 1 is needed to work on the code.

| Step | What you get | Time | Cost |
|---|---|---|---|
| 1. Local tools | Code, the local sandbox, PRs | 15 min | free |
| 2. Your own AWS account | Your personal dev cluster on AWS | 20 min | uses **your** $100 credits |
| 3. Prod access | Run benchmarks on, and manage, the team's prod | 5 min | uses the prod owner's credits |

### 1. Local tools (everyone)

```bash
git clone https://github.com/UofT-CSC490-F2026/prima-batched.git
cd prima-batched
```

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and give it at least 8 GB of memory (Settings → Resources). Then:

```bash
./penv local start                    # builds the image and starts a 3-node ring (~5 min the first time)
./penv local prompt "Hello!"          # if this answers, you're set up
./penv local stop
```

### 2. Your own AWS account (to run on real machines)

1. **Create a new AWS account** at [aws.amazon.com](https://aws.amazon.com) with the Free Plan. New accounts come with $100 in credits. Use your own; credits can't be shared between accounts.
2. **Create a sign-in for the command line.** In the AWS console, go to IAM → Users → Create user (e.g. `administrator`). Attach the `AdministratorAccess` policy, then open the user → Security credentials → Create access key → "Command Line Interface (CLI)".
3. **Install the tools.** These commands are for macOS; on Linux or Windows (WSL), install Terraform 1.10+, AWS CLI v2, jq and the Session Manager plugin with your package manager:
   ```bash
   brew install hashicorp/tap/terraform awscli jq
   brew install --cask session-manager-plugin
   ```
4. **Sign in.** Paste the access key, and use the region **`us-east-1`** (not "Global"):
   ```bash
   aws configure
   ```
5. **Set up your account** (creates your Terraform state bucket and a $100 budget alert to your git e-mail; costs nothing):
   ```bash
   ./penv bootstrap
   ```
6. **Let your machines download our image.** On GitHub: Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate. Tick **only `read:packages`**. Store the token in AWS without it appearing on screen or in your shell history. The first command waits for you to paste the token and press Enter:
   ```bash
   read -rs GHCR_TOKEN
   aws ssm put-parameter --name /prima/ghcr-pull-token --type SecureString --overwrite --value "$GHCR_TOKEN" && unset GHCR_TOKEN
   echo 'PRIMA_GHCR_USER=<your-github-username>' >> infra/penv.local.conf
   ```
   Never paste the token into chat, a file in the repo, or an issue.
7. **Check everything.** Fix anything marked ✗ until it says "all good":
   ```bash
   ./penv doctor
   ```
8. **Try it** with the cheapest cluster (~$0.11/hour), then delete it:
   ```bash
   ./penv up PROFILE=small-2
   ./penv run PROMPT="Hello from AWS"
   ./penv down
   ```
   If `up` fails because spot instances aren't allowed on your account, add `SPOT=0` (on-demand, slightly more expensive).

### 3. Prod access (to run benchmarks on the team's prod)

Prod runs in the prod owner's AWS account (`000000000000`). You don't get a password or key for it. Instead, your own account is allowed to use a role called `prima-team` in that account.

1. **Send your 12-digit AWS account ID to the prod owner.** It isn't secret. Find it with:
   ```bash
   aws sts get-caller-identity --query Account --output text
   ```
2. **The prod owner** adds it to `PRIMA_TEAM_ACCOUNTS` in `infra/penv.conf` (space-separated), commits it, and runs `./penv bootstrap`.
3. **You** pull the change and run:
   ```bash
   ./penv prod-access
   ```

From then on, prod commands (`./penv status ENV=prod`, `./penv run ENV=prod`, `./penv prod-stop`, ...) switch to the `prima-team` role automatically. Everything else keeps using your own account.

To remove someone's access, delete their ID from `PRIMA_TEAM_ACCOUNTS` and re-run `./penv bootstrap`.

**Deploying to prod doesn't need any of this.** Anyone with write access to the repo can run **Actions → deploy-prod → Run workflow** on `main`.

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

Everything runs on **AWS**, created by Terraform. **Each teammate uses their own AWS account** (each new account comes with $100 of credits). Prod lives in one agreed account. Setup steps are in [Team member setup](#team-member-setup), and `./penv doctor` checks yours. There are two kinds of environment:

| | **prod** | **dev-\<your-name\>** |
|---|---|---|
| What it's for | Official benchmark results for our report | Testing your own changes |
| How many | One, shared by the team (in the prod account) | One per teammate, in their own AWS account |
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
3. **Test on real machines:** push your branch. If you changed node code (C++, Dockerfile, `infra/node/`), CI builds a new image (~7 min). `./penv up` picks the image that matches your code automatically. Then:
   ```bash
   ./penv up              # create/update dev-<you> with your commit's image
   ./penv run PROMPT="..."  # run a prompt across the ring; log saved to S3
   ./penv down            # destroy it when you're done
   ```
   **Other models:** each env can hold several models and switch between them without a rebuild:
   ```bash
   ./penv models load llama3.1-8b             # onto every node (presets, or any Hugging Face .gguf)
   ./penv run MODEL=llama3.1-8b PROMPT="..."
   ./penv models                              # what's in your library and on the nodes
   ```
   Add `ENV=prod` for prod. Details: [docs/infra.md#choosing-models](docs/infra.md#choosing-models).
4. **Open a pull request.** CI builds the code, runs the 3-node ring check, and (for `infra/` changes) shows exactly what would change in prod.
5. **Merge**, after a teammate reviews.
6. **Deploy to prod:** when the team is ready, a teammate runs **Actions → deploy-prod → Run workflow**. Merging alone never changes prod.

## How prod works

- **Deploys are manual.** Prod is where our official experiments run, so nothing changes it mid-benchmark. Merging builds the new image, but prod only updates when a teammate runs the `deploy-prod` workflow (or `./penv prod-apply`).
- **Every result records the code version.** Each benchmark row stores the git commit of the image that produced it, so we can always say which code made which numbers.
- **Results flow into our data pipeline.** Raw logs go to an S3 bucket, and cleaned results go to Postgres, where the analysis reads them. The pipeline runs on node 0 after every `./penv run` / `./penv bench` and nightly; `./penv db` queries the result. Details: [pipeline/README.md](pipeline/README.md).
- **Backups live outside prod.** Nightly database dumps and result copies go to a separate backup bucket that isn't part of prod's Terraform. If prod is deleted, the data survives.
- **Prod can be rebuilt from scratch.** `./penv prod-destroy` followed by `./penv prod-apply` recreates the network, machines, permissions and database, and restores the data from the latest backup.
- **No open SSH ports.** You reach machines with `./penv ssh <n>`, which goes through AWS Systems Manager. Nodes only accept ring traffic from each other.

## Team rules

1. **Run `./penv prod-stop` when you finish with prod.** Left on, prod costs ~$7.70/day and would use up the $100 in under two weeks.
2. **Destroy your dev env when you're done** (`./penv down`). Idle dev nodes delete themselves after an hour, but don't rely on it.
3. **Never run benchmarks you'll report on in dev.** Official numbers come from prod.
4. **Don't change prod by hand** in the AWS console. Change the Terraform and open a PR.
5. **Don't commit models, credentials or `.tfstate` files.**
6. **Run the ring check before opening a PR** that touches `src/`, `common/` or `ggml/`.

## Project status

| Piece | Status |
|---|---|
| Node image, local sandbox (`./penv local`) and ring check | ✅ Done |
| Node scripts: CPU/memory/disk/network limits, idle shutdown, backups | ✅ Done |
| CI: image build + ring check, script and Terraform tests, prod deploy | ✅ Done (deploy waits for AWS) |
| Terraform: bootstrap, network, nodes, data store, dev/prod | ✅ Written and tested offline; ⏳ not yet applied (AWS credits being set up) |
| `./penv` command | ✅ Done (AWS commands untested until credits work) |
| Benchmark runner (`./penv prompts`, `./penv bench`) and data pipeline (`pipeline/`, `./penv db`) | ✅ Built and tested offline; ⏳ first AWS run |
| Pipelined prompt processing | ✅ Engine built for rings with any number of rounds, off by default (`PIPELINE_PROMPT=1`); run on a dev cluster, and on prod with low memory (3.07 times faster). ⏳ Prod numbers on `hetero-4` |
| Compressed activations | ⏳ Not started |

Infrastructure work is on the `infra/part4` branch until merged. See [`docs/infra.md`](docs/infra.md) for how to use it and [`docs/infra-plan.md`](docs/infra-plan.md) for the plan and costs.

## Work plan: who does what

Two people work on the research changes, on two tracks that touch different files. One builds the pipelining. The other builds what we need to measure it and to show the output is still correct.

| Track | Owner | Main files |
|---|---|---|
| **A. Pipelining engine** | _name to fill in_ | `src/llama.cpp` |
| **B. Measurement, testing and cluster** | _name to fill in_ | `penv`, `infra/`, `pipeline/`, later `common/common.cpp` |

The design, the cost model and the checks behind this plan are in `docs/pipelining-design.md` (added in [PR #20](https://github.com/UofT-CSC490-F2026/prima-batched/pull/20), together with the per-stage timing that Track B uses). The step-by-step plan for Track A, with the test results of each step, is in `docs/pipelining-implementation-plan.md`.

### Track A: pipelining engine

Tasks are in order. Each one builds on the one before. All five are done and in `main`.

1. ✅ **Rank 0 prototype** ([#22](https://github.com/UofT-CSC490-F2026/prima-batched/pull/22)). Rank 0 sends every chunk into the ring without waiting for the previous one to come back. It only covered rings where each device runs its layers once, and has since been replaced by task 4.
2. ✅ **Tagged messages** ([#23](https://github.com/UofT-CSC490-F2026/prima-batched/pull/23)). Each message carries a chunk number and a lap number, and every device checks them.
3. ✅ **Per-chunk state** ([#24](https://github.com/UofT-CSC490-F2026/prima-batched/pull/24) for the workers, [#26](https://github.com/UofT-CSC490-F2026/prima-batched/pull/26) for rank 0). Each device keeps a table of chunks, with each chunk's place in its KV cache, and handles every message by its tag. No device assumes an order any more.
4. ✅ **Send ahead on any ring, flow control and fallback** ([#27](https://github.com/UofT-CSC490-F2026/prima-batched/pull/27)). Rank 0 sends lap by lap, in chunk order within a lap, with at most `PRIMA_PIPELINE_DEPTH` messages (default 8) in the ring. When pipelining cannot apply it uses the normal order and logs why. If no message arrives for `PRIMA_RECV_TIMEOUT` seconds (default 1800), rank 0 stops with an error.
5. ✅ **Low-memory rings** ([#30](https://github.com/UofT-CSC490-F2026/prima-batched/pull/30), [#31](https://github.com/UofT-CSC490-F2026/prima-batched/pull/31), [#32](https://github.com/UofT-CSC490-F2026/prima-batched/pull/32)). The lap-by-lap order from task 4 already means a device needs only one slice of layers at a time, and measurement showed no engine change was needed. On prod with the `lowmem` profile (Llama-3.1-8B, four laps, a 1024-token prompt in 8 chunks), each worker read its layers once per prompt (about 1 GB) instead of 5 to 8 times, and prompt time fell from 400 s to 130 s (3.07 times), with the same output. The planned changes to prefetch and release had nothing left to save, so they were not built. What was added: per-device disk reads in the stage timing and the database, `COLD=1` so memory limits hold from run to run, and `UBATCH=` to set the chunk size. Details are in the plan (A5).

**Results so far.** On a dev cluster of four machines (`hetero-4`, Llama-3.1-8B, an 833-token prompt in two chunks), pipelining gave the same generated text in every run and cut prompt time from about 207 s to 147 s (1.41 times) on a one-lap layer split and from about 210 s to 144 s (1.46 times) on a two-lap split. These are dev numbers from two runs per case. On prod with low memory (`lowmem`, see task 5), it cut prompt time from 400 s to 130 s (3.07 times, three runs each way), because without pipelining the devices re-read their layers from disk for every chunk. Numbers for the report on `hetero-4` still have to come from prod (Track B, tasks 3 and 4).

**Known gaps.** Only two chunks have been run on a cluster, because the chunk size cannot be set there yet (Track B, task 1). Layer splits were set by hand. Nothing has been run on a GPU. On a laptop, one pipelined run in 83 gave different text, on a ring where the unmodified system also does this now and then; see "Why the output isn't always repeatable" below.

### Track B: measurement, testing and cluster

Tasks 1 to 3 run against the unmodified system, so they can start right away.

1. **`PRIMA_UBATCH` setting and chunk-size sweep.** Every device must use the same chunk size (`-ub`) or the ring hangs. The setting exists now (`UBATCH=64` on `./penv run`, `./penv bench` and `./penv local start` sets it on every node). What is left is the sweep: run the same prompt at chunk sizes 32, 64, 128, 256 and 512 with `STAGE_TIMING=1`. The result is the fixed cost per chunk on each device and the chunk size Track A should use.
2. **Correctness test.** A script that runs a prompt several times on the old and the new build and compares the outputs. The unmodified system already gives a different output in about 3% of runs at temperature 0, so the test compares mismatch rates, not single runs.
3. **AWS cluster and baseline.** Apply the prod Terraform, then run the stage timing on the real rings. This gives the baseline numbers and the speedup limit for each ring.
4. **Benchmarks.** Store stage timings in the database and report time-to-first-token before and after, across prompt lengths and rings. The "before" half can be done early. The "after" half needs Track A's prototype.
5. **Layer split tuned for pipelining.** Today's split (`assign_layers_to_device` in `common/common.cpp`) minimises the total work across devices. Pipelining is limited by the slowest device, so a split that balances the devices should do better. This can be written at any time but only shows a gain once pipelining works.

### Where the tracks meet

| Track A needs | From Track B | When |
|---|---|---|
| The chunk size to use | Task 1, the sweep | Before the prototype's final numbers. Use 256 until then. |
| A pass/fail check on the output | Task 2, the correctness test | When the prototype first runs |
| Real before/after numbers | Tasks 3 and 4 | After the prototype works locally |

Two rules keep the tracks from colliding:

- **Only Track A edits the processing loop** (`llama_decode_internal` in `src/llama.cpp`) until the prototype is merged. It is merged now, so say so before a larger change there.
- **Agree before changing the `stage_timing:` log lines.** The line format has not changed. With pipelining, chunks overlap, and each chunk's lines are still printed together and in ring order, so Track B's summary (`python -m prima_pipeline stages`) reads a pipelined log. But the link times it reports now include the time a message waited in a busy device's queue, and its parts add up to more than the prompt time. For a pipelined log the summary now says so and leaves out the speedup ceiling, which only means something for a run without pipelining.

### Not assigned yet

- **Compressed activations.** This doesn't depend on pipelining. Whoever is free first takes it, most likely Track B after the "before" benchmarks.
- **Why the output isn't always repeatable.** Only needed if the correctness test can't tell our bugs apart from the mismatch that already exists. While building Track A it showed up four times on a laptop, always on the three-device ring with `LAYER_WINDOW=5,5,6` and always as a different but sensible sentence: twice with pipelining off (before and after the rank 0 rewrite) and twice with it on (once with the prototype, once with the final engine). It has not shown up on the cluster. Nobody has looked for the cause yet.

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
