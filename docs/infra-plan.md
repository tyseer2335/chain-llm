# Infrastructure Plan (A2 Part 4 & 5)

Owner: Part 4. Due: **Oct 16, 10:59pm**. Status: planning. AWS credits are currently not working, so the AWS-free steps come first.

## 1. Goals

- **Part 4 (30 marks).** Infrastructure-as-code for the project's pipeline and test cluster. Graded on code clarity, completeness, alignment with Parts 1–3, and **multiple environments**.
- **Part 5 (20 marks).** Record a demo of destroying prod and restoring it from code. It must cover services, database and data, configuration, access controls, and a check that the system works afterwards.
- Make it easy for teammates to use: one command to bring up a personal cluster, with no Terraform knowledge needed.

## 2. Environments

| | `prod` | `dev-<name>` (one per teammate) |
|---|---|---|
| Purpose | Final benchmark results; the Part 5 destroy/restore target | Test your own changes without conflicts |
| Cluster profile | `hetero-4` (default) | `hetero-4` (**same as prod**) |
| Instance types, throttles, network emulation | same | same |
| Docker image, node scripts | same | same |
| Pricing | On-demand | **Spot** (same hardware, ~70% cheaper) |
| Idle auto-shutdown | Off | On (60 min) |
| Database | RDS Postgres 16 | Postgres 16 container on node 0 |
| Backups | Nightly → backup bucket | None |
| Who applies | CI after PR merge + approval (or `./penv prod-apply`) | The owner, anytime (`./penv up`) |

**Parity rule:** dev and prod differ only in the rows that change cost or lifetime (pricing, idle shutdown, backups, database hosting). Everything that affects behaviour or timings is identical.

Other profiles (e.g. `lowmem`) apply identically to both environments. You choose one per run with `./penv up PROFILE=lowmem`.

**Not an environment:** the local 3-container check below is a one-off test that the image works. It isn't maintained infrastructure.

## 3. Architecture (per environment)

```
                    ┌────────────── VPC (one per env) ──────────────┐
                    │  SG "ring": in 9000-9015, 10000-10015 from SG  │
  ./penv ssh ──SSM──┼─► node0 (rank 0, master) ─► node1 ─► node2 ─► node3 ─┐
                    │      ▲                                         │  │
                    │      └──────────────── ring ───────────────────┘  │
                    │  each node: docker run prima-node:<sha>           │
                    │             throttle.sh (cgroups + tc netem)      │
                    └───────────────────────┬───────────────────────────┘
                                            │ S3 gateway endpoint (free)
             ┌──────────────────────────────┼─────────────────────────────┐
             ▼                              ▼                             ▼
   models bucket (shared, RO)   results bucket (per env)        Postgres (RDS | container)
                                            │ nightly (prod only)
                                            ▼
                                 backup bucket (bootstrap; survives prod destroy)
```

- Nodes sit in a public subnet with **no inbound rules from the internet**. They need outbound access to pull the image from GHCR. This avoids a NAT gateway (~$32/month). S3 traffic goes through a free gateway endpoint.
- Access is SSM Session Manager only: no port 22, no key pairs.

## 4. Components

### 4.1 Node image: `.devops/prima-node.Dockerfile`
- CPU build of this fork with `USE_HIGHS=1` on every node (one image for every rank), plus HiGHS (built from source in a build stage), libzmq, fio, AWS CLI.
- Builds for both ARM (Graviton instances, Apple Silicon laptops) and x86.
- Pushed to **GHCR** (`ghcr.io/prithviseran/prima-node:<git-sha>`), which needs no AWS. Tagged `:main` on merges.
- **Done when:** 3 containers running a tiny model (Qwen2.5-0.5B Q4_K_M) form a ring and generate text.

### 4.2 Node scripts: `infra/node/`, baked into the image
- `start-ring.sh` reads rank, world size, next-node IP and master IP from environment/instance tags. It then:
  - fetches the model from S3 into a local disk cache
  - runs prima.cpp with explicit `-t <cores>`. The profiler reads total cores, not the container's CPU limit, so the thread count has to be set by hand.
