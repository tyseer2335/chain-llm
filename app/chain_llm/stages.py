"""Where prompt processing time goes on the ring, from one rank0.log.

    python3 -m chain_llm.stages rank0.log [--json]      # from app/

Needs a run made with PRIMA_STAGE_TIMING=1 (see docs/pipelining-design.md, validation
step 1). The summary answers one question: if chunks were pipelined instead of going
around the ring one at a time, how much faster could prompt processing get at most?

    busy time   what a device spends on a chunk: setup + compute + prefetch
    link time   from one device's send to the next device's receive. Uses both
                devices' wall clocks, so it is only as good as their clock sync.
    ceiling     (sum of all busy and link times) / (the largest one). A pipeline is
                limited by its slowest part, so this is the best possible speedup.
                Only for a run without pipelining: in a pipelined run devices overlap,
                and a link's time includes the time a message sat in a busy device's
                queue, so the parts add up to more than the prompt time. For those the
                summary says so and leaves the ceiling out.
    disk MB     what a device read from storage during the prompt (logs from builds
                with read_kb in each record; Linux nodes only). "after chunk 0" is the
                part read while working on later chunks. A device that reads its layers
                once per prompt reads almost all of it on chunk 0; one that re-reads
                them for every chunk reads most of it after. Prefetch counts toward the
                device's next record, so it can land on a later chunk too.
"""

import json
import re
import sys
from pathlib import Path

from . import parse_log

# rank 0's note when it sends chunks ahead (src/llama.cpp)
PIPELINE_ON = re.compile(r"pipeline: on\b")


def prompt_stages(stages, prompt_tokens=None):
    """The stages that belong to prompt processing (not generation).

    The prompt is the first decodes, up to prompt_tokens tokens. Without that number,
    fall back to chunks of more than one token.
    """
    if not prompt_tokens:
        return [s for s in stages if s["n_tokens"] > 1]
    out, seen, last = [], 0, None
    for s in stages:
        key = (s["decode"], s["chunk"])
        if key != last:
            if seen >= prompt_tokens:
                break
            seen += s["n_tokens"]
            last = key
        out.append(s)
    return out


def summarize(text, log=None):
    """Return the summary as a dict, or None if the log has no stage timings.

    `log` is parse_log.parse(text), for a caller that has already parsed it.
    """
    stages = parse_log.parse_stage_timings(text)
    if not stages:
        return None
    if log is None:
        log = parse_log.parse(text)
    pipelined = PIPELINE_ON.search(text) is not None
    stages = prompt_stages(stages, log["prompt_tokens"])

    chunks = {(s["decode"], s["chunk"]) for s in stages}
    has_reads = any("read_kb" in s for s in stages)
    first_chunk = min(chunks)
    devices, links = {}, {}
    prev = None
    for s in stages:
        d = devices.setdefault(s["rank"], {"busy_ms": 0.0, "compute_ms": 0.0,
                                           "prep_ms": 0.0, "post_ms": 0.0, "wait_ms": 0.0})
        d["compute_ms"] += s["compute_us"] / 1000
        d["prep_ms"] += s["prep_us"] / 1000
        d["post_ms"] += s["post_us"] / 1000
        d["wait_ms"] += s["wait_us"] / 1000
        d["busy_ms"] += (s["compute_us"] + s["prep_us"] + s["post_us"]) / 1000
        if has_reads:
            mb = s.get("read_kb", 0) / 1024
            d["disk_mb"] = d.get("disk_mb", 0.0) + mb
            d["disk_mb_after_chunk0"] = d.get("disk_mb_after_chunk0", 0.0) + (
                mb if (s["decode"], s["chunk"]) != first_chunk else 0.0)
            d["majflt"] = d.get("majflt", 0) + s.get("majflt", 0)
        same_chunk = prev and (prev["decode"], prev["chunk"]) == (s["decode"], s["chunk"])
        if same_chunk and prev["send_wall_us"] and s["recv_wall_us"]:
            hop = f'{prev["rank"]}->{s["rank"]}'
            links[hop] = links.get(hop, 0.0) + (s["recv_wall_us"] - prev["send_wall_us"]) / 1000
        prev = s

    busy = {f"rank {r}": d["busy_ms"] for r, d in devices.items()}
    parts = {**busy, **{f"link {h}": ms for h, ms in links.items()}}
    total = sum(parts.values())
    bottleneck = max(parts, key=parts.get)
    return {
        "prompt_tokens": log["prompt_tokens"],
        "prefill_ms": log["prefill_ms"],
        "chunks": len(chunks),
        "pipelined": pipelined,
        "chunk_tokens": max(s["n_tokens"] for s in stages),
        "devices": {r: {k: round(v, 1) for k, v in d.items()} for r, d in sorted(devices.items())},
        "links_ms": {h: round(ms, 1) for h, ms in links.items()},
        "accounted_ms": round(total, 1),
        "bottleneck": bottleneck,
        "ceiling": round(total / parts[bottleneck], 2)
                   if parts[bottleneck] > 0 and not pipelined else None,
        "ceiling_devices_only": round(sum(busy.values()) / max(busy.values()), 2)
                                if max(busy.values()) > 0 and not pipelined else None,
    }


def render(summary):
    """The summary as text for a terminal."""
    s = summary
    reads = any("disk_mb" in d for d in s["devices"].values())
    lines = [
        f'prompt: {s["prompt_tokens"]} tokens in {s["chunks"]} chunks of up to {s["chunk_tokens"]}',
        f'prompt eval time: {s["prefill_ms"]} ms, of which {s["accounted_ms"]} ms is accounted for below',
        "",
        f'{"":10}{"busy ms":>10}{"compute":>10}{"setup":>10}{"prefetch":>10}{"waiting":>10}'
        + (f'{"disk MB":>10}{"after c0":>10}' if reads else ""),
    ]
    for rank, d in s["devices"].items():
        lines.append(f'{"rank " + str(rank):10}{d["busy_ms"]:>10}{d["compute_ms"]:>10}'
                     f'{d["prep_ms"]:>10}{d["post_ms"]:>10}{d["wait_ms"]:>10}'
                     + (f'{d["disk_mb"]:>10}{d["disk_mb_after_chunk0"]:>10}' if reads else ""))
    for hop, ms in s["links_ms"].items():
        lines.append(f'{"link " + hop:10}{ms:>10}' + ("  (includes queueing)" if s["pipelined"] else ""))
    if s["pipelined"]:
        lines += [
            "",
            "this run was pipelined: devices overlap and link times include time spent",
            "queued at a busy device, so the parts add up to more than the prompt time.",
            "Compare its prompt time with a run without pipelining instead.",
        ]
    else:
        def times(ceiling):  # None when nothing took any time
            return "unknown" if ceiling is None else f"{ceiling}x"
        lines += [
            "",
            f'bottleneck: {s["bottleneck"]}',
            f'best possible pipeline speedup: {times(s["ceiling"])} '
            f'({times(s["ceiling_devices_only"])} counting devices only)',
        ]
    return "\n".join(lines)


def main(argv):
    paths = [a for a in argv if a != "--json"]
    if len(paths) != 1:
        print("usage: python3 -m chain_llm.stages rank0.log [--json]", file=sys.stderr)
        return 2
    summary = summarize(Path(paths[0]).read_text(errors="replace"))
    if summary is None:
        print("no stage timings in this log; run with PRIMA_STAGE_TIMING=1", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2) if "--json" in argv else render(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
