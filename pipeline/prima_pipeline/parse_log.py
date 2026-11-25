"""Parse rank 0's log (llama-cli on the ring's master) into a plain dict.

Every pattern below matches a print statement in the C++ code; the source location is
noted next to each, so a change there points straight to the parser line to update.
Missing sections come back as None (or empty) rather than raising: deciding whether a
run is usable is clean.py's job.
"""

import hashlib
import itertools
import math
import re

# Patterns that start with "\n" match at the start of a line, and are run on "\n" + text
# so the first line counts too. They scan the whole log, which a long prompt with
# PRIMA_STAGE_TIMING=1 makes about 1 MB, mostly stage lines. "^" with re.M would make
# the regex engine try a match at every character; a literal first character lets it
# jump between candidate lines, about 10 times faster (pipeline/profiling/README.md).

# src/llama.cpp, llm_load_print_meta: "llm_load_print_meta: n_layer          = 32"
META = re.compile(r"\nllm_load_print_meta: (\S.*?)\s*= (.*?)\s*$", re.M)

# A number as llama-cli prints one ("5321.40", "512"). Not "[\d.]+", which matches a
# corrupted "1.2.3" and then fails float(); the lookahead stops "0.8.1" matching as 0.8.
NUM = r"(\d+(?:\.\d+)?)(?![\d.])"

# src/llama.cpp, llama_perf_context_print
LOAD = re.compile(r"llama_perf_context_print:\s+load time =\s*" + NUM + " ms")
PREFILL = re.compile(
    r"llama_perf_context_print: prompt eval time =\s*" + NUM + r" ms /\s*(\d+) tokens"
)
# ":\s+eval" so that "prompt eval time" doesn't match
DECODE = re.compile(r"llama_perf_context_print:\s+eval time =\s*" + NUM + r" ms /\s*(\d+) runs")
TOTAL = re.compile(r"llama_perf_context_print:\s+total time =\s*" + NUM + " ms")

# examples/main/main.cpp and common/sampling.cpp
SEED = re.compile(r"^sampler seed: (\d+)", re.M)
TEMP = re.compile(r"\btemp = " + NUM)
GENERATE = re.compile(r"^generate: n_ctx = (\d+), n_batch = (\d+), n_predict = (-?\d+)", re.M)

# Pipelined prompt processing logs one of these on stderr while the prompt is processed
# (src/llama.cpp). Docker interleaves stderr with the printed text at a different spot
# each run, sometimes mid-line, so it is cut out before fingerprinting the output.
PIPELINE_NOTE = re.compile(r"pipeline: (?:on|off)\b[^\n]*\n")

# infra/node/start-ring.sh: "[prima-node] llama-cli rank=0/4 master=... next=..."
RING = re.compile(r"^\[prima-node\] \S+ rank=(\d+)/(\d+)", re.M)

# common/common.cpp, llama_init_from_gpt_params (every rank prints its own)
WINDOW = re.compile(r"^Using window size: (\d+), GPU layers: (\d+)", re.M)

# common/common.cpp, assign_layers_to_device ("Allocation Strategy (by HiGHS)"). Halda
# prints one block per solve: when it drops weak devices ("Remove device ... (rank N)")
# it solves again for the survivors, numbered 0.. in rank order. Only the last block counts.
ALLOCATION = "----- Allocation Strategy (by HiGHS) -----"
REMOVED = re.compile(r"\nRemove device \S+ \(rank (\d+)\)")
HALDA_K = re.compile(r"^\s+- k = (\d+)", re.M)
HALDA_DEVICE = re.compile(
    r"\n\s+- Device Index\s+: (\d+)\n"
    r"\s+- Assignment Set : \S+\n"
    r"\s+- N Layer Window : (\d+)\n"
    r"\s+- N GPU Layers\s+: (\d+)",
    re.M,
)

# src/llama.cpp, llama_perf_context_print (only with PRIMA_STAGE_TIMING=1 on rank 0):
# "stage_timing: decode=1 chunk=0 rank=1 sub=0 n_tokens=256 prep_us=3600 wait_us=6959 ..."
STAGE = re.compile(r"\nstage_timing: (.*)")
# What stages.summarize reads from every record. Later builds add keys (read_kb, majflt),
# so others are optional; a line cut short at a key boundary parses but lacks some.
STAGE_KEYS = frozenset({"decode", "chunk", "rank", "n_tokens", "prep_us", "wait_us",
                        "compute_us", "post_us", "recv_wall_us", "send_wall_us"})
# No real value comes near this: the largest are the wall clocks, in microseconds since
# 1970 (about 1.7e15 in 2026; 2**53 is the year 2255)
STAGE_MAX = 2**53

