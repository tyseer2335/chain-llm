"""Ingest: a local copy of the raw zone -> one CSV per table, ready for sql/load.sql.

    raw/runs/<run_id>/{rank0.log, meta.json}
    raw/prompts/<dataset>/<version>/manifest.jsonl
        -> out/{models,prompts,runs,run_devices,rejected_runs}.csv + out/summary.json

Columns are written in the order sql/load.sql copies them (it checks the header).
None becomes an unquoted empty field, which COPY reads as NULL.
"""

import csv
import json
from pathlib import Path

from . import runs as run_rows

COLUMNS = {
    "models": [
        "model_id", "name", "arch", "size_class", "quantization", "param_count",
        "num_layers", "hidden_dim", "size_gib",
    ],
    "prompts": [
        "prompt_id", "dataset", "dataset_version", "task_type", "num_turns",
        "token_length", "length_bucket", "truncated", "s3_key", "text_sha256",
    ],
    "runs": [
        "run_id", "started_at", "env", "cluster", "world", "active_devices", "system", "image", "model_id",
        "prompt_id", "prompt_tokens", "decode_steps", "ctx", "n_batch", "n_predict",
        "temperature", "seed", "chunk_size", "scheduler", "rounds", "layer_window",
        "load_ms", "ttft_ms", "prefill_tok_per_s", "tpot_ms", "decode_tok_per_s",
        "total_ms", "output_sha256", "flags", "raw_key",
    ],
    "run_devices": [
        "run_id", "rank", "node_name", "instance_type", "ram_limit_gb", "cpu_limit",
        "disk_limit_mbps", "net_delay_ms", "net_limit_mbit", "device_name", "cpu_cores",
        "cpu_gflops_f32", "cpu_gflops_q4k", "mem_total_gib", "mem_avail_gib",
        "ram_read_gbps", "disk_read_seq_gbps", "disk_read_rnd_gbps", "layer_window",
        "gpu_layers", "profile", "prefill_compute_ms", "prefill_wait_ms",
        "prefill_prefetch_ms", "prefill_disk_read_mb", "prefill_majflt",
    ],
    "rejected_runs": ["run_id", "raw_key", "reasons"],
    "reference_results": [
        "source", "system", "model", "hardware", "prompt_tokens", "ttft_ms", "tpot_ms", "note",
    ],
}

# Hand-entered numbers from papers and release notes, kept in the repo (they never change)
REFERENCE = Path(__file__).parent.parent / "reference" / "published_results.csv"

PROMPT_REQUIRED = ("prompt_id", "dataset", "dataset_version", "token_length", "length_bucket", "s3_key", "text_sha256")


def ingest(raw, out, env):
    raw, out = Path(raw), Path(out)
    out.mkdir(parents=True, exist_ok=True)

    prompts, prompt_problems = load_prompts(raw / "prompts")

    models, run_list, devices, rejected = {}, [], [], []
    seen_logs = {}
    folders = sorted(p for p in (raw / "runs").glob("*") if p.is_dir()) if (raw / "runs").is_dir() else []
    for folder in folders:
        try:
            r = run_rows.build(folder, env, prompts)
        except Exception as e:
            # build() handles every input it knows of (runs.py, "What build() promises").
            # Should a future bug make it raise anyway, lose that one run, with the error
            # as its reason, rather than every run in the bucket. repr escapes characters
            # the CSV can't hold. Test: test_ingest_survives_an_exception_in_build.
            r = run_rows.Run(run_id=folder.name, raw_key=f"runs/{folder.name}/",
                             reasons=[f"pipeline error: {e!r}"[:300]])
        # Dedupe: the same log uploaded twice (e.g. copied between run folders)
        if r.log_sha256 and r.log_sha256 in seen_logs:
            r.reasons = [f"duplicate of run {seen_logs[r.log_sha256]} (identical rank0.log)"]
        elif r.log_sha256:
            seen_logs[r.log_sha256] = r.run_id
        if not r.ok:
            rejected.append({"run_id": r.run_id, "raw_key": r.raw_key, "reasons": r.reasons})
            continue
        models[r.model["model_id"]] = r.model
        run_list.append(r.run)
        devices.extend(r.devices)

    write(out / "models.csv", "models", models.values())
    write(out / "prompts.csv", "prompts", prompts.values())
    write(out / "runs.csv", "runs", run_list)
    write(out / "run_devices.csv", "run_devices", devices)
    write(out / "rejected_runs.csv", "rejected_runs", rejected)
    references, reference_problems = load_references(REFERENCE)
    write(out / "reference_results.csv", "reference_results", references)

    summary = {
        "runs_seen": len(folders),
        "runs_loaded": len(run_list),
        "runs_rejected": len(rejected),
        "prompts_loaded": len(prompts),
        "prompt_problems": prompt_problems + reference_problems,
        "rejected": {r["run_id"]: r["reasons"] for r in rejected},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def load_prompts(root):
    """Every prompt in prompts/<dataset>/<version>/manifest.jsonl; bad lines are reported."""
    prompts, problems = {}, []
    for manifest in sorted(root.glob("*/*/manifest.jsonl")) if root.is_dir() else []:
        for n, line in enumerate(manifest.read_text().splitlines(), 1):
            if not line.strip():
                continue
            where = f"{manifest.relative_to(root)}:{n}"
            try:
                p = json.loads(line)
            except ValueError:
                problems.append(f"{where}: not JSON")
                continue
            missing = [k for k in PROMPT_REQUIRED if p.get(k) in (None, "")]
            if missing:
                problems.append(f"{where}: missing {', '.join(missing)}")
                continue
            if not isinstance(p["token_length"], int) or p["token_length"] <= 0:
                problems.append(f"{where}: token_length must be a positive integer")
                continue
            if p["prompt_id"] in prompts:
                problems.append(f"{where}: duplicate prompt_id {p['prompt_id']}")
                continue
            prompts[p["prompt_id"]] = p
    return prompts, problems


def load_references(path):
    """Published results; rows missing a key column or with non-numeric timings are reported."""
    rows, problems = [], []
    if not path.is_file():
        return rows, problems
    with path.open(newline="") as f:
        for n, row in enumerate(csv.DictReader(f), 2):
            row = {k: (v.strip() or None) if isinstance(v, str) else None for k, v in row.items()}
            if not all(row.get(k) for k in ("source", "system", "model", "hardware")):
                problems.append(f"{path.name}:{n}: source, system, model and hardware are required")
                continue
            try:
                for k in ("prompt_tokens", "ttft_ms", "tpot_ms"):
                    if row.get(k) is not None:
                        float(row[k])
            except ValueError:
                problems.append(f"{path.name}:{n}: prompt_tokens, ttft_ms and tpot_ms must be numbers")
                continue
            rows.append(row)
    return rows, problems


def write(path, table, rows):
    columns = COLUMNS[table]
    with path.open("w", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_NOTNULL)
        w.writerow(columns)
        for row in rows:
            w.writerow([cell(row.get(c)) for c in columns])


def cell(value):
    """Python value -> the text Postgres COPY expects."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, list):
        return "{" + ",".join(array_item(v) for v in value) + "}"
    return value


def array_item(value):
    if isinstance(value, (int, float)):
        return str(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'
