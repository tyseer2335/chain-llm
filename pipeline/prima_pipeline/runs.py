"""Clean one raw run (runs/<run_id>/ in the results bucket) into table rows.

A raw run folder holds:
  rank0.log   everything rank 0 printed (llama-cli)
  meta.json   what `./penv run` / `./penv bench` knew about the run (see README)
  meta.txt    older runs only: image=... and model=...

build() returns a Run with rows for the models, runs and run_devices tables, or with
the reasons it was rejected.

What build() promises
---------------------
build() never raises, whatever the folder holds. ingest.py calls it once per run folder,
and the nightly pipeline on prod reads every run in the bucket, so one exception would
stop every run from loading. Rows build() accepts are ones Postgres can store: load.sql
copies all the CSVs in one transaction, so a single value that doesn't fit its column
(chunk_size "abc", a node with cpus "two") would roll back the whole load.

So each value in meta.json ends up one of three ways:

  rejected  the run can't be read without it, or the file is corrupt: meta.json that
            isn't an object, a model, system or prompt_id that isn't text, a cluster
            that isn't a list of nodes, or a fixed layer_window that prima.cpp itself
            would refuse. The run goes to rejected_runs with the reason.
  null      a descriptive value of the wrong type or too big for its column (image,
            chunk_size, a node's name or limits): the run is kept, the value becomes
            null, and the run is flagged bad_meta_value.
  kept      everything else, unchanged.

rank0.log is printed by our own C++ code, but a crashed, cut-off or hand-edited log can
hold anything, so the same promise covers it. A malformed number ("1.2.3") reads as
missing. A number the run is stored with that doesn't fit its column (a 12-digit token
count, an infinite time), or a ring of more than 32 devices, rejects the run. A device
measurement that doesn't fit becomes null. NUL characters are dropped, since Postgres
text and jsonb can't hold them, and parse_log skips stage lines that are cut short or
hold impossible values.

Edge cases and their tests
--------------------------
Each case below has a test in tests/test_runs_depth.py, chosen for one of three reasons:
(B) a bug this pipeline really had, so it stays fixed; (C) a failure that would stop
the nightly ingest or roll back the load; (R) a real configuration from our cluster
runs that has to come out right. Tests marked + check correct input, - check bad input.

  Edge case                                             Test                                          Why
  Halda drops a middle rank and solves again;           test_halda_drop_maps_final_allocation_to_ranks  B (#13) +
    its device indexes are renumbered
  pipelined run: system prima-batched, chunk size,      test_pipelined_and_sequential_runs_compare      B (#30) +
    same fingerprint as its sequential twin
  rounds for the report's layer splits (1, 2, 3, 4)     test_rounds_for_real_layer_splits               B (#31), R +
  cold_cache only for COLD=1, not the string "false"    test_cold_cache_flag_needs_true                 B (#31) +-
  good run's rows fit the database schema               test_good_runs_fit_the_schema                   R +
  started_at with a UTC offset, or with none            test_start_time_offsets_and_naive_times         R +
  more devices in the log than in meta's cluster        test_cluster_shorter_than_the_ring              R +
  layer_window as LAYER_WINDOW= writes it, or a list    test_layer_window_forms_prima_accepts           R +
  meta.json is null, a list, a string, a number         test_meta_json_that_is_not_an_object            C -
  meta.json nested thousands deep                       test_deeply_nested_meta_json                    C -
  model, system or prompt_id that isn't text            test_identity_fields_must_be_text               C -
  layer_window typos: "8 8 8 8", "8,x,8", 0, -4, 8.5,   test_layer_window_prima_would_refuse            C -
    true, 33 entries
  cluster that isn't a list of node objects             test_cluster_that_is_not_a_list_of_nodes        C -
  run id with an impossible date and no started_at      test_impossible_run_id_date                     C -
  wrong-typed or oversized descriptive values           test_bad_descriptive_values_become_null         C -
  numbers written as text ("128", " 400 ")              test_numbers_written_as_text_are_kept           R +
  stage timing line cut short at a key boundary         test_cut_off_stage_line_is_skipped              C -
  NUL bytes and invalid UTF-8 in rank0.log              test_log_with_nul_and_invalid_utf8              C -
  malformed numbers in rank0.log: "1.2.3 ms",           test_malformed_log_numbers                      C -
    "1..5", "temp = 0.8.1", a 400-digit model size
  log numbers too big for their columns: a 12-digit     test_log_numbers_too_big_for_their_columns      C -
    token count, n_layer, temp = 1e50, a Halda window
  a ring of more than 32 devices (rank=0/1000)          test_more_devices_than_prima_supports           C -
  device table: a "Rank" header with no number, NaN,    test_device_table_oddities_become_null          C -
    inf and oversized measurements
  every meta.json key x every bad value                 test_no_meta_value_breaks_build_or_load         C -
  every node field x every bad value                    test_no_node_value_breaks_build_or_load         C -
  every number in rank0.log x every bad value           test_no_log_number_breaks_build_or_load         C -
  a broken run among good ones                          test_one_broken_run_does_not_stop_ingest        C -
  build() raising anyway (a future bug)                 test_ingest_survives_an_exception_in_build      C -
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath

from . import parse_log, stages

STAMP = re.compile(r"^(\d{8}T\d{6}Z)")

INT_MAX = 2**31 - 1  # Postgres integer
# prima.cpp keeps one layer window per device in a 32-entry array (common/common.h), and
# --layer-window takes at most 32 values (common/arg.cpp)
MAX_WINDOWS = 32
# Largest magnitude each column type in sql/schema.sql holds (real is 4-byte float)
COLUMN_MAX = {"integer": 2**31, "bigint": 2**63, "real": 3.4e38, "double": 1.7e308,
              "numeric(10, 3)": 10**7}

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
    """meta.json, else the older meta.txt (key=value lines), else {}.

    Raises ValueError for a meta.json that isn't JSON or isn't an object (`null` and
    `[]` are valid JSON, and the rest of build() reads it as a dict).
    """
    if (folder / "meta.json").is_file():
        meta = json.loads((folder / "meta.json").read_text())
        if not isinstance(meta, dict):  # test: test_meta_json_that_is_not_an_object
            raise ValueError("meta.json is not a JSON object")
        return meta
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
    # Postgres text and jsonb can't hold NUL, which a crashing process can leave in its
    # output (test: test_log_with_nul_and_invalid_utf8)
    text = raw.decode("utf-8", errors="replace").replace("\x00", "")
    log = parse_log.parse(text)

    try:
        meta = read_meta(folder)
    except (ValueError, OSError, RecursionError) as e:  # test: test_deeply_nested_meta_json
        meta = {}
        out.reasons.append(f"unreadable meta: {e}")

    # --- validate ------------------------------------------------------------
    started_at = parse_time(meta.get("started_at")) or stamp_time(run_id)
    if started_at is None:  # test: test_impossible_run_id_date
        out.reasons.append("no start time (meta.json started_at or a <UTC stamp> run id)")
    model_id = model_id_of(as_text(meta.get("model")) or "")
    if not model_id:  # also a model that isn't text (test: test_identity_fields_must_be_text)
        out.reasons.append("no model in meta")
    # system decides baseline vs pipelined in speedup_vs_baseline, so don't guess it
    if meta.get("system") is not None and as_text(meta.get("system")) is None:
        out.reasons.append("system in meta is not text")
    if log["model"] is None:
        out.reasons.append("model metadata missing from log (model failed to load?)")
    if log["prefill_ms"] is None or log["prompt_tokens"] is None:
        out.reasons.append("no prefill timing in log (run crashed, was killed, or never started)")
    elif log["prefill_ms"] <= 0 or log["prompt_tokens"] <= 0:
        out.reasons.append("non-positive prefill timing")
    if log["decode_ms"] is None:
        out.reasons.append("no decode timing in log")
    prompt_id = meta.get("prompt_id") or None
    if prompt_id is not None and as_text(prompt_id) is None:
        out.reasons.append("prompt_id in meta is not text")  # a list would also be unhashable
    elif prompt_id and prompt_id not in known_prompts:
        out.reasons.append(f"prompt_id {prompt_id} is not in any prompt manifest")
    # a missing cluster is an older node (flagged below); a malformed one is a corrupt file
    cluster_nodes = meta.get("cluster") or []
    if not isinstance(cluster_nodes, list) or not all(isinstance(n, dict) for n in cluster_nodes):
        out.reasons.append("cluster in meta is not a list of nodes")  # test: test_cluster_that_is_not_a_list_of_nodes
    # meta's layer_window only counts when Halda didn't choose the split
    meta_window = None
    if not log["halda"]:
        try:
            meta_window = parse_window(meta.get("layer_window"))
        except ValueError:  # test: test_layer_window_prima_would_refuse
            shown = repr(meta.get("layer_window"))[:80]  # repr escapes NUL and lone surrogates
            out.reasons.append(f"layer_window in meta is not a list of positive layer counts: {shown}")
    # numbers from the log the run is stored with (test: test_log_numbers_too_big_for_their_columns)
    too_big = dict.fromkeys(name for name, value, kind in log_numbers(log) if not fits(value, kind))
    if too_big:
        out.reasons.append("number out of range in rank0.log: " + ", ".join(too_big))
    if out.reasons:
        return out

    # --- transform -----------------------------------------------------------
    dropped = []  # meta values that were given but can't be stored (flag bad_meta_value)

    def keep(name, value, cleaned):
        """`cleaned`, noting `name` if `value` was given but couldn't be used."""
        if value not in (None, "") and cleaned is None:
            dropped.append(name)
        return cleaned

    halda = log["halda"]
    world = max(len(cluster_nodes), len(log["devices"]), len(halda), log["world"] or 1)
    if world > MAX_WINDOWS:  # also keeps a corrupt "rank=0/99999" from making 99999 rows
        out.reasons.append(f"{world} devices: more than prima.cpp can run ({MAX_WINDOWS})")
        return out  # test: test_more_devices_than_prima_supports
    layer_window = [halda.get(r, (0, 0))[0] for r in range(world)] if halda else meta_window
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
    # page cache emptied before the run (COLD=1); run-prompt.sh writes a JSON boolean, and
    # the string "false" is truthy (test: test_cold_cache_flag_needs_true)
    if meta.get("cold_cache") is True:
        flags.append("cold_cache")

    # per-device prompt totals from the stage timing records (PRIMA_STAGE_TIMING=1)
    stage_summary = stages.summarize(text, log)
    stage_devices = stage_summary["devices"] if stage_summary else {}

    out.model = {"model_id": model_id, **log["model"]}
    decode_steps = log["decode_steps"] or 0
    out.run = {
        "run_id": run_id,
        "started_at": started_at.isoformat(),
        "env": keep("env", meta.get("env"), as_text(meta.get("env"))) or env_default,
        "cluster": keep("profile", meta.get("profile"), as_text(meta.get("profile")))
                   or cluster_label(cluster_nodes, world),
        "world": world,
        "active_devices": active,
        "system": meta.get("system") or "prima.cpp",
        "image": keep("image", meta.get("image"), as_text(meta.get("image"))),
        "model_id": model_id,
        "prompt_id": prompt_id,
        "prompt_tokens": log["prompt_tokens"],
        "decode_steps": decode_steps,
        "ctx": log["ctx"],
        "n_batch": log["n_batch"],
        "n_predict": log["n_predict"],
        "temperature": log["temperature"],
        "seed": log["seed"],
        "chunk_size": keep("chunk_size", meta.get("chunk_size"), number(meta.get("chunk_size"), int, INT_MAX)),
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
        where = f"cluster[{rank}]."
        # column types and ranges from sql/schema.sql (test: test_bad_descriptive_values_become_null)
        row = {
            "run_id": run_id,
            "rank": rank,
            "node_name": keep(where + "name", node.get("name"), as_text(node.get("name"))),
            "instance_type": keep(where + "instance", node.get("instance"), as_text(node.get("instance"))),
            "ram_limit_gb": keep(where + "ram_limit", node.get("ram_limit"), size_gb(node.get("ram_limit"))),
            "cpu_limit": keep(where + "cpus", node.get("cpus"), number(node.get("cpus"), float, 10**4)),
            "disk_limit_mbps": keep(where + "disk_mbps", node.get("disk_mbps"),
                                    number(node.get("disk_mbps"), int, INT_MAX)),
            "net_delay_ms": keep(where + "net_delay_ms", node.get("net_delay_ms"),
                                 number(node.get("net_delay_ms"), float, 10**6)),
            "net_limit_mbit": keep(where + "net_mbit", node.get("net_mbit"), number(node.get("net_mbit"), int, INT_MAX)),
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
        # a sum over the device's records: a corrupt log could push it past bigint
        row["prefill_majflt"] = st.get("majflt") if fits(st.get("majflt"), "bigint") else None
        out.devices.append(row)
    if dropped:
        flags.append("bad_meta_value")  # the same list as out.run["flags"]
    return out


def model_id_of(path):
    """/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf -> Meta-Llama-3.1-8B-Instruct-Q4_K_M"""
    name = PurePosixPath(path.strip()).name
    return name[:-5] if name.endswith(".gguf") else name


def cluster_label(nodes, world):
    if nodes:
        return "+".join(as_text(n.get("name", "?")) or "?" for n in nodes)
    return f"unknown-{world}"


def parse_window(value):
    """A fixed layer split from meta.json, as prima.cpp's --layer-window takes it:
    "8,8,8,8" (what LAYER_WINDOW= records) or [8, 8, 8, 8] -> [8, 8, 8, 8]. None if absent.

    Raises ValueError for what prima.cpp itself refuses (common/arg.cpp): an entry that
    isn't a positive integer, or more than 32 entries. "8 8 8 8" is refused too, although
    prima.cpp reads it as [8] (std::stoi stops at the space), because the split that ran
    is then not the one meta.json describes. Test: test_layer_window_prima_would_refuse.
    """
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        items = [v.strip() for v in value.split(",") if v.strip()]
    elif isinstance(value, list):
        items = value
    else:
        raise ValueError(f"not a list of layer counts: {value!r}")
    window = [layer_count(v) for v in items]
    if not window or len(window) > MAX_WINDOWS or None in window:
        raise ValueError(f"not a list of layer counts: {value!r}")
    return window


def layer_count(value):
    """A positive integer from an int or a string of digits, else None.

    True is an int in Python and "8.5" passes int(float(...)), so both are checked for.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        n = int(value)
    else:
        return None
    return n if 0 < n <= INT_MAX else None


def size_gb(value):
    """Docker memory sizes from the profile: 6g, 1536m, 768m -> GB (base 1024).

    None if it isn't one ("1.2.3g", "lots") or doesn't fit numeric(8, 2).
    """
    if value is None:
        return None
    m = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)\s*([kmgt]?)b?\s*", str(value).lower())
    if not m:
        return None
    scale = {"": 1 / 1024**3, "k": 1 / 1024**2, "m": 1 / 1024, "g": 1, "t": 1024}[m[2]]
    gb = round(float(m[1]) * scale, 3)
    return gb if round(gb, 2) < 10**6 else None


def number(value, kind, below):
    """A count or limit from meta.json for a column of type `kind` (int or float) whose
    values stay under `below`, or None if it isn't one: not a number (True, "two", []),
    negative, NaN or infinite, too big for the column, or a fraction where an int goes.
    Values that are already numbers come back unchanged, so the CSVs don't change.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        n = float(value)
    except (ValueError, OverflowError):  # OverflowError: an int too big for a float
        return None
    if not math.isfinite(n) or n < 0 or round(n, 2) >= below:
        return None
    if kind is int:
        if not n.is_integer():
            return None
        return value if isinstance(value, int) else int(n)
    return value if isinstance(value, (int, float)) else n


def as_text(value):
    """`value` if it is a string Postgres can store (UTF-8, no NUL), else None.

    JSON can carry both "\\u0000" and lone surrogates ("\\ud800"); the first fails COPY,
    the second fails writing the CSV.
    """
    if not isinstance(value, str) or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def convert(value, kind):
    """A measurement from Halda's device table as `kind`, or None if it is missing, not a
    number, NaN or infinite, or too big for an integer column (C printf prints "nan" and
    "inf"). Test: test_device_table_oddities_become_null."""
    if value is None or value == "":
        return None
    try:
        v = kind(value)
    except ValueError:
        return None
    if kind is int:
        return v if abs(v) <= INT_MAX else None
    if kind is float:
        return v if math.isfinite(v) else None
    return v  # str: the device name


def log_numbers(log):
    """(column, value, column type) for each number from the log that build() stores."""
    model = log["model"] or {}
    yield from [
        ("prompt_tokens", log["prompt_tokens"], "integer"), ("decode_steps", log["decode_steps"], "integer"),
        ("ctx", log["ctx"], "integer"), ("n_batch", log["n_batch"], "integer"),
        ("n_predict", log["n_predict"], "integer"), ("seed", log["seed"], "bigint"),
        ("rounds", log["rounds"], "integer"), ("world", log["world"], "integer"),
        ("temperature", log["temperature"], "real"), ("load_ms", log["load_ms"], "double"),
        ("ttft_ms", log["prefill_ms"], "double"), ("decode_ms", log["decode_ms"], "double"),
        ("total_ms", log["total_ms"], "double"), ("num_layers", model.get("num_layers"), "integer"),
        ("hidden_dim", model.get("hidden_dim"), "integer"), ("param_count", model.get("param_count"), "bigint"),
        ("size_gib", model.get("size_gib"), "numeric(10, 3)"),
    ]
    for window, gpu in log["halda"].values():
        yield ("layer_window", window, "integer")
        yield ("gpu_layers", gpu, "integer")


def fits(value, kind):
    """Does `value` fit a column of type `kind`? None (null) always does."""
    if value is None:
        return True
    if isinstance(value, float) and not math.isfinite(value):  # "9" * 400 parses as inf
        return False
    return abs(value) < COLUMN_MAX[kind]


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
    try:
        t = datetime.strptime(m[1], "%Y%m%dT%H%M%SZ")
    except ValueError:  # the right shape but no such date (test: test_impossible_run_id_date)
        return None
    return t.replace(tzinfo=timezone.utc)
