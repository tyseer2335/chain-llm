-- Curated views: what the report's plots and the chunk-size cost model read.
-- Views, not tables, so they're always current and nothing extra needs backing up.
-- Recreated on every pipeline run (DROP + CREATE lets a view's columns change).

BEGIN;
SET LOCAL client_min_messages = warning;

DROP VIEW IF EXISTS speedup_vs_baseline, correctness_checks, ttft_by_prompt_length,
    run_bottleneck, run_outliers, runs_enriched CASCADE;

-- Runs with their prompt's dataset and a length bucket (the prompt set's nominal
-- length, else the nearest power of two of the measured token count).
CREATE VIEW runs_enriched AS
SELECT r.*,
       p.dataset,
       p.task_type,
       coalesce(p.length_bucket,
                (2 ^ round(log(2, r.prompt_tokens::numeric)))::int) AS length_bucket
FROM runs r
LEFT JOIN prompts p USING (prompt_id);

-- Runs whose TTFT is far from similar runs (same system, model, cluster, length):
-- more than 3 median absolute deviations from the median. Kept in the data but
-- flagged, since flex/t3 instances can be throttled mid-run.
CREATE VIEW run_outliers AS
WITH med AS (
    SELECT system, model_id, cluster, length_bucket,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) AS median_ttft
    FROM runs_enriched
    GROUP BY 1, 2, 3, 4
), mad AS (
    SELECT e.system, e.model_id, e.cluster, e.length_bucket, m.median_ttft,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(e.ttft_ms - m.median_ttft)) AS mad
    FROM runs_enriched e
    JOIN med m USING (system, model_id, cluster, length_bucket)
    GROUP BY 1, 2, 3, 4, 5
)
SELECT e.run_id, e.system, e.model_id, e.cluster, e.length_bucket, e.ttft_ms,
       d.median_ttft, d.mad
FROM runs_enriched e
JOIN mad d USING (system, model_id, cluster, length_bucket)
WHERE d.mad > 0 AND abs(e.ttft_ms - d.median_ttft) > 3 * d.mad;

-- Main result table: TTFT vs prompt length per system, model and cluster.
CREATE VIEW ttft_by_prompt_length AS
SELECT system, model_id, cluster, length_bucket,
       count(*)                                                  AS n_runs,
       round(avg(prompt_tokens))::int                            AS avg_prompt_tokens,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms)      AS median_ttft_ms,
       percentile_cont(0.9) WITHIN GROUP (ORDER BY ttft_ms)      AS p90_ttft_ms,
       stddev_samp(ttft_ms)                                      AS stddev_ttft_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY tpot_ms)      AS median_tpot_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY prefill_tok_per_s) AS median_prefill_tok_per_s
FROM runs_enriched
WHERE run_id NOT IN (SELECT run_id FROM run_outliers)
GROUP BY 1, 2, 3, 4;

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

-- Speedup of pipelined prefill over stock prima.cpp on the same model, cluster and
-- prompt. Empty until prima-batched runs exist.
CREATE VIEW speedup_vs_baseline AS
WITH per_prompt AS (
    SELECT system, model_id, cluster, prompt_id, chunk_size,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) AS median_ttft_ms,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY tpot_ms) AS median_tpot_ms
    FROM runs
    WHERE prompt_id IS NOT NULL
      AND run_id NOT IN (SELECT run_id FROM run_outliers)
    GROUP BY 1, 2, 3, 4, 5
)
SELECT b.model_id, b.cluster, b.prompt_id, p.token_length, n.chunk_size,
       b.median_ttft_ms                          AS baseline_ttft_ms,
       n.median_ttft_ms                          AS batched_ttft_ms,
       b.median_ttft_ms / n.median_ttft_ms       AS ttft_speedup,
       n.median_tpot_ms / b.median_tpot_ms       AS tpot_ratio
FROM per_prompt b
JOIN per_prompt n
  ON n.model_id = b.model_id AND n.cluster = b.cluster AND n.prompt_id = b.prompt_id
 AND b.system = 'prima.cpp' AND n.system = 'prima-batched'
JOIN prompts p ON p.prompt_id = b.prompt_id;

COMMIT;
