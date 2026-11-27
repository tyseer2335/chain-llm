# Data pipeline

Turns benchmark runs on the ring into tables the report reads: raw logs in each
environment's results bucket (S3) → clean tables and curated views in its Postgres
(RDS in prod, a container on node 0 in dev).

```mermaid
flowchart LR
    subgraph sources["Sources"]
        bench["./penv run / bench<br/>prima.cpp on the ring"]
        gen["./penv prompts<br/>synthetic prompt sets"]
        ref["reference/published_results.csv<br/>paper + exo numbers"]
    end

    subgraph raw["Raw zone: s3://prima-ENV-results-ACCT (never modified)"]
        runs["runs/RUN_ID/rank0.log<br/>runs/RUN_ID/meta.json"]
        prompts["prompts/DATASET/VERSION/<br/>manifest.jsonl + .txt"]
        audit["pipeline/STAMP.json<br/>summary of each pipeline run"]
    end

    subgraph node0["Node 0 (the only machine allowed to reach the database)"]
        extract["extract<br/>aws s3 sync"]
        clean["clean: python3 -m prima_pipeline ingest<br/>parse · validate · dedupe · flag"]
        load["load: psql<br/>staging tables → upsert, one transaction"]
    end

    subgraph db["Postgres: database prima"]
        tables["clean tables<br/>runs · run_devices · models · prompts<br/>rejected_runs · reference_results"]
        views["curated views<br/>ttft_by_prompt_length · speedup_vs_baseline<br/>correctness_checks · run_bottleneck · run_outliers"]
    end

    bench --> runs
    gen --> prompts
    runs & prompts --> extract --> clean --> load
    ref --> clean
    clean --> audit
    load --> tables --> views
    views --> report["Report plots<br/>chunk-size cost model"]
    tables -. "nightly pg_dump (prod)" .-> backup[("Backup bucket<br/>survives prod-destroy")]
    raw -. "nightly sync (prod)" .-> backup
```

## What it ingests

| Part 2 dataset | Gets here by | Raw zone | Table |
|---|---|---|---|
| Benchmark-run telemetry | `./penv run`, `./penv bench` (node script `infra/node/run-prompt.sh`) | `runs/<run_id>/rank0.log`, `meta.json` | `runs` |
| Team device profiles | Halda's device table in the same log, plus the profile's limits (`meta.json`) | same | `run_devices` |
| Simulated Wi-Fi | Each node's link delay and bandwidth from the profile | same | `run_devices` |
| Hugging Face GGUF models | The model's metadata in the same log | same | `models` |
| Synthetic fixed-length prompts | `./penv prompts synthetic` | `prompts/synthetic/<version>/` | `prompts` |
| ShareGPT (real chats) | `./penv prompts sharegpt`: streams the Hugging Face file, joins each chat's turns up to the last user turn, keeps English, 3 per length bucket (128 to 4K) | `prompts/sharegpt/<version>/` | `prompts` |
| LongBench (long context) | `./penv prompts longbench`: 7 English tasks (QA, multi-doc QA, summarization, code), 3 per task spread from ~1K to 16K tokens, middle of the context cut to fit 16K | `prompts/longbench/<version>/` | `prompts` |
| Published results | `reference/published_results.csv` in this repo | (the repo) | `reference_results` |

One log covers four tables because llama-cli prints the model's metadata, Halda prints a
table of every device's measured CPU, memory and disk speed, and the perf report gives
the timings. TTFT is the perf report's `prompt eval time`: the whole prompt going around
the ring, without model loading. TPOT is `eval time` per decode step.

## When it runs

| Trigger | What for |
|---|---|
| After every `./penv run` and `./penv bench` | Results are in the database a few seconds after the run |
| `./penv pipeline [ENV=prod]` | On demand: after changing the parser, or to rebuild the tables from the raw zone |
| Nightly, 06:30 UTC (`prima-pipeline.timer` on node 0) | Catch anything missed; runs before the 07:00 backup so the dump is current |
| At node 0's boot, after `restore.sh` | A rebuilt environment's tables match its raw zone |

