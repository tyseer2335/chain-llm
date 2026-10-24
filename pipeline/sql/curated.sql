-- Curated views: what the report's plots and the chunk-size cost model read.
-- Views, not tables, so they're always current and nothing extra needs backing up.
-- Recreated on every pipeline run (DROP + CREATE lets a view's columns change).
--
-- Runs are only compared with runs of the same configuration: system, model, cluster
-- and layer split ("halda" when Halda chose it, else the fixed split, e.g. "8,8,8,8").
-- Halda can drop devices, so a Halda run and a fixed 4-way run are different setups.

BEGIN;
SET LOCAL client_min_messages = warning;

DROP VIEW IF EXISTS speedup_vs_baseline, correctness_checks, ttft_by_prompt_length,
    run_bottleneck, run_outliers, runs_enriched CASCADE;

-- Runs with their prompt's dataset, a length bucket (the prompt set's nominal length,
-- else the nearest power of two of the measured token count), the layer split, and
-- prefill time per prompt token (comparable across prompts of different lengths).
CREATE VIEW runs_enriched AS
SELECT r.*,
       p.dataset,
       p.task_type,
       coalesce(p.length_bucket,
                (2 ^ round(log(2, r.prompt_tokens::numeric)))::int) AS length_bucket,
       CASE WHEN r.scheduler = 'halda' OR r.layer_window IS NULL THEN r.scheduler
            ELSE array_to_string(r.layer_window, ',') END          AS split,
       r.ttft_ms / r.prompt_tokens                                  AS prefill_ms_per_token
FROM runs r
LEFT JOIN prompts p USING (prompt_id);

-- Runs far from similar runs (same configuration and length bucket) on prefill or
-- decode speed per token: off by more than 3 median absolute deviations AND by more
-- than 10% of the median (so a tight spread doesn't flag normal runs). Kept in the
-- data but left out of the summaries: flex/t3 instances can be throttled mid-run, and
-- a cold start (first run after boot) is slow.
CREATE VIEW run_outliers AS
WITH metrics AS (
    SELECT run_id, system, model_id, cluster, split, length_bucket,
           'prefill_ms_per_token' AS metric, prefill_ms_per_token AS value
    FROM runs_enriched
    UNION ALL
    SELECT run_id, system, model_id, cluster, split, length_bucket, 'tpot_ms', tpot_ms
    FROM runs_enriched WHERE tpot_ms IS NOT NULL
), med AS (
    SELECT system, model_id, cluster, split, length_bucket, metric,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY value) AS median
    FROM metrics GROUP BY 1, 2, 3, 4, 5, 6
), mad AS (
    SELECT m.system, m.model_id, m.cluster, m.split, m.length_bucket, m.metric, d.median,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(m.value - d.median)) AS mad
    FROM metrics m
    JOIN med d USING (system, model_id, cluster, split, length_bucket, metric)
    GROUP BY 1, 2, 3, 4, 5, 6, 7
)
SELECT m.run_id, m.system, m.model_id, m.cluster, m.split, m.length_bucket,
       array_agg(m.metric ORDER BY m.metric)  AS metrics,
       array_agg(round(m.value::numeric, 1) ORDER BY m.metric)  AS values,
       array_agg(round(d.median::numeric, 1) ORDER BY m.metric) AS medians
FROM metrics m
JOIN mad d USING (system, model_id, cluster, split, length_bucket, metric)
WHERE abs(m.value - d.median) > greatest(3 * d.mad, 0.1 * d.median)
GROUP BY 1, 2, 3, 4, 5, 6;

-- Main result table: TTFT vs prompt length per configuration.
CREATE VIEW ttft_by_prompt_length AS
SELECT system, model_id, cluster, split, length_bucket,
       count(*)                                                  AS n_runs,
       round(avg(prompt_tokens))::int                            AS avg_prompt_tokens,
       round(avg(active_devices), 1)                             AS avg_active_devices,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms)      AS median_ttft_ms,
       percentile_cont(0.9) WITHIN GROUP (ORDER BY ttft_ms)      AS p90_ttft_ms,
       stddev_samp(ttft_ms)                                      AS stddev_ttft_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY prefill_ms_per_token) AS median_prefill_ms_per_token,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY tpot_ms)      AS median_tpot_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY prefill_tok_per_s) AS median_prefill_tok_per_s
FROM runs_enriched
WHERE run_id NOT IN (SELECT run_id FROM run_outliers)
GROUP BY 1, 2, 3, 4, 5;

-- Which device most likely holds up each run: the most layers per unit of measured
-- compute (layer window / Q4K GFLOPS). Needs Halda's device table, so only runs
-- where Halda scheduled appear. An estimate until per-device timers exist.
CREATE VIEW run_bottleneck AS
SELECT DISTINCT ON (d.run_id)
       d.run_id, d.rank, d.node_name, d.layer_window, d.cpu_gflops_q4k,
       d.layer_window / nullif(d.cpu_gflops_q4k, 0) AS layers_per_gflop
FROM run_devices d
WHERE d.layer_window > 0 AND d.cpu_gflops_q4k IS NOT NULL
ORDER BY d.run_id, d.layer_window / nullif(d.cpu_gflops_q4k, 0) DESC NULLS LAST;

-- Correctness: at temperature 0, every run of the same model on the same prompt
-- should print the same text, whichever system ran it. distinct_outputs > 1 means
-- something changed the output (a bug, or a near-tie flipping a greedy token).
CREATE VIEW correctness_checks AS
SELECT model_id, prompt_id,
       count(*)                                         AS n_runs,
       count(DISTINCT system)                           AS n_systems,
       count(DISTINCT output_sha256)                    AS distinct_outputs,
       count(DISTINCT output_sha256) = 1                AS outputs_match,
       array_agg(DISTINCT system)                       AS systems
FROM runs
WHERE temperature = 0 AND prompt_id IS NOT NULL AND output_sha256 IS NOT NULL
GROUP BY 1, 2;

-- Speedup of pipelined prefill over stock prima.cpp on the same model, cluster, layer
-- split and prompt. Empty until prima-batched runs exist.
CREATE VIEW speedup_vs_baseline AS
WITH per_prompt AS (
    SELECT system, model_id, cluster, split, prompt_id, chunk_size,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) AS median_ttft_ms,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY tpot_ms) AS median_tpot_ms
    FROM runs_enriched
    WHERE prompt_id IS NOT NULL
      AND run_id NOT IN (SELECT run_id FROM run_outliers)
    GROUP BY 1, 2, 3, 4, 5, 6
)
SELECT b.model_id, b.cluster, b.split, b.prompt_id, p.token_length, n.chunk_size,
       b.median_ttft_ms                          AS baseline_ttft_ms,
       n.median_ttft_ms                          AS batched_ttft_ms,
       b.median_ttft_ms / n.median_ttft_ms       AS ttft_speedup,
       n.median_tpot_ms / b.median_tpot_ms       AS tpot_ratio
FROM per_prompt b
JOIN per_prompt n
  ON n.model_id = b.model_id AND n.cluster = b.cluster AND n.split = b.split
 AND n.prompt_id = b.prompt_id
 AND b.system = 'prima.cpp' AND n.system = 'prima-batched'
JOIN prompts p ON p.prompt_id = b.prompt_id;

COMMIT;