- `throttle.sh` applies the node spec:
  - memory and CPU via Docker flags
  - disk read speed via `io.max`
  - network emulation via `tc netem` delay + rate
- `idle-shutdown.sh` (dev only) shuts the node down when there's no prima process and no SSM session for 60 min. Instances are set to *stop* on shutdown, not terminate.

### 4.3 Cluster profiles: `infra/profiles/*.tfvars`
```hcl
nodes = [
  { name = "desktop", instance = "m7g.xlarge", ram_limit = "12G", cpus = 4, disk_mbps = 400, net_delay_ms = 3, net_mbit = 610 },
  { name = "laptop1", instance = "m7g.large",  ram_limit = "6G",  cpus = 2, disk_mbps = 250, net_delay_ms = 5, net_mbit = 500 },
  { name = "laptop2", instance = "m7g.large",  ram_limit = "6G",  cpus = 2, disk_mbps = 200, net_delay_ms = 5, net_mbit = 450 },
  { name = "phone",   instance = "c7g.large",  ram_limit = "3G",  cpus = 2, disk_mbps = 120, net_delay_ms = 7, net_mbit = 320 },
]
```
- `hetero-4`: default, loosely based on the paper's D1–D4 mix (numbers to be tuned).
- `lowmem`: smaller memory limits, so weights must stream from disk (the case where pipelining risks disk contention).
- EBS gp3 throughput is set per node, to be at least `disk_mbps`.

### 4.4 Terraform: `infra/`
```
infra/
  bootstrap/        # applied ONCE, never destroyed; local state
                    #   S3 state bucket (use_lockfile), models bucket, backup bucket (versioned),
                    #   AWS Budgets alerts (50%/80%), GitHub OIDC deploy role
  modules/
    network/        # VPC, public subnet, SG "ring", S3 gateway endpoint
    iam/            # per-env instance role: SSM core, read models/*, write own results bucket
    prima_node/     # EC2 (spot|on-demand), gp3 volume, user-data → docker run + throttle + start-ring
    prima_cluster/  # for_each over profile nodes; wires rank/next/master via tags
    data_store/     # results bucket + (RDS | Postgres container), backup job (prod)
  envs/
    dev/            # one Terraform workspace per teammate: dev-<name>
    prod/           # separate state key; restores DB from latest backup when empty
  profiles/
  tests/            # `terraform test` with mock providers (runs offline/CI)
```
- Every resource is named `prima-<env>-...` and tagged `env`, `owner`, `profile`.
- Remote state lives at `s3://<state-bucket>/<env>/terraform.tfstate`, so environments are fully isolated.
- **Part 3 interface:** this module provides the bucket and database. Part 3's pipeline owns the tables and migrations. We need to agree on the bucket folder layout and the database name.

### 4.5 `./penv` (root helper; the root `Makefile` is llama.cpp's, so we don't touch it)

| Command | Action |
|---|---|
| `./penv up [PROFILE=hetero-4]` | Create/update `dev-$USER` using the image for the current commit; prints estimated $/hr |
| `./penv status` | Nodes, ring health, uptime, rough cost so far |
| `./penv ssh <n>` | SSM shell on node n |
| `./penv run MODEL=... PROMPT=...` | Start the ring and run one prompt |
| `./penv bench SUITE=ttft` | Benchmark sweep; results go to the env's bucket, tagged with the image SHA |
| `./penv stop` / `start` | Pause/resume VMs (disks kept) |
| `./penv down` | Destroy your dev env |
| `./penv prod-plan` / `prod-apply` / `prod-backup` / `prod-destroy` | Prod operations; confirmation required; main branch only |

### 4.6 CI/CD: `.github/workflows/`

