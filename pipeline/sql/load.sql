-- Load the CSVs written by `python3 -m prima_pipeline ingest` into the clean tables.
-- Run with psql from the folder holding the CSVs, after schema.sql:
--     psql -v ON_ERROR_STOP=1 -f schema.sql -f load.sql -f curated.sql
--
-- Idempotent: the pipeline re-reads the whole raw zone each time, and every table is
-- upserted on its key, so running it twice (or after a restore) changes nothing.
-- One transaction: a bad file leaves the database as it was.

BEGIN;

CREATE TEMP TABLE stage_models (LIKE models INCLUDING DEFAULTS) ON COMMIT DROP;
CREATE TEMP TABLE stage_prompts (LIKE prompts INCLUDING DEFAULTS) ON COMMIT DROP;
CREATE TEMP TABLE stage_runs (LIKE runs INCLUDING DEFAULTS) ON COMMIT DROP;
CREATE TEMP TABLE stage_run_devices (LIKE run_devices INCLUDING DEFAULTS) ON COMMIT DROP;
CREATE TEMP TABLE stage_rejected (LIKE rejected_runs INCLUDING DEFAULTS) ON COMMIT DROP;
CREATE TEMP TABLE stage_references (LIKE reference_results INCLUDING DEFAULTS) ON COMMIT DROP;

-- HEADER MATCH: fail if a CSV's columns drift from this list
\copy stage_models (model_id, name, arch, size_class, quantization, param_count, num_layers, hidden_dim, size_gib) FROM 'models.csv' WITH (FORMAT csv, HEADER MATCH)
\copy stage_prompts (prompt_id, dataset, dataset_version, task_type, num_turns, token_length, length_bucket, truncated, s3_key, text_sha256) FROM 'prompts.csv' WITH (FORMAT csv, HEADER MATCH)
\copy stage_runs (run_id, started_at, env, cluster, world, active_devices, system, image, model_id, prompt_id, prompt_tokens, decode_steps, ctx, n_batch, n_predict, temperature, seed, chunk_size, scheduler, rounds, layer_window, load_ms, ttft_ms, prefill_tok_per_s, tpot_ms, decode_tok_per_s, total_ms, output_sha256, flags, raw_key) FROM 'runs.csv' WITH (FORMAT csv, HEADER MATCH)
\copy stage_run_devices (run_id, rank, node_name, instance_type, ram_limit_gb, cpu_limit, disk_limit_mbps, net_delay_ms, net_limit_mbit, device_name, cpu_cores, cpu_gflops_f32, cpu_gflops_q4k, mem_total_gib, mem_avail_gib, ram_read_gbps, disk_read_seq_gbps, disk_read_rnd_gbps, layer_window, gpu_layers, profile, prefill_compute_ms, prefill_wait_ms, prefill_prefetch_ms, prefill_disk_read_mb, prefill_majflt) FROM 'run_devices.csv' WITH (FORMAT csv, HEADER MATCH)
\copy stage_rejected (run_id, raw_key, reasons) FROM 'rejected_runs.csv' WITH (FORMAT csv, HEADER MATCH)
\copy stage_references (source, system, model, hardware, prompt_tokens, ttft_ms, tpot_ms, note) FROM 'reference_results.csv' WITH (FORMAT csv, HEADER MATCH)

-- Models: keep what we already know when a newer log leaves a field empty
INSERT INTO models AS m (model_id, name, arch, size_class, quantization, param_count, num_layers, hidden_dim, size_gib)
SELECT model_id, name, arch, size_class, quantization, param_count, num_layers, hidden_dim, size_gib
FROM stage_models
ON CONFLICT (model_id) DO UPDATE SET
    name         = coalesce(EXCLUDED.name, m.name),
    arch         = coalesce(EXCLUDED.arch, m.arch),
    size_class   = coalesce(EXCLUDED.size_class, m.size_class),
    quantization = coalesce(EXCLUDED.quantization, m.quantization),
    param_count  = coalesce(EXCLUDED.param_count, m.param_count),
    num_layers   = coalesce(EXCLUDED.num_layers, m.num_layers),
    hidden_dim   = coalesce(EXCLUDED.hidden_dim, m.hidden_dim),
    size_gib     = coalesce(EXCLUDED.size_gib, m.size_gib);

INSERT INTO prompts
SELECT * FROM stage_prompts
ON CONFLICT (prompt_id) DO UPDATE SET
    dataset = EXCLUDED.dataset, dataset_version = EXCLUDED.dataset_version,
    task_type = EXCLUDED.task_type, num_turns = EXCLUDED.num_turns,
    token_length = EXCLUDED.token_length, length_bucket = EXCLUDED.length_bucket,
    truncated = EXCLUDED.truncated, s3_key = EXCLUDED.s3_key, text_sha256 = EXCLUDED.text_sha256;

-- A run is either loaded or rejected, never both (e.g. after a parser fix)
DELETE FROM rejected_runs WHERE run_id IN (SELECT run_id FROM stage_runs);
DELETE FROM runs WHERE run_id IN (SELECT run_id FROM stage_rejected);

-- Runs: re-derive every column from the raw log, so parser fixes reach old runs
INSERT INTO runs AS r
SELECT * FROM stage_runs
ON CONFLICT (run_id) DO UPDATE SET
    started_at = EXCLUDED.started_at, env = EXCLUDED.env, cluster = EXCLUDED.cluster,
    world = EXCLUDED.world, active_devices = EXCLUDED.active_devices, system = EXCLUDED.system, image = EXCLUDED.image,
    model_id = EXCLUDED.model_id, prompt_id = EXCLUDED.prompt_id,
    prompt_tokens = EXCLUDED.prompt_tokens, decode_steps = EXCLUDED.decode_steps,
    ctx = EXCLUDED.ctx, n_batch = EXCLUDED.n_batch, n_predict = EXCLUDED.n_predict,
    temperature = EXCLUDED.temperature, seed = EXCLUDED.seed, chunk_size = EXCLUDED.chunk_size,
    scheduler = EXCLUDED.scheduler, rounds = EXCLUDED.rounds, layer_window = EXCLUDED.layer_window,
    load_ms = EXCLUDED.load_ms, ttft_ms = EXCLUDED.ttft_ms,
    prefill_tok_per_s = EXCLUDED.prefill_tok_per_s, tpot_ms = EXCLUDED.tpot_ms,
    decode_tok_per_s = EXCLUDED.decode_tok_per_s, total_ms = EXCLUDED.total_ms,
    output_sha256 = EXCLUDED.output_sha256, flags = EXCLUDED.flags, raw_key = EXCLUDED.raw_key,
    ingested_at = now();

DELETE FROM run_devices WHERE run_id IN (SELECT run_id FROM stage_runs);
INSERT INTO run_devices SELECT * FROM stage_run_devices;

INSERT INTO rejected_runs AS j (run_id, raw_key, reasons)
SELECT run_id, raw_key, reasons FROM stage_rejected
ON CONFLICT (run_id) DO UPDATE SET reasons = EXCLUDED.reasons, raw_key = EXCLUDED.raw_key;

-- Published results: the repo's CSV is the whole truth, so replace the table
DELETE FROM reference_results;
INSERT INTO reference_results SELECT * FROM stage_references;

INSERT INTO pipeline_runs (runs_seen, runs_loaded, runs_rejected, prompts_loaded)
SELECT (SELECT count(*) FROM stage_runs) + (SELECT count(*) FROM stage_rejected),
       (SELECT count(*) FROM stage_runs),
       (SELECT count(*) FROM stage_rejected),
       (SELECT count(*) FROM stage_prompts);

COMMIT;