PARAM_UNITS = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def parse(text):
    """Return everything we can read from one rank0.log."""
    lined = "\n" + text  # for the patterns that start with "\n"
    meta = {k.strip(): v for k, v in META.findall(lined)}
    out = {
        "model": parse_model(meta),
        "load_ms": first_float(LOAD, text),
        "prefill_ms": None,
        "prompt_tokens": None,
        "decode_ms": None,
        "decode_steps": None,
        "total_ms": first_float(TOTAL, text),
        "seed": first_int(SEED, text),
        "temperature": first_float(TEMP, text),
        "ctx": None,
        "n_batch": None,
        "n_predict": None,
        "rank0_window": None,
        "world": None,
        "rounds": None,
        "halda": {},  # rank -> (layer window, GPU layers) from Halda's final allocation
        "devices": parse_device_table(text),
        "output_sha256": None,
    }
    if m := PREFILL.search(text):
        out["prefill_ms"], out["prompt_tokens"] = float(m[1]), int(m[2])
    if m := DECODE.search(text):
        out["decode_ms"], out["decode_steps"] = float(m[1]), int(m[2])
    if m := GENERATE.search(text):
        out["ctx"], out["n_batch"], out["n_predict"] = int(m[1]), int(m[2]), int(m[3])
    if m := RING.search(text):
        out["world"] = int(m[2])
    if ALLOCATION in text:
        final = text.rsplit(ALLOCATION, 1)[1]
        out["rounds"] = first_int(HALDA_K, final)
        removed = {int(r) for r in REMOVED.findall(lined)}
        world = out["world"] or len(out["devices"]) or len(HALDA_DEVICE.findall(lined))
        solved = HALDA_DEVICE.findall("\n" + final)
        # Only as many surviving ranks as the final block lists: a corrupt "rank=0/99999999999"
        # would otherwise build a list that long (MemoryError)
        kept = list(itertools.islice((r for r in range(world) if r not in removed), len(solved)))
        for i, w, g in solved:
            if int(i) < len(kept):
                out["halda"][kept[int(i)]] = (int(w), int(g))
        for r in removed:
            out["halda"][r] = (0, 0)
    if m := WINDOW.search(text):
        out["rank0_window"] = (int(m[1]), int(m[2]))
    if (output := printed_output(text)) is not None:
        out["output_sha256"] = hashlib.sha256(output.encode()).hexdigest()
    return out


def parse_model(meta):
    if not meta:
        return None
    params = None
    # isfinite: a 400-digit number is inf as a float, and round(inf) raises
    if (m := re.match(NUM + " ([KMBT])", meta.get("model params", ""))) and math.isfinite(float(m[1])):
        params = round(float(m[1]) * PARAM_UNITS[m[2]])
    size_gib = None
    if (m := re.match(NUM + " (GiB|MiB)", meta.get("model size", ""))) and math.isfinite(float(m[1])):
        size_gib = float(m[1]) / (1024 if m[2] == "MiB" else 1)
    return {
        "name": meta.get("general.name"),
        "arch": meta.get("arch"),
        "size_class": meta.get("model type"),
        "quantization": meta.get("model ftype"),
        "param_count": params,
        "num_layers": to_int(meta.get("n_layer")),
        "hidden_dim": to_int(meta.get("n_embd")),
        "size_gib": size_gib,
    }


def parse_device_table(text):
    """Halda's per-device table (common/profiler.cpp, device_print_props).

    Printed by rank 0 only when Halda schedules (not with --layer-window). Returns
    {rank: {property: value}}, values as printed (strings); an empty dict if absent.

        | Property                        | Rank 0        | Rank 1        |
        | Device Name                     | ip-10-42-1-10   | ip-10-42-1-11   |
    """
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("| Property"))
    except StopIteration:
        return {}
    # "Rank 3". A header cell cut or edited to "Rank" alone gets None, not an IndexError,
    # and its column is skipped; the other columns keep their positions.
    ranks = [int(m[1]) if (m := re.fullmatch(r"Rank (\d+)", c)) else None for c in cells(lines[start])[1:]]
    devices = {r: {} for r in ranks if r is not None}
    for line in lines[start + 1:]:
        if line.startswith("---"):
            continue
        if not line.startswith("|"):
            break
        row = cells(line)
        for rank, value in zip(ranks, row[1:]):
            if rank is not None:
                devices[rank][row[0]] = value
    return devices


def parse_stage_timings(text):
    """Per-stage timings, in the order the chunk went around the ring.

    One dict per stage (a device running one of its sub-graphs on one chunk), with
    integer values keyed as printed: decode, chunk, rank, sub, n_tokens, prep_us,
    wait_us, compute_us, post_us, recv_wall_us, send_wall_us. Empty if the run didn't
    record them.
    """
    stages = []
    for line in STAGE.findall("\n" + text):
        try:
            record = {k: int(v) for k, v in (kv.split("=") for kv in line.split())}
        except ValueError:
            continue  # a cut-off line at the end of a killed run
        # Skip a record cut off between keys ("decode=0 chunk=0 rank=1"), or with a value no
        # real run prints: summing a 400-digit one would overflow a float.
        if STAGE_KEYS <= record.keys() and all(abs(v) < STAGE_MAX for v in record.values()):
            stages.append(record)
    return stages


def printed_output(text):
    """The text llama-cli printed to stdout: the prompt echo plus the generated tokens.

    It sits between the "generate:" line and the perf report, minus the "pipeline:"
    notes stderr mixed into it. A fingerprint of it is enough to check that two runs
    at temperature 0 produced the same output.
    """
    start = GENERATE.search(text)
    end = text.find("llama_perf_", start.end() if start else 0)
    if not start or end < 0:
        return None
    return PIPELINE_NOTE.sub("", text[start.end():end]).strip()


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def first_float(pattern, text):
    m = pattern.search(text)
    return float(m[1]) if m else None


def first_int(pattern, text):
    m = pattern.search(text)
    return int(m[1]) if m else None


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