Every run re-reads the whole raw zone and upserts, so running it twice changes nothing, and
the database can always be rebuilt from S3. After a parser fix, `./penv pipeline` updates
every old run.

## Cleaning rules

- **Rejected** (kept in `rejected_runs` with the reasons, never silently dropped): no
  `rank0.log`; no prefill or decode timing (crashed, killed, still running); model failed to
  load; no start time; a `prompt_id` that isn't in any prompt manifest; a log identical to
  an earlier run's (duplicate upload); a corrupt `meta.json` (not a JSON object; a model,
  system or prompt_id that isn't text; a cluster that isn't a list of nodes; a fixed
  `layer_window` that prima.cpp would refuse, such as `8 8 8` or `8,0,8`).
- **Never fatal**: one bad run is rejected on its own and never stops the others loading,
  and every accepted row fits its column, so the load can't roll back. The rules and the
  tests for each edge case are listed in `prima_pipeline/runs.py`.
- **Flagged** (loaded, with `runs.flags`): `fixed_layer_window` (no Halda, so no device
  measurements), `ad_hoc_prompt` (typed prompt, not from a set), `sampled_output`
  (temperature > 0, so outputs can't be compared), `device_dropped` (Halda gave a device
  no layers), `legacy_meta` / `no_cluster_config` (runs from before `meta.json`),
  `cold_cache` (page cache emptied first, `COLD=1`), `bad_meta_value` (a descriptive value
  in `meta.json`, like `chunk_size` or a node's limits, had the wrong type or didn't fit
  its column, so it was stored as null).
- **Outliers**: `run_outliers` lists runs whose prefill time per token or decode time
  per token is far from similar runs (same system, model, cluster, layer split and length
  bucket): more than 3 median absolute deviations and more than 10% of the median.
  `ttft_by_prompt_length` and `speedup_vs_baseline` leave them out. The flex/t3 instances
  can be throttled mid-run, and a cold start (first run after boot) decodes slowly.
- **Configurations**: summaries never mix layer splits. `split` is `halda` when Halda
  chose the layers (it may drop devices) or the fixed split, e.g. `8,8,8,8`.
- **Units**: everything in ms, GiB, GB/s and GFLOPS; profile sizes like `1536m` become GB.

## Tables

Full definitions with comments: [sql/schema.sql](sql/schema.sql) (clean) and
[sql/curated.sql](sql/curated.sql) (views).

