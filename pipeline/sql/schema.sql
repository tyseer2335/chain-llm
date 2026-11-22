-- Clean tables of the prima warehouse (Postgres 16: RDS in prod, a container in dev).
--
-- Applied at the start of every pipeline run, so every statement is idempotent.
-- Tables live in the public schema: infra/node/restore.sh treats "no tables in
-- public" as an empty database that needs restoring.
--
-- Raw data (the source of truth) stays in the environment's results bucket; these
-- tables can always be rebuilt from it by re-running the pipeline.

SET client_min_messages = warning;

-- One row per model file seen in a run (Part 1 dataset #5, first half).
CREATE TABLE IF NOT EXISTS models (
    model_id       text PRIMARY KEY,      -- .gguf file name without the extension
    name           text,                  -- general.name from the GGUF metadata
    arch           text,                  -- llama, qwen2, ...
    size_class     text,                  -- llama.cpp's "model type", e.g. 8B
    quantization   text,                  -- e.g. Q4_K - Medium
    param_count    bigint,
    num_layers     integer,
    hidden_dim     integer,
    size_gib       numeric(10, 3),
    first_seen     timestamptz NOT NULL DEFAULT now()
);

-- Prompts the benchmark harness sends (Part 1 dataset #1). Loaded from the
-- manifest.jsonl of each prompt set under prompts/<dataset>/<version>/ in S3.
CREATE TABLE IF NOT EXISTS prompts (
    prompt_id        text PRIMARY KEY,    -- <dataset>-<version>-<n>
    dataset          text NOT NULL,       -- synthetic, sharegpt, longbench
    dataset_version  text NOT NULL,
    task_type        text,                -- chat, qa, summarization, code, filler
    num_turns        integer,
    token_length     integer NOT NULL CHECK (token_length > 0),
    length_bucket    integer NOT NULL,    -- nominal length: 128, 512, 1024, ...
    truncated        boolean NOT NULL DEFAULT false,
    s3_key           text NOT NULL,       -- the prompt text, relative to the results bucket
    text_sha256      text NOT NULL
);

-- One row per request run on a ring (Part 1 dataset #6).
CREATE TABLE IF NOT EXISTS runs (
    run_id           text PRIMARY KEY,    -- the runs/<run_id>/ folder in S3
    started_at       timestamptz NOT NULL,
    env              text NOT NULL,       -- prima-prod, prima-dev-<name>
    cluster          text NOT NULL,       -- profile name, or node names joined with +
    world            integer NOT NULL CHECK (world >= 1),
    active_devices   integer,             -- devices that got layers (Halda can drop weak ones)
    system           text NOT NULL,       -- prima.cpp (baseline) or prima-batched
    image            text,                -- node image; the tag is the code version
    model_id         text NOT NULL REFERENCES models,
    prompt_id        text REFERENCES prompts,   -- null for ad-hoc prompts
    prompt_tokens    integer NOT NULL CHECK (prompt_tokens > 0),
    decode_steps     integer NOT NULL CHECK (decode_steps >= 0),
    ctx              integer,
    n_batch          integer,
    n_predict        integer,
    temperature      real,
    seed             bigint,
    chunk_size       integer,             -- null until pipelined prefill exists
    scheduler        text NOT NULL,       -- halda, or fixed (LAYER_WINDOW=)
    rounds           integer,             -- Halda's k: trips around the ring per token
    layer_window     integer[],           -- layers per rank and round
    load_ms          double precision,
    ttft_ms          double precision NOT NULL CHECK (ttft_ms > 0),  -- prompt eval time
    prefill_tok_per_s double precision,
    tpot_ms          double precision,    -- eval time per decode step
    decode_tok_per_s double precision,
    total_ms         double precision,
    output_sha256    text,                -- fingerprint of the printed text, for correctness checks
    flags            text[] NOT NULL DEFAULT '{}',
    raw_key          text NOT NULL,       -- where the raw log lives in the results bucket
    ingested_at      timestamptz NOT NULL DEFAULT now()
);

-- Columns added after the first release (CREATE TABLE IF NOT EXISTS skips existing tables)
ALTER TABLE runs ADD COLUMN IF NOT EXISTS active_devices integer;

CREATE INDEX IF NOT EXISTS runs_model_cluster ON runs (model_id, cluster, system);

-- One row per device per run (Part 1 datasets #2 and #3): the limits the cluster
-- profile gave the node, and what Halda's profiler measured on it.
CREATE TABLE IF NOT EXISTS run_devices (
    run_id              text NOT NULL REFERENCES runs ON DELETE CASCADE,
    rank                integer NOT NULL,
    node_name           text,             -- desktop, laptop1, ... from the profile
    instance_type       text,
    -- configured (simulated home device)
    ram_limit_gb        numeric(8, 2),
    cpu_limit           numeric(6, 2),
    disk_limit_mbps     integer,
    net_delay_ms        numeric(8, 2),
    net_limit_mbit      integer,
    -- measured by Halda's device profiler (null when the layer split was fixed)
    device_name         text,
    cpu_cores           integer,
    cpu_gflops_f32      double precision,
    cpu_gflops_q4k      double precision,
    mem_total_gib       double precision,
    mem_avail_gib       double precision,
    ram_read_gbps       double precision,
    disk_read_seq_gbps  double precision,
    disk_read_rnd_gbps  double precision,
    -- scheduler decision
    layer_window        integer,
    gpu_layers          integer,
    profile             jsonb,            -- every row of Halda's device table, as printed
    -- prompt processing on this device, summed over its stage timing records (null for
    -- runs without PRIMA_STAGE_TIMING=1; the disk columns need a build that counts reads)
    prefill_compute_ms  double precision,
    prefill_wait_ms     double precision,  -- blocked waiting for activations
    prefill_prefetch_ms double precision,
    prefill_disk_read_mb double precision, -- read from storage, e.g. weights paged back in
    prefill_majflt      bigint,            -- page faults that waited for storage
    PRIMARY KEY (run_id, rank)
);

-- Columns added after the first release
ALTER TABLE run_devices ADD COLUMN IF NOT EXISTS prefill_compute_ms double precision;
ALTER TABLE run_devices ADD COLUMN IF NOT EXISTS prefill_wait_ms double precision;
ALTER TABLE run_devices ADD COLUMN IF NOT EXISTS prefill_prefetch_ms double precision;
ALTER TABLE run_devices ADD COLUMN IF NOT EXISTS prefill_disk_read_mb double precision;
ALTER TABLE run_devices ADD COLUMN IF NOT EXISTS prefill_majflt bigint;

-- Runs that failed validation, with the reasons. Kept so nothing disappears silently.
CREATE TABLE IF NOT EXISTS rejected_runs (
    run_id       text PRIMARY KEY,
    raw_key      text NOT NULL,
    reasons      text[] NOT NULL,
    rejected_at  timestamptz NOT NULL DEFAULT now()
);

-- Reference numbers from papers and release notes (Part 2: published results),
-- from pipeline/reference/published_results.csv.
CREATE TABLE IF NOT EXISTS reference_results (
    source         text NOT NULL,         -- e.g. prima.cpp paper, Table 3
    system         text NOT NULL,
    model          text NOT NULL,
    hardware       text NOT NULL,
    prompt_tokens  integer,
    ttft_ms        double precision,
    tpot_ms        double precision,
    note           text,
    PRIMARY KEY (source, system, model, hardware)
);

-- One row per pipeline run, for auditing what was loaded when.
CREATE TABLE IF NOT EXISTS pipeline_runs (
    id           bigserial PRIMARY KEY,
    finished_at  timestamptz NOT NULL DEFAULT now(),
    runs_seen    integer NOT NULL,
    runs_loaded  integer NOT NULL,
    runs_rejected integer NOT NULL,
    prompts_loaded integer NOT NULL
);