| Workflow | Trigger | AWS? |
|---|---|---|
| `image.yml`: build + push `prima-node:<sha>` | push to any branch touching `src/ common/ ggml/ .devops/ infra/node/` | No |
| `ring-test.yml`: 3-process ring on the CI machine with a tiny model; check it generates text | PR | No |
| `infra.yml`: `terraform fmt -check`, `validate`, `test` | PR touching `infra/` | No |
| `infra.yml`: `plan` against prod, posted as a PR comment | PR touching `infra/` | Yes |
| `deploy-prod.yml`: `terraform apply` prod with `:main` image, behind GitHub "production" approval | merge to main | Yes |

### 4.7 Backups and disaster recovery (Part 5)
- Nightly (and `./penv prod-backup`):
  - `pg_dump` → `s3://backup/pg/<timestamp>.dump`
  - results bucket sync → `s3://backup/results/`
- The backup bucket lives in **bootstrap**, so destroying prod can't delete it.
- `envs/prod` apply: if the database is empty, restore the latest dump and the results.
- **Demo:** show prod working → `./penv prod-destroy` → show it's gone in the AWS console → `./penv prod-apply` → show security group, IAM, config and database data restored → `./penv bench SUITE=smoke --env prod` passes.

## 5. Team workflow

1. `git checkout -b feat/x`
2. (Optional) quick local check with containers.
3. Push → CI builds `prima-node:<sha>` → `./penv up` → `./penv bench` in `dev-<you>` → `./penv down`.
4. Open PR → CI: build, ring test, Terraform checks/plan.
5. Review + merge → image `:main` built → a teammate approves the "production" deploy → prod updated.
6. `./penv bench --env prod` → results (tagged with image SHA) flow into Part 3's pipeline.

## 6. Cost (us-east-1, approx.; check the AWS pricing calculator)

| Item | Estimate |
|---|---|
| `hetero-4` on-demand (prod) | ~$0.25–0.35/hr while running |
| `hetero-4` spot (each dev env) | ~$0.08–0.12/hr while running |
| RDS db.t4g.micro (prod) | ~$12/month |
| EBS (4 × ~30 GB gp3 per env) | ~$10/month per env, **even when stopped** |
| S3 (models ~10 GB + results) | <$2/month |

Guardrails: idle shutdown in dev, budget alerts, `./penv status` cost line, and destroy (not just stop) dev envs you won't use for days.

## 7. Build order

| Date | Step | Needs AWS |
|---|---|---|
| Oct 9–10 | 4.1 Dockerfile; 3-container ring check | No |
| Oct 10 | 4.2 node scripts (test throttling in local containers) | No |
| Oct 10–11 | 4.6 `image.yml`, `ring-test.yml`, `infra.yml` (offline checks) | No |
| Oct 11–12 | 4.3 profiles + 4.4 modules + `terraform test` with mocks | No |
| Oct 12 | 4.5 `./penv`, `docs/infra.md` quickstart | No |
| When credits work | bootstrap → `dev-<me>` → fix real-AWS issues (~1 day) | Yes |
| +1 day | `envs/prod`, backups/restore, `deploy-prod.yml` | Yes |
| Oct 14 | Rehearse destroy/restore on a dev env | Yes |
| Oct 15 | Record Part 5 demo; write up Part 4 | Yes |

**Cut first if late:** prod plan comment in CI, `./penv status` cost line, `lowmem` profile. **Never cut:** separate state per env, backup bucket outside prod, SSM-only access, identical profile for dev and prod.

## 8. Fallback if AWS credits aren't fixed by ~Oct 13

- Ask the TA early.
- Add `infra/envs/local-dev` and `infra/envs/local-prod`, using the Terraform Docker provider with MinIO (S3) and Postgres containers, the same image and the same scripts.
- Do the Part 5 demo locally (destroy local-prod → restore from the MinIO backup bucket).
- Submit the AWS modules as validated and tested with mocks.

## 9. Open questions

