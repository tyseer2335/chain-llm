# Infrastructure guide

How to run prima.cpp on AWS. You only need `./penv`; this page explains what it does.

- [Prerequisites](#prerequisites)
- [Local sandbox (no AWS)](#local-sandbox-no-aws)
- [Everyday use](#everyday-use)
- [First-time setup (once per AWS account)](#first-time-setup-once-per-aws-account)
- [How it works](#how-it-works)
- [Disaster recovery (Part 5)](#disaster-recovery-part-5)
- [Testing the infrastructure code](#testing-the-infrastructure-code)
- [Troubleshooting](#troubleshooting)

## Prerequisites

| Tool | Why | Install (macOS) |
|---|---|---|
| Docker Desktop | local ring check | docker.com |
| Terraform ≥ 1.10 | creates the environments | `brew install hashicorp/tap/terraform` |
| AWS CLI v2 | talks to AWS | `brew install awscli` |
| Session Manager plugin | `./penv ssh` | `brew install --cask session-manager-plugin` |
| jq, git | used by `./penv` | `brew install jq` |

Sign in to AWS once with `aws configure` (or `aws configure sso`), then check with
`aws sts get-caller-identity`.

## Local sandbox (no AWS)

A prima ring of 2–4 Docker containers on your laptop, built from your working copy (including uncommitted changes). Rank 0 runs an OpenAI-style chat server, so the model loads once and you can send as many prompts as you like.

```bash
./penv local start                    # build the image and start a 3-node ring (Qwen2.5 0.5B)
./penv local prompt "Why is the sky blue?"
./penv local chat                     # remembers the conversation; /reset, /exit
./penv local status                   # model, layers per node, CPU/memory per node
./penv local stop
```

**Models.** Models are stored in `download/` (git-ignored).

```bash
./penv local models                   # what's downloaded + presets
./penv local models add qwen2.5-3b    # presets: qwen2.5-0.5b/1.5b/3b, llama3.2-1b/3b
./penv local models add bartowski/Llama-3.2-3B-Instruct-GGUF:Llama-3.2-3B-Instruct-Q4_K_M.gguf
./penv local models add https://huggingface.co/<owner>/<repo>/blob/main/<file>.gguf
./penv local start MODEL=qwen2.5-3b NODES=4
./penv local models rm qwen2.5-3b
```

**Options for `start`:**

| Option | Meaning | Default |
|---|---|---|
| `MODEL=` | preset name, file in `download/`, or path | `qwen2.5-0.5b` |
| `NODES=` | ring size, 2–4 | `3` |
| `SPLIT=` | `even` splits layers equally (reads the count from the model file); `halda` lets prima's scheduler decide, which may drop nodes for small models | `even` |
| `LAYER_WINDOW=` | exact split, e.g. `10,8,6` | — |
| `CTX=` | context length | `4096` |
| `PORT=` | local port for the chat API | `8080` |
| `BUILD=0` | skip rebuilding the image (faster if you haven't changed code) | build |
| `RAM=` | memory limit per rank, e.g. `3g,256m,256m` | `3g,2g,2g,2g` |
| `UBATCH=` | prompt chunk size in tokens, set on every node | `512` |
| `PIPELINE_PROMPT=1` | pipelined prompt processing (rank 0 sends chunks ahead) | off |
| `PIPELINE_DEPTH=` | most messages in the ring at once when pipelining | `8` |

All nodes read the same model file here, so the page cache is shared: weights one container read are not charged to another that uses them, and `RAM=` limits are only partly real. To test low memory properly, use `infra/local/lowmem-test.sh`, which gives each rank its own copy of the model and starts from an empty cache.

**Talking to it from code.** The API is OpenAI-compatible at `http://127.0.0.1:8080/v1/chat/completions`, so you can also use `curl` or any OpenAI client with that base URL.

**Each container has limits** (rank 0: 3 GB / 3 CPUs; others: 2 GB / 2 CPUs), plus simulated Wi-Fi delay (3–7 ms). Docker Desktop's total memory also caps how big a model fits; 3B models work with the default 8 GB. The containers share your laptop's CPU, so the speeds shown are only rough. Use your AWS dev env for real measurements.

`./penv local check` is the fixed pass/fail test that CI runs: a 3-node ring, one prompt, then it checks every node did its share.

## Everyday use

```bash
./penv local check            # free: the CI ring test on your laptop
git push                      # if node code changed, CI builds a new image (~7 min)
./penv up                     # your dev env (dev-<you>), running the image matching your code
./penv status                 # nodes, state, IPs
./penv run PROMPT="Hello"     # one prompt across the ring; log saved to S3
./penv ssh 0                  # shell on rank 0
./penv down                   # destroy it
```

- **`PROFILE=lowmem`** picks another simulated cluster (see `infra/profiles/`).
- **`ENV=prod`** points `status`, `run` and `ssh` at prod.
- **Idle dev nodes delete themselves** after 60 minutes with no prima run, SSM session or login. Spot nodes are terminated (no disk left behind); on-demand (`SPOT=0`) nodes power off. `./penv up` brings them back in about 5 minutes.
- **`PROFILE=small-2`** is a 2-node, ~$0.11/hour cluster for checking that the setup works.
- **`PENV_DRY_RUN=1`** prints what a command would do without doing it.

### Choosing models

Every env (your dev env and prod) can hold several models and switch between them without being rebuilt. The profile's model is loaded when a node boots; load others onto the running env:

```bash
./penv models                          # your library, presets, and what's on each node
./penv models load qwen2.5-3b          # put it on every node (23 s for this 2 GB model)
./penv run MODEL=qwen2.5-3b PROMPT="Hello"
./penv models rm qwen2.5-3b            # free node disk
./penv models add llama3.1-8b          # optional: keep a copy in your library
```

- **A model** is a preset (`qwen2.5-0.5b`/`1.5b`/`3b`, `llama3.2-1b`/`3b`, `llama3.1-8b`), a Hugging Face URL, or `owner/repo:file.gguf`, the same as `./penv local models`. `add` also takes a local `.gguf` file.
- **The library** is your account's `prima-models-<account>` bucket. `load` copies from it when it has the model (fast and free inside AWS), and otherwise downloads straight from Hugging Face on each node. Nodes also boot from the library copy when there is one. `add` copies through your computer, so it's only worth it for models you'll reuse.
- **Add `ENV=prod`** to any of these to use prod and prod's library.
- **Disk:** each node has 40 GB, enough for the boot model plus a few 8B models. `load` refuses if a model won't fit.
- **Loaded models live on the node's disk.** `./penv down`, `./penv up` with a new image, or a spot dev node deleting itself when idle removes them, leaving only the boot model. To change the boot model, use another profile or edit its `model`/`model_url`.
- **Which models fit.** A model bigger than the nodes' RAM still runs, because prima.cpp reads weights from disk as it needs them, but it's slow. `small-2` (4 GB + 2 GB) suits models up to 3B. For `llama3.1-8b`, use `hetero-4`, which boots with it.
- **Every run records its model.** `./penv run` saves `meta.txt` next to the log in the results bucket, with the image and the model it used.

Prod changes only when someone deploys it. After merging to `main` (which builds the `:main` image), a teammate goes to **Actions → deploy-prod → Run workflow**, or runs `./penv prod-apply` from `main`. Nothing deploys automatically.

## First-time setup (once per AWS account)

**Each teammate uses their own AWS account** (new accounts get $100 in credits on AWS's Free Plan). Credits can't be pooled; joining an AWS Organization even cancels them. So:

- Everyone runs **their own dev env in their own account**.
- **Prod lives in one agreed account.** Put its 12-digit ID in `PRIMA_PROD_ACCOUNT` in `infra/penv.conf`. `prod-*` commands refuse to run in any other account.

Each person, once:

1. **Create the account** at aws.amazon.com (Free Plan is fine). In the console, create an IAM user with `AdministratorAccess` and an access key. Then:
   ```bash
   aws configure          # paste the access key; region us-east-1
   ```
2. **Set up the account:**
   ```bash
   ./penv bootstrap
   ```
   This creates your state bucket, models and backup buckets, and a $100/month budget alert to your git e-mail (change it with `PRIMA_ALERT_EMAIL=` / `PRIMA_BUDGET_USD=`). In the prod account it also creates the CI roles.
3. **Let your nodes pull the image.** Create a GitHub token (classic) with only `read:packages`, then:
   ```bash
   aws ssm put-parameter --name /prima/ghcr-pull-token --type SecureString --overwrite --value <token>
   echo 'PRIMA_GHCR_USER=<your-github-username>' >> infra/penv.local.conf
   ```
4. **Check everything:**
   ```bash
   ./penv doctor
   ```

You don't need to upload a model: the profiles download it from Hugging Face when a node boots. See [Choosing models](#choosing-models) to use others.

**Prod account only, once:** in GitHub, Settings → Secrets and variables → Actions → Variables: add `AWS_PLAN_ROLE_ARN` and `AWS_DEPLOY_ROLE_ARN` (bootstrap prints them) and `PRIMA_GHCR_USER` (owner of the GHCR token in the prod account). This is done for account `000000000000`. Deploys are manual (Actions → deploy-prod → Run workflow), because GitHub Free can't require reviewers on private-repo environments.

### Prod access for teammates

Prod is in account `000000000000`. Teammates use it from their own accounts through the `prima-team` role (Terraform in `infra/bootstrap`), so no AWS keys are shared:

1. The teammate sends their account ID.
2. The prod owner adds it to `PRIMA_TEAM_ACCOUNTS` in `infra/penv.conf` and runs `./penv bootstrap`.
3. The teammate runs `./penv prod-access`.

After that, prod commands switch to the role automatically. Step-by-step instructions are in the README's [Team member setup](../README.md#team-member-setup).

The role currently has `AdministratorAccess`, because `./penv prod-apply` creates IAM roles. Narrow it if the team only needs to run and stop prod.

### Free Plan limits

- **Instance types.** Free Plan accounts can launch only free-tier-eligible types. The profiles use `m7i-flex.large`, `c7i-flex.large` and `t3.small`, which qualify. `./penv doctor` checks your account.
- **CPU.** These types only guarantee part of their CPU under long, heavy load. Run each measurement several times and report the variance.
- **Spot.** If `./penv up` fails because spot instances aren't allowed, use `./penv up SPOT=0`.
- **When the account ends.** A Free Plan account ends after 6 months or when the credits run out, whichever comes first.

### Keeping within $100

| Running | Cost |
|---|---|
| `hetero-4` cluster, on-demand (prod) | ~$0.32/hour (~$7.70/day) |
| `hetero-4` cluster, spot (dev) | ~$0.15/hour |
| `small-2` cluster (checking the setup works) | ~$0.11/hour |
| RDS database (prod) | ~$0.40/day |
| Disks (4 × 40 GB) | ~$0.43/day per environment, even when stopped |

Prices are approximate on-demand rates in us-east-1 and include public IPv4 addresses ($0.005/hour each).

**Left running all month, prod alone would cost ~$250**, more than the credits. So:

- **`./penv prod-stop` after every session** and `./penv prod-start` before the next one. A stopped prod costs about $0.30/day.
- **`./penv down`** your dev env when you're done.
- Use **`PROFILE=small-2`** while you're just checking that things work.

## How it works

```
infra/
  bootstrap/            once: state, models and backup buckets; GHCR token; budgets; CI roles
  modules/
    network/            VPC; ring-only security group; free S3 endpoint; no NAT gateway
    iam/                node role: SSM access, read models, own results bucket, backups (prod)
    data_store/         results bucket; RDS Postgres (prod) with an AWS-managed password
    prima_cluster/      one EC2 instance per profile node; boot script; fixed ring IPs
    environment/        the four modules above, plus the dev/prod switches
  envs/dev/             environment(spot, idle shutdown, container DB, no backups); workspace per person
  envs/prod/            environment(on-demand, managed DB, nightly backups)
  profiles/             simulated clusters (hetero-4, lowmem)
  node/                 scripts that run on each node (shipped inside the image)
```

**Dev and prod are the same cluster.** Both call `modules/environment` with the same profile. The only differences are four switches that affect cost and lifetime:

| Switch | dev | prod |
|---|---|---|
| `spot` | ✅ spot, terminates when idle/interrupted | on-demand, stops |
| `idle_shutdown` | ✅ after 60 min | — |
| `managed_db` | Postgres container on node 0 | ✅ RDS |
| `backups` | — | ✅ nightly, plus restore-if-empty at boot |

**Booting a node.** Each instance's boot script (`prima_cluster/user-data.sh.tftpl`):
1. installs Docker and the AWS CLI
2. pulls the node image using the GHCR token from SSM
3. copies the host scripts out of the image
4. writes `/etc/prima/node.env` (rank, neighbours' IPs, resource limits)
5. copies the profile's model from the model library (S3), or from Hugging Face if it isn't there

The image tag is part of the boot script, so **deploying a new image replaces the nodes** instead of patching them.

**Simulated home devices.** `node/launch.sh` starts the container with the node's memory, CPU and disk-read limits. `node/netem.sh` adds delay and a bandwidth cap, but only to ring traffic, so SSM, S3 and image pulls stay fast.

**Access.** No SSH keys and no inbound internet access. You reach a node through AWS Systems Manager (`./penv ssh`), and nodes only accept ring traffic from nodes in the same environment.

**State.** Terraform state lives in `s3://prima-tfstate-<account>/`:
- dev: `env/<you>/dev/terraform.tfstate`
- prod: `prod/terraform.tfstate`

S3 lock files stop two people from changing the same environment at once.

## Disaster recovery (Part 5)

Prod's database dumps and a copy of its results bucket go to the **backup bucket**. That bucket belongs to bootstrap, not prod, so deleting prod can't delete the backups.

Demo:

```bash
./penv run ENV=prod PROMPT="before"      # 1. show prod working; note the data
./penv prod-backup                       # 2. take a fresh backup
./penv prod-destroy                      # 3. delete prod (VPC, nodes, RDS, results bucket, IAM)
                                         #    show it's gone in the AWS console
./penv prod-apply                        # 4. rebuild from code; node 0 finds an empty
                                         #    database and restores the latest backup
./penv run ENV=prod PROMPT="after"       # 5. show it works and the data is back
```

`./penv prod-restore` restores the latest backup on demand. `infra/node/restore.sh <key>` on node 0 restores a specific dump.

## Testing the infrastructure code

All of these run without AWS, locally and in CI (`.github/workflows/infra.yml`):

```bash
infra/local/ring-check.sh                    # 3-node ring in Docker (also in image.yml)
infra/node/tests/test-idle-shutdown.sh       # idle-shutdown logic
infra/tests/test-penv.sh                     # ./penv commands incl. local (dry-run, stub tools)
terraform -chdir=infra/modules/prima_cluster test   # cluster wiring, mocked AWS
terraform -chdir=infra/modules/environment test     # dev vs prod, mocked AWS
```

For `terraform test`, run `terraform -chdir=<dir> init -backend=false` first.

## Troubleshooting

| Problem | Fix |
|---|---|
| Anything setup-related | `./penv doctor` |
| `InvalidParameterCombination` / not eligible for Free Tier | Your Free Plan account can't launch that instance type. Use the provided profiles, or upgrade the account |
| Spot request fails on `up` | `./penv up SPOT=0` |
| `prod lives in ...` | You're signed in to your own account; prod commands only work in the prod account |
| `commit ... isn't pushed` | `git push`, wait for the `image` workflow, retry |
| Nodes boot but `docker pull` says "not found" | CI hasn't finished building the image for your code yet (Actions → image). `infra/image-tag.sh` prints the tag `up` expects |
| `terraform >= 1.10 required` | `brew install hashicorp/tap/terraform` |
| Node never becomes ready | `./penv ssh <n>`, then `sudo tail -100 /var/log/prima-bootstrap.log` |
| `docker pull` denied on a node | The GHCR token in SSM is missing or expired (see first-time setup, step 2) |
| Ring hangs | Check every node has the same image (`./penv status`), then `docker logs prima-<rank>` on each node |
| Spot capacity error on `up` | Retry later, or use a profile with other instance types |
| State lock error | Someone else is applying the same environment; wait, then retry |
