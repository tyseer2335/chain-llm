"""Clean one raw run (runs/<run_id>/ in the results bucket) into table rows.

A raw run folder holds:
  rank0.log   everything rank 0 printed (llama-cli)
  meta.json   what `./penv run` / `./penv bench` knew about the run (see README)
  meta.txt    older runs only: image=... and model=...

build() returns a Run with rows for the models, runs and run_devices tables, or with
the reasons it was rejected.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath

from . import parse_log, stages

STAMP = re.compile(r"^(\d{8}T\d{6}Z)")

# Halda's device-table rows we keep as columns (the full table goes in run_devices.profile)
DEVICE_COLUMNS = {
    "device_name": ("Device Name", str),
    "cpu_cores": ("Number of CPU cores", int),
    "cpu_gflops_f32": ("CPU flops (F32xF32, GFLOPS)", float),
    "cpu_gflops_q4k": ("CPU flops (Q4K x F32, GFLOPS)", float),
    "mem_total_gib": ("Physical Mem Total (GiB)", float),
    "mem_avail_gib": ("Physical Mem Available (GiB)", float),
    "ram_read_gbps": ("CPU RAM Read BW (GB/s)", float),
    "disk_read_seq_gbps": ("Disk Read Seq Speed (GB/s)", float),
    "disk_read_rnd_gbps": ("Disk Read Rnd Speed (GB/s)", float),
}


@dataclass
class Run:
    run_id: str
    raw_key: str
    log_sha256: str = ""
    model: dict | None = None
    run: dict | None = None
    devices: list = field(default_factory=list)
    reasons: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.reasons


def read_meta(folder):
    """meta.json, else the older meta.txt (key=value lines), else {}."""
    if (folder / "meta.json").is_file():
        return json.loads((folder / "meta.json").read_text())
    if (folder / "meta.txt").is_file():
        lines = (folder / "meta.txt").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line) | {"legacy": True}
    return {}


def build(folder, env_default, known_prompts):
    """Clean the run in `folder` (a local copy of runs/<run_id>/)."""
    run_id = folder.name
    out = Run(run_id=run_id, raw_key=f"runs/{run_id}/")
    log_path = folder / "rank0.log"
    if not log_path.is_file():
        out.reasons.append("no rank0.log")
        return out
    raw = log_path.read_bytes()
    out.log_sha256 = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8", errors="replace")
    log = parse_log.parse(text)

    try:
        meta = read_meta(folder)
    except (ValueError, OSError) as e:
        meta = {}
        out.reasons.append(f"unreadable meta: {e}")

    # --- validate ------------------------------------------------------------
    started_at = parse_time(meta.get("started_at")) or stamp_time(run_id)
    if started_at is None:
        out.reasons.append("no start time (meta.json started_at or a <UTC stamp> run id)")
    model_id = model_id_of(meta.get("model") or "")
    if not model_id:
        out.reasons.append("no model in meta")
    if log["model"] is None:
        out.reasons.append("model metadata missing from log (model failed to load?)")
    if log["prefill_ms"] is None or log["prompt_tokens"] is None:
        out.reasons.append("no prefill timing in log (run crashed, was killed, or never started)")
    elif log["prefill_ms"] <= 0 or log["prompt_tokens"] <= 0:
        out.reasons.append("non-positive prefill timing")
    if log["decode_ms"] is None:
        out.reasons.append("no decode timing in log")
    prompt_id = meta.get("prompt_id") or None
    if prompt_id and prompt_id not in known_prompts:
        out.reasons.append(f"prompt_id {prompt_id} is not in any prompt manifest")
    if out.reasons:
        return out

    # --- transform -----------------------------------------------------------
    cluster_nodes = meta.get("cluster") or []
    halda = log["halda"]
    world = max(len(cluster_nodes), len(log["devices"]), len(halda), log["world"] or 1)
    layer_window = [halda.get(r, (0, 0))[0] for r in range(world)] if halda else parse_window(meta.get("layer_window"))
    active = sum(1 for w in layer_window if w > 0) if layer_window else world
    scheduler = "halda" if halda else "fixed"
    # Halda prints its rounds; with a fixed split it is layers / window total, rounded up
    rounds = log["rounds"]
    n_layer = (log["model"] or {}).get("num_layers")
    if rounds is None and layer_window and sum(layer_window) > 0 and n_layer:
        rounds = -(-n_layer // sum(layer_window))

    flags = []
    if meta.get("legacy"):
        flags.append("legacy_meta")
    if scheduler == "fixed":
        flags.append("fixed_layer_window")
    if not prompt_id:
        flags.append("ad_hoc_prompt")
    if log["temperature"] is None or log["temperature"] > 0:
        flags.append("sampled_output")  # output can differ between runs; skip correctness checks
    if halda and any(w == 0 for w, _ in halda.values()):
        flags.append("device_dropped")
    if not cluster_nodes:
        flags.append("no_cluster_config")
    if meta.get("cold_cache"):
        flags.append("cold_cache")  # page cache emptied before the run (COLD=1)

    # per-device prompt totals from the stage timing records (PRIMA_STAGE_TIMING=1)
    stage_summary = stages.summarize(text, log)
    stage_devices = stage_summary["devices"] if stage_summary else {}

    out.model = {"model_id": model_id, **log["model"]}
    decode_steps = log["decode_steps"] or 0
    out.run = {
        "run_id": run_id,
        "started_at": started_at.isoformat(),
        "env": meta.get("env") or env_default,
        "cluster": meta.get("profile") or cluster_label(cluster_nodes, world),
        "world": world,
        "active_devices": active,
        "system": meta.get("system") or "prima.cpp",
        "image": meta.get("image"),
        "model_id": model_id,
        "prompt_id": prompt_id,
        "prompt_tokens": log["prompt_tokens"],
        "decode_steps": decode_steps,
        "ctx": log["ctx"],
        "n_batch": log["n_batch"],
        "n_predict": log["n_predict"],
        "temperature": log["temperature"],
        "seed": log["seed"],
        "chunk_size": meta.get("chunk_size"),
        "scheduler": scheduler,
        "rounds": rounds,
        "layer_window": layer_window,
        "load_ms": log["load_ms"],
        "ttft_ms": log["prefill_ms"],
        "prefill_tok_per_s": 1e3 * log["prompt_tokens"] / log["prefill_ms"],
        "tpot_ms": log["decode_ms"] / decode_steps if decode_steps else None,
        "decode_tok_per_s": 1e3 * decode_steps / log["decode_ms"] if log["decode_ms"] else None,
        "total_ms": log["total_ms"],
        "output_sha256": log["output_sha256"],
        "flags": flags,
        "raw_key": out.raw_key,
    }

    for rank in range(world):
        node = cluster_nodes[rank] if rank < len(cluster_nodes) else {}
        props = log["devices"].get(rank, {})
        window, gpu = halda.get(rank, (None, None))
        if window is None and layer_window and rank < len(layer_window):
            window = layer_window[rank]
        row = {
            "run_id": run_id,
            "rank": rank,
            "node_name": node.get("name"),
            "instance_type": node.get("instance"),
            "ram_limit_gb": size_gb(node.get("ram_limit")),
            "cpu_limit": node.get("cpus"),
            "disk_limit_mbps": node.get("disk_mbps"),
            "net_delay_ms": node.get("net_delay_ms"),
            "net_limit_mbit": node.get("net_mbit"),
        }
        for column, (label, kind) in DEVICE_COLUMNS.items():
            row[column] = convert(props.get(label), kind)
        row["layer_window"] = window
        row["gpu_layers"] = gpu
        row["profile"] = props or None
        st = stage_devices.get(rank, {})
        row["prefill_compute_ms"] = st.get("compute_ms")
        row["prefill_wait_ms"] = st.get("wait_ms")
        row["prefill_prefetch_ms"] = st.get("post_ms")
        row["prefill_disk_read_mb"] = st.get("disk_mb")
        row["prefill_majflt"] = st.get("majflt")
        out.devices.append(row)
    return out


def model_id_of(path):
    """/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf -> Meta-Llama-3.1-8B-Instruct-Q4_K_M"""
    name = PurePosixPath(path.strip()).name
    return name[:-5] if name.endswith(".gguf") else name


def cluster_label(nodes, world):
    if nodes:
        return "+".join(n.get("name", "?") for n in nodes)
    return f"unknown-{world}"


def parse_window(value):
    if not value:
        return None
    if isinstance(value, list):
        return [int(v) for v in value]
    return [int(v) for v in str(value).split(",") if v.strip()]


def size_gb(value):
    """Docker memory sizes from the profile: 6g, 1536m, 768m -> GB (base 1024)."""
    if value is None:
        return None
    m = re.fullmatch(r"\s*([\d.]+)\s*([kmgt]?)b?\s*", str(value).lower())
    if not m:
        return None
    scale = {"": 1 / 1024**3, "k": 1 / 1024**2, "m": 1 / 1024, "g": 1, "t": 1024}[m[2]]
    return round(float(m[1]) * scale, 3)


def convert(value, kind):
    if value is None or value == "":
        return None
    try:
        return kind(value)
    except ValueError:
        return None


def parse_time(value):
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def stamp_time(run_id):
    m = STAMP.match(run_id)
    if not m:
        return None
    return datetime.strptime(m[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