1. AWS account type: **regular account with credits** vs **AWS Academy Learner Lab**? A Learner Lab blocks custom IAM roles, OIDC and budgets, and its sessions expire after ~4h. If so, the IAM/CI parts must be redesigned.
2. Does the A2 code need to live in the course repo's `a2/` folder, or can it link here?
3. Teammate usernames for `dev-<name>` workspaces.
4. ~~Part 3: results folder layout and database name.~~ Settled: database `prima`, tables in `public`; raw zone `runs/<run_id>/{rank0.log,meta.json}`, `prompts/<dataset>/<version>/`, `pipeline/<stamp>.json`. See [pipeline/README.md](../pipeline/README.md).

## 10. Changes made during implementation

| Planned | Built | Why |
|---|---|---|
| Graviton (ARM) instances, multi-arch image | **x86** (`m7i`/`c7i`), amd64 image from CI; Macs build arm64 locally | GitHub's free ARM runners aren't available for private repos, and emulated ARM builds are too slow |
| Dev nodes stop when idle | Dev nodes **terminate** when idle | One-time spot instances can't be stopped. Terminating also leaves no disk to pay for; `./penv up` recreates them |
| `./penv stop` / `start` | Dropped | Not needed once idle dev nodes terminate |
| Backups restored by `apply` | Prod node 0 restores at boot if the database is empty; `./penv prod-restore` on demand | Keeps Terraform declarative |
| Manual layer split only in docs | `PRIMA_LAYER_WINDOW` setting; ring check pins 8/8/8 | Halda sometimes drops nodes or keeps a tiny model on rank 0, which wouldn't test the ring |
| Makefile untouched | Added `GGML_NO_NATIVE=1` | Builds always used `-march=native`, so CI-built images could crash on other CPUs |
| `./penv bench` | `./penv run` (one prompt; log + image tag saved to S3) | Benchmark suites depend on the research work; `run` is the building block |

Status (Oct 9): everything that doesn't need AWS is built and tested. Next: run bootstrap once credits work, then `./penv up`, then fix whatever only real AWS shows up.

## 11. Change: one AWS account per person (Oct 14)

The course's shared AWS credits didn't work out, so each teammate uses their own new account. New accounts are on AWS's Free Plan: $100 in credits, 6 months, and only free-tier-eligible instance types.

| Before | Now |
|---|---|
| One shared account; dev workspaces and prod in it | Each person's dev env is in their own account; prod lives in one agreed account (`PRIMA_PROD_ACCOUNT`) |
| `bootstrap` once for the team; `backend.tf` committed | `./penv bootstrap` once **per account**; the S3 backend file is generated and git-ignored |
| CI roles always created | CI roles only in the prod account |
| `m7i.xlarge` / `m7i.large` / `c7i.large` | Free Plan types: `m7i-flex.large`, `c7i-flex.large`, `t3.small` |
| Models uploaded to S3 | Profiles download the model from Hugging Face (`model_url`); S3 still works |
| Prod always on | `./penv prod-stop` / `prod-start` (prod 24/7 would cost ~$250/month) |
| 40 GB disks | 20 GB disks |
| — | `./penv doctor` checks tools, sign-in, bootstrap, token and instance-type eligibility; `SPOT=0`; `small-2` profile |

**Deploy approval (Oct 14):** the org is on GitHub Free, where private-repo environments can't require reviewers. So `deploy-prod` is manual-only (Actions → Run workflow, from `main`) instead of automatic after merge with an approval gate.

## 12. Change: models per environment (Oct 21)

Testing on many models is part of the experiments, so a model is no longer fixed per env.

| Before | Now |
|---|---|
| Each env runs only its profile's model; another model means a new profile and a rebuild | `./penv models load <model>` puts any model on a running env's nodes; `./penv run MODEL=` picks one per run |
| Models bucket unused | It's the account's model library (`./penv models add`). Nodes boot and load from it when it has the model, else from Hugging Face |
| Presets only for the local sandbox | One preset list (`infra/models.sh`) for local and AWS, plus `llama3.1-8b` |
| 20 GB node disks | 40 GB, so several models fit |
| Run metadata: image only | `meta.txt` records the image and the model |