| Table | One row per | Key columns |
|---|---|---|
| `runs` | request | `run_id`, `system`, `model_id`, `cluster`, `prompt_id`, `prompt_tokens`, `ttft_ms`, `tpot_ms`, `layer_window`, `chunk_size`, `output_sha256`, `flags`, `image` |
| `run_devices` | device per run | configured `ram_limit_gb`, `cpu_limit`, `disk_limit_mbps`, `net_delay_ms`, `net_limit_mbit`; measured `cpu_gflops_q4k`, `mem_avail_gib`, `disk_read_seq_gbps`; `layer_window`; `profile` (all of Halda's table, jsonb) |
| `models` | model file | `num_layers`, `hidden_dim`, `param_count`, `quantization`, `size_gib` |
| `prompts` | prompt | `dataset`, `dataset_version`, `token_length`, `length_bucket`, `task_type`, `s3_key` |
| `rejected_runs` | rejected run | `reasons` |
| `reference_results` | published number | `source`, `system`, `model`, `hardware`, `ttft_ms`, `tpot_ms` |
| `pipeline_runs` | pipeline run | counts seen / loaded / rejected |

| View | Answers |
|---|---|
| `ttft_by_prompt_length` | Median / p90 TTFT per system, model, cluster and prompt length (the main plot) |
| `speedup_vs_baseline` | TTFT speedup and TPOT ratio of prima-batched over prima.cpp on the same prompt (empty until prima-batched exists) |
| `correctness_checks` | At temperature 0, do all runs of a model on a prompt print the same text? |
| `run_bottleneck` | Which device has the most layers per GFLOP (estimated bottleneck) |
| `run_outliers` | Runs far from similar runs |

## Usage

```bash
./penv prompts synthetic                    # once per env: 128 ... 16384-token prompts
./penv prompts sharegpt                     # 15 real chats, 128 to 4K tokens
./penv prompts longbench                    # 21 long-context prompts, ~1K to 16K tokens
./penv bench LENGTHS=128,512,1024 REPEAT=3  # runs them at TEMP=0, then loads the database
./penv bench PROMPT_SET=longbench/v1 LENGTHS=2048,4096
./penv pipeline                             # load again by hand (normally automatic)
./penv db                                   # row counts and TTFT by prompt length
./penv db "select * from rejected_runs"     # any SQL (add ENV=prod for prod)
```

Locally, without AWS:

```bash
cd pipeline
python3 -m unittest discover -s tests       # all unit tests, standard library only
python3 -m prima_pipeline ingest --raw tests/fixtures/raw --out /tmp/out   # see the CSVs
PGHOST=... PGDATABASE=... tests/test-load.sh   # load the fixtures into any empty Postgres
```

The pipeline uses only Python's standard library and the `postgres` image's `psql`, so
nodes need nothing installed beyond what they boot with. The code ships inside the node
image, like the node scripts, so it always matches the image that produced the runs.

## Tests and coverage

Every line and branch of `prima_pipeline/` is covered by the unit tests (118 tests, under
a second):

```bash
cd pipeline
python3 -m pip install -r requirements-dev.txt   # pytest and pytest-cov, for coverage only
python3 -m pytest --cov                           # fails below 100% (pyproject.toml)
python3 -m pytest --cov --cov-report=html         # then open htmlcov/index.html
```

| File | What it tests |
|---|---|
| [tests/test_pipeline.py](tests/test_pipeline.py) | The main paths: log parsing, cleaning a run, ingest, prompt sets, stage summaries |
| [tests/test_inputs.py](tests/test_inputs.py) | Every rejection reason and fallback in `runs.build`, and bad manifests and reference rows in ingest |
| [tests/test_parse_edges.py](tests/test_parse_edges.py) | Empty and partial logs, Halda's re-solves, and the line-start rule of the whole-log patterns |
| [tests/test_prompt_sources.py](tests/test_prompt_sources.py) | Downloads and the download cache (mocked), the streaming JSON reader, and ShareGPT's choices |
| [tests/test_cli.py](tests/test_cli.py) | `python3 -m prima_pipeline` with every command and option |

The [pipeline workflow](../.github/workflows/pipeline.yml) runs the same command in CI.
On a pull request it comments the coverage of the changed files. On `main` it updates
the badge at the top of the [README](../README.md); the per-file report is on the
`python-coverage-comment-action-data` branch. Each push to `main` that changes the
pipeline updates them; to update them without one, open Actions → pipeline → Run
workflow on `main`.

Profiling of the five main functions, and what it led us to change, is in
[profiling/README.md](profiling/README.md).

## Next steps (not built yet)

- **Exact token counts for prompt sets**: ShareGPT and LongBench lengths are estimated
  (4 characters per token) because the nodes have no tokenizer; runs record the exact
  count. Counting with the model's tokenizer would make the buckets exact.
- **Per-device timing**: compute, network and disk time per device per run need timers in
  prima.cpp. Today only rank 0's totals and Halda's measurements are recorded; every rank
  saving its log would add peak memory per device.
- **Measured network**: iperf3/ping between nodes (and from team home networks) into a
  `network_samples` table, next to the configured netem values.
- **Stronger correctness checks**: llama.cpp's perplexity / KL-divergence tool on
  WikiText-2 against saved baseline logits, instead of comparing printed text.
- **Orchestration and monitoring**: a scheduler such as Dagster or Prefect once there are
  more steps, and alerts when a run is rejected.
