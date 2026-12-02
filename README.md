# prima-batched

[![Data pipeline test coverage](https://github.com/UofT-CSC490-F2026/prima-batched/raw/python-coverage-comment-action-data/badge.svg)](https://github.com/UofT-CSC490-F2026/prima-batched/tree/python-coverage-comment-action-data)

**Faster first responses for large language models running on a ring of everyday devices, and a desktop app to run them.**

We build on [prima.cpp](https://github.com/Lizonghang/prima.cpp), which runs 30-70B language models across a home cluster of laptops, desktops and phones over Wi-Fi by splitting the model's layers across them. We had two goals:

1. **Cut the wait for the first token.** prima.cpp is fast at generating each token once it gets going, but the wait before the **first** token (time to first token, TTFT) can be long, and it grows with prompt length, because the prompt goes around the ring one chunk at a time while every other device waits. prima-batched lets the devices work on different chunks of the same prompt at once, with the output unchanged.
2. **Put a UI on a command-line tool.** prima.cpp only has a command line: you start it by hand on every device, each with its own rank, addresses and flags. Our desktop app, prima control, does that for you over SSH from one computer, and adds a chat window and a benchmark.

| | Without pipelining | With prima-batched | |
|---|---|---|---|
| **Model too big for memory** (prod `lowmem`, Llama-3.1-8B, 1024-token prompt) | 400 s | 130 s | **3.07× faster**, each device reads its layers from disk once instead of 5-8 times |
| **Model fits in memory** (dev `hetero-4`, Llama-3.1-8B, 833-token prompt) | 207-210 s | 144-147 s | **1.41-1.46× faster** with only two chunks |
| **Output** | | | Identical in every cluster run |

<p align="center">
  <img src="app/docs/screenshots/05-starting-dark.png" width="820" alt="prima control, the desktop app, starting a two-device ring: the ring drawn as a loop with each device's status, a checklist per device, and the live log">
  <br><em>prima control, our desktop app, starting a ring (demo mode)</em>
</p>

---

## Contents

1. [The idea in one minute](#the-idea-in-one-minute)
2. [Results](#results)
3. [Try it](#try-it)
4. [The desktop app](#the-desktop-app-prima-control)
5. [How prima.cpp works](#how-primacpp-works)
6. [Repository layout](#repository-layout)
7. [Architecture](#architecture)
8. [Run the tests](#run-the-tests)
9. [Reproduce our results](#reproduce-our-results)
10. [Team member setup](#team-member-setup)
11. [Environments, workflow and prod](#our-environments-dev-and-prod)
12. [Project status](#project-status)
13. [Documentation](#documentation)
14. [Running prima.cpp by hand](#running-primacpp-by-hand)
15. [Credits and license](#credits-and-license)

---

## The idea in one minute

prima.cpp splits a model's layers across devices arranged in a ring. A prompt travels around the ring, and each device runs its share of the layers. Today the prompt goes around **one chunk at a time**, so while one device works, every other device waits:

```
Today (one chunk at a time)           prima-batched (chunks in a pipeline)

time →  t1   t2   t3   t4   t5   t6   time →  t1   t2   t3   t4
Dev A  [c1]           [c2]            Dev A  [c1] [c2] [c3]
Dev B       [c1]           [c2]       Dev B       [c1] [c2] [c3]
Dev C            [c1]           [c2]  Dev C            [c1] [c2] [c3]
```

Each chunk still sees every chunk before it (through each device's KV cache), so the output does not change. Three things make that work:

- **Round order.** When a model is too big for memory, each device runs a small *window* of layers per pass, and the ring makes several passes. We send every chunk through pass 1 before any enters pass 2. Each device then needs one window in memory at a time, and reads each window from disk once per prompt instead of once per chunk, which is where the 3.07× comes from.
- **Per-chunk state.** Overlapping chunks naively makes llama.cpp's KV cache silently produce garbage, with no error. Every device keeps a table of chunks and restores each chunk's place in the cache before working on it.
- **Tagged messages.** Every message between devices says which chunk and pass it is. Workers just follow the tags; only rank 0 decides what to send next.

The full design is in [docs/pipelining-design.md](docs/pipelining-design.md), and the report in [docs/report](docs/report/).

## Results

- **Low memory (production, `lowmem` profile).** Four devices with 0.75-1.5 GB each run Llama-3.1-8B (4.9 GB), so they must stream weights from disk. Without pipelining every worker re-read its layers for each of the 8 chunks (5-8 GB per device); with round order each read them once (about 1 GB), and prompt time fell from 400 s to 130 s, three runs each way. The slowest device was busy 121 of the 130 s, so the ring ran at its bottleneck.
- **Fits in memory (development, `hetero-4` profile, the same profile as production).** 1.41× on a one-pass split and 1.46× on a two-pass split, two runs each. Each device's compute time did not change; the gain is entirely less waiting.
- **Correctness.** On five laptop rings covering the protocol's edge cases, pipelined output matched the original in 82 of 83 runs. The unmodified system itself differs in about 2 of 60 runs at temperature 0, so the two rates are statistically indistinguishable.

Production benchmarks on `hetero-4` (prompt lengths, chunk-size sweep) are in progress. Everything is written up in the **[final report (PDF)](docs/report/final_report.pdf)**; the LaTeX source is in [docs/report](docs/report/).

## Try it

There are three ways to try it, from quickest to closest to real use, and none needs AWS.

### 1. The desktop app, simulated devices (2 minutes)

```bash
app/run.sh --demo          # macOS or Linux
app\run.bat --demo         # Windows
```

The first run sets up Python (3.12 or newer) and the app's packages. Every screen works against a simulated cluster, with no devices or prima.cpp needed. See [the desktop app](#the-desktop-app-prima-control).

### 2. A real ring on your laptop (Docker, 5 minutes)

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) with at least 8 GB of memory allocated.

```bash
./penv local start                          # build from your code, start a 3-node ring
./penv local prompt "Why is the sky blue?"  # ask a question
./penv local chat                           # or have a conversation
./penv local stop
```

`start` downloads a small model (Qwen2.5 0.5B, ~470 MB), splits its 24 layers 8/8/8 across three containers, and waits until it's ready:

```
starting a 3-node ring: qwen2.5-0.5b-instruct-q4_k_m.gguf, layers 8,8,8
rank 0: Using window size: 8, GPU layers: 0
rank 1: Using window size: 8, GPU layers: 0
rank 2: Using window size: 8, GPU layers: 0
ready at http://127.0.0.1:8080
```

Turn on pipelining with `./penv local start PIPELINE_PROMPT=1`. Other models: `./penv local models` lists them, and `./penv local start MODEL=llama3.2-3b NODES=4` uses one. All containers share your laptop's CPU, so treat speeds as rough; real measurements happen on AWS.

> Models go in `download/`, which git ignores. Never commit `.gguf` files.

### 3. Real laptops

Run the desktop app without `--demo` and add each laptop by IP address. Each laptop needs macOS or Linux, prima.cpp built, and SSH turned on with your key; the app's [README](app/README.md) has the steps.

## The desktop app (prima control)

prima control is a desktop app for macOS, Windows and Linux that runs prima.cpp across your own laptops, so you don't type the ring commands on each one. You run it on **one** computer; the other laptops just need SSH and prima.cpp.

```mermaid
flowchart LR
    app["Your computer<br/>prima control (the only UI)"]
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

It has light and dark modes (System follows your computer), and runs the same commands as our node scripts, which "Show commands" displays. Screenshots are from demo mode. Details: [app/README.md](app/README.md).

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
penv                            # one command for everything: ./penv help
.devops/prima-node.Dockerfile   # the image every node runs (one image for all ranks)
infra/
  node/                         # scripts inside each node: start the ring, limits, backups, idle shutdown
  local/                        # ./penv local: rings on your laptop, the CI ring check, the low-memory test
  bootstrap/  modules/  envs/   # Terraform for AWS (one module, dev and prod environments)
  profiles/                     # simulated clusters: hetero-4, lowmem, small-2
  tests/                        # tests for ./penv
pipeline/                       # data pipeline: run logs in S3 -> Postgres tables and views
  profiling/                    # cProfile of the pipeline, before and after
app/                            # prima control, the desktop app
.github/workflows/              # CI: image + ring check, infra tests, pipeline tests + coverage, app tests + lint, prod deploy
docs/
  pipelining-design.md          # design, cost model and checks for the engine
  pipelining-implementation-plan.md   # every engine step with its tests and results
  infra.md  infra-plan.md       # infrastructure guide, and the plan and costs
  work-plan.md                  # how the work was split into two tracks
  report/                       # the final report (LaTeX)
a2/ a3/ a4/ a5/                 # course assignment submissions
```

## Architecture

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

- **Code goes to GitHub, machines run on AWS.** CI builds one Docker image (`prima-node`) per code version, and every node of every environment runs it.
- **Each teammate has their own AWS account** with its own $100 of credits, and runs their dev environment there.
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
- **No SSH keys or open ports.** `./penv` reaches nodes through AWS Systems Manager, and nodes accept ring traffic only from nodes in the same environment.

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

## Run the tests

Every suite runs without AWS.

| What | Command | In CI |
|---|---|---|
| **Data pipeline** (100% line and branch coverage) | `cd pipeline && python3 -m unittest discover -s tests`<br/>with coverage: `pip install -r requirements-dev.txt && python3 -m pytest --cov` | ✅ `pipeline.yml`, with the coverage badge and a comment on each PR |
| **Engine ring check** (3-node ring in Docker) | `./penv local check` | ✅ `image.yml`, on every image build |
| **Engine correctness** (same text with pipelining off and on, on 5 ring shapes, with the scramble hook) | `infra/local/correctness-test.sh` (about 3 minutes; needs `./penv local models add llama3.2-1b`) | Run by hand: too slow for every push |
| **Infrastructure** (`./penv`, node scripts, Terraform with mocked AWS) | `infra/tests/test-penv.sh`<br/>`infra/node/tests/test-idle-shutdown.sh`<br/>`infra/node/tests/test-restore.sh`<br/>`terraform -chdir=infra/modules/environment test` (after `init -backend=false`) | ✅ `infra.yml` |
| **Desktop app** (49 tests, against a simulated cluster) | `python3 -m pip install paramiko httpx`, then<br/>`cd app && python3 -m unittest discover -s tests` | ✅ `app.yml` |
| **Lint** (real errors in our Python: undefined names, unused imports) | `pip install ruff && ruff check --isolated --select F,E9 app pipeline` | ✅ `app.yml` |

Before opening a PR that touches the C++ code, run `./penv local check`. More detail: [pipeline/README.md](pipeline/README.md#tests-and-coverage) and [docs/infra.md](docs/infra.md#testing-the-infrastructure-code).

## Reproduce our results

Each run stores its log in the environment's results bucket and its numbers in Postgres, tagged with the image that produced it; `./penv db` queries them.

| Result | How |
|---|---|
| **3.07× on low memory** (prod, `lowmem`) | Bring prod up with `PROFILE=lowmem`, load `llama3.1-8b`, then run the same prompt off and on:<br/>`./penv bench ENV=prod PROMPT_SET=synthetic/v1 LENGTHS=1024 REPEAT=1 N_PREDICT=8 LAYER_WINDOW=2,2,2,2 UBATCH=128 COLD=1 STAGE_TIMING=1 PIPELINE_PROMPT=0` (then `PIPELINE_PROMPT=1`) |
| **1.41-1.46× in memory** (`hetero-4`) | Llama-3.1-8B with `LAYER_WINDOW=12,12,6,2` (one pass) or `6,6,3,1` (two passes), `PIPELINE_PROMPT=0` then `1`, on `./penv run` or `./penv bench`. The original runs used an 833-token prompt in two chunks of up to 512 |
| **Same output, off vs. on** (laptop; the report's correctness runs) | `infra/local/correctness-test.sh`: the five test rings, pipelining off then on, greedy with a fixed seed and the scramble hook on every rank; prints each pair's output fingerprint. `RUNS=3` repeats each pair, `UBATCH=256` and `DEPTH=1` vary chunk size and depth. Settings are at the top of the script |
| **Disk reads vs. memory** (laptop) | `PIPE=0 RAM=280m infra/local/lowmem-test.sh`, then `PIPE=1`; vary `RAM=` (220m-1g). Settings are at the top of the script |
| **Per-device timing** for any run | add `STAGE_TIMING=1`, then `cd pipeline && python3 -m prima_pipeline stages <rank0.log>` (see [pipeline/README.md](pipeline/README.md)) |
| **Pipeline profiling** | `cd pipeline && python3 profiling/profile_pipeline.py --label after` (see [pipeline/profiling/README.md](pipeline/profiling/README.md)) |

Every step of the engine, with its exact settings and results, is in [docs/pipelining-implementation-plan.md](docs/pipelining-implementation-plan.md).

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

## Our environments: dev and prod

Everything runs on AWS, created by Terraform. Each teammate uses their own AWS account (each new account comes with $100 of credits). Prod lives in one agreed account. Setup steps are in [Team member setup](#team-member-setup), and `./penv doctor` checks yours.

| | **prod** | **dev-\<your-name\>** |
|---|---|---|
| What it's for | Official benchmark results for our report | Testing your own changes |
| How many | One, shared by the team (in the prod account) | One per teammate, in their own AWS account |
| Cluster | `hetero-4` profile (or `lowmem` for low-memory runs) | **Same** profiles |
| Machines | Regular EC2 (stable timings) | Spot EC2 (same machines, ~70% cheaper; AWS can reclaim them) |
| When idle | Keeps running | Deleted after 60 min (no disk left to pay for; `./penv up` recreates it) |
| Database | Managed Postgres (RDS) | Postgres container |
| Backups | Nightly | None |
| Who changes it | Only via merged PRs + approval | You, anytime |

**Rule of thumb:** dev and prod run *the same cluster*, the same image and the same scripts. They differ only in things that affect cost, not behaviour. If it works in your dev environment, it should work in prod.

**Simulating home devices.** AWS machines are all similar, so we make them behave like a home cluster. Each node gets its own CPU, memory, disk-speed and network limits. These settings live in `infra/profiles/*.tfvars`, so changing the simulated cluster means editing a file, not code.

### Development workflow

```
branch ─► local check ─► your dev env ─► PR + CI ─► merge ─► approve ─► prod ─► benchmarks
```

1. **Create a branch:** `git checkout -b feat/my-change`
2. **Check locally (free):** `./penv local start` and `./penv local prompt "..."` to try your change, or `./penv local check` for the pass/fail CI test. Local timings mean little.
3. **Test on real machines:** push your branch. If you changed node code (C++, Dockerfile, `infra/node/`), CI builds a new image (~7 min). `./penv up` picks the image that matches your code automatically. Then:
   ```bash
   ./penv up                 # create/update dev-<you> with your commit's image
   ./penv run PROMPT="..."   # run a prompt across the ring; log saved to S3
   ./penv down               # destroy it when you're done
   ```
   **Other models:** each environment can hold several models and switch between them without a rebuild:
   ```bash
   ./penv models load llama3.1-8b             # onto every node (presets, or any Hugging Face .gguf)
   ./penv run MODEL=llama3.1-8b PROMPT="..."
   ./penv models                              # what's in your library and on the nodes
   ```
   Add `ENV=prod` for prod. Details: [docs/infra.md#choosing-models](docs/infra.md#choosing-models).
4. **Open a pull request.** CI builds the code, runs the 3-node ring check, and (for `infra/` changes) shows exactly what would change in prod.
5. **Merge**, after a teammate reviews.
6. **Deploy to prod:** when the team is ready, a teammate runs **Actions → deploy-prod → Run workflow**. Merging alone never changes prod.

### How prod works

- **Deploys are manual.** Prod is where our official experiments run, so nothing changes it mid-benchmark. Merging builds the new image, but prod only updates when a teammate runs the `deploy-prod` workflow (or `./penv prod-apply`).
- **Every result records the code version.** Each benchmark row stores the git commit of the image that produced it, so we can always say which code made which numbers.
- **Results flow into our data pipeline.** Raw logs go to an S3 bucket, and cleaned results go to Postgres, where the analysis reads them. The pipeline runs on node 0 after every `./penv run` / `./penv bench` and nightly; `./penv db` queries the result. Details: [pipeline/README.md](pipeline/README.md).
- **Backups live outside prod.** Nightly database dumps and result copies go to a separate backup bucket that isn't part of prod's Terraform. If prod is deleted, the data survives.
- **Prod can be rebuilt from scratch.** `./penv prod-destroy` followed by `./penv prod-apply` recreates the network, machines, permissions and database, and restores the data from the latest backup.
- **No open SSH ports.** You reach machines with `./penv ssh <n>`, which goes through AWS Systems Manager. Nodes only accept ring traffic from each other.

### Team rules

1. **Run `./penv prod-stop` when you finish with prod.** Left on, prod costs ~$7.70/day and would use up the $100 in under two weeks.
2. **Destroy your dev environment when you're done** (`./penv down`). Idle dev nodes delete themselves after an hour, but don't rely on it.
3. **Official numbers come from prod.** Runs on dev are for testing; if a dev number is ever reported (as the in-memory `hetero-4` results are, for now), it is labelled as dev.
4. **Don't change prod by hand** in the AWS console. Change the Terraform and open a PR.
5. **Don't commit models, credentials or `.tfstate` files.**
6. **Run the ring check before opening a PR** that touches `src/`, `common/` or `ggml/`.

## Project status

| Piece | Status |
|---|---|
| Pipelining engine: round order, per-chunk state, tagged messages, any number of rounds | ✅ Merged; off by default, on with `PIPELINE_PROMPT=1` |
| Low-memory rings | ✅ Measured on prod: 3.07× faster, each device reads its layers once |
| Rings that fit in memory | ✅ 1.41-1.46× on dev. ⏳ Prod benchmarks on `hetero-4` (prompt lengths, chunk-size sweep) in progress |
| Infrastructure: node image, Terraform dev and prod, `./penv`, backups and restore | ✅ Built, applied and in use |
| CI: image + ring check, infra tests, pipeline tests + coverage, app tests + lint, manual prod deploy | ✅ |
| Data pipeline and results database | ✅ 100% test coverage |
| Desktop app (prima control) | ✅ Built, tested against a simulated cluster, and run on two Macs (1.74× on an 833-token prompt); fixes from that run in #47 |
| Final report | ✅ [docs/report/final_report.pdf](docs/report/final_report.pdf) |
| Compressed activations | Not started; future work |

## Documentation

| Document | What's in it |
|---|---|
| [docs/pipelining-design.md](docs/pipelining-design.md) | The engine's design, the cost model, and the checks behind it |
| [docs/pipelining-implementation-plan.md](docs/pipelining-implementation-plan.md) | Each engine step with its tests, settings and results |
| [docs/infra.md](docs/infra.md) | Infrastructure guide: setup, daily use, disaster recovery, troubleshooting |
| [docs/infra-plan.md](docs/infra-plan.md) | The infrastructure plan and costs |
| [pipeline/README.md](pipeline/README.md) | The data pipeline: what it ingests, cleaning rules, tables and views, tests |
| [app/README.md](app/README.md) | The desktop app: setup on each system, what each laptop needs |
| [docs/work-plan.md](docs/work-plan.md) | How the work was split into the engine and measurement tracks |
| [docs/report/final_report.pdf](docs/report/final_report.pdf) | **The final report** (LaTeX source in [docs/report/](docs/report/)) |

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
