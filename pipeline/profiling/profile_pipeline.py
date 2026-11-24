"""Profile the five functions that do the pipeline's real work, on production-sized input.

    cd pipeline && python3 profiling/profile_pipeline.py [--label after] [--repeat 5]

Standard library only (cProfile + pstats), like the pipeline itself. The inputs are
built from the real logs in tests/fixtures, scaled up to what prod produces:

    long log       a rank0.log for a 16K-token prompt (CAP_TOKENS) in 64-token chunks
                   with PRIMA_STAGE_TIMING=1: about 5,000 stage lines, about 1 MB.
                   Made from the real 926-token laptop run 20261122T042500Z by repeating
                   its per-chunk stage records with new chunk numbers.
    raw zone       200 run folders (copies of every fixture run, good and bad, plus ten
                   long-log runs), each log made unique so ingest's dedupe keeps them.
    sharegpt.json  20,000 chats in ShareGPT's format. Long chats are rare, as in the
                   real file, so building a 100-per-bucket set (--count 100) scans most
                   of it before the 4096-token bucket is full.

For each function it prints and saves (under profiling/results/<label>/):
    - wall time without the profiler: median of --repeat runs
    - the cProfile table, top functions by own time (tottime) and by cumulative time
"""

import argparse
import cProfile
import hashlib
import io
import json
import pstats
import random
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from prima_pipeline import ingest, parse_log, prompts, runs, stages  # noqa: E402

FIXTURES = HERE.parent / "tests" / "fixtures"
TEMPLATE_RUN = FIXTURES / "raw" / "runs" / "20261122T042500Z"

PROMPT_TOKENS = 16384
CHUNK = 64
DECODE_STEPS = 63
SHAREGPT_COUNT = 100  # prompts per length bucket, as with `prompts sharegpt --count 100`


# ------------------------------------------------------------------ workloads

def long_log():
    """A rank0.log for a 16K-token prompt, built from a real 926-token run."""
    lines = (TEMPLATE_RUN / "rank0.log").read_text().splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("stage_timing:"))
    header, stage_lines = lines[:first], lines[first:]
    template = [s for s in stage_lines if " chunk=0 " in s]  # one chunk around the ring
    period_us = 600_000

    def record(line, decode, chunk, n_tokens, shift_us, reads):
        fields = dict(kv.split("=") for kv in line.split()[1:])
        fields.update(decode=decode, chunk=chunk, n_tokens=n_tokens)
        for k in ("recv_wall_us", "send_wall_us"):
            if int(fields[k]):
                fields[k] = int(fields[k]) + shift_us
        if not reads:
            fields["read_kb"] = fields["majflt"] = 0
        return "stage_timing: " + " ".join(f"{k}={v}" for k, v in fields.items())

    out = []
    for c in range(PROMPT_TOKENS // CHUNK):
        out += [record(t, 0, c, CHUNK, c * period_us, reads=True) for t in template]
    for d in range(1, DECODE_STEPS + 1):
        out += [record(t, d, 0, 1, (PROMPT_TOKENS // CHUNK + d) * period_us, reads=False) for t in template]

    # the prompt echo grows with the prompt; the perf report gives the new token count
    gen = next(i for i, line in enumerate(header) if line.startswith("generate:"))
    perf = next(i for i, line in enumerate(header) if line.startswith("llama_perf_"))
    echo = header[gen + 1:perf]
    echo = (echo * (PROMPT_TOKENS // 900 + 1))
    header = header[:gen + 1] + echo + header[perf:]
    header = [line.replace("/   926 tokens", f"/ {PROMPT_TOKENS} tokens") for line in header]
    return "\n".join(header + out) + "\n"


def raw_zone(root, text):
    """200 run folders: every fixture run (good and bad) many times, plus long-log runs."""
    shutil.copytree(FIXTURES / "raw" / "prompts", root / "prompts")
    sources = sorted(p for p in (FIXTURES / "raw" / "runs").iterdir() if p.is_dir())
    sources.append(FIXTURES / "real" / "runs" / "20261022T041842Z")
    n = 0
    for i in range(190):
        src = sources[i % len(sources)]
        dst = root / "runs" / f"20261201T{n // 60:02d}{n % 60:02d}00Z"
        shutil.copytree(src, dst)
        log = dst / "rank0.log"
        log.write_bytes(log.read_bytes() + f"\n[copy {n}]\n".encode())  # defeat the dedupe
        meta = dst / "meta.json"
        if meta.is_file():
            m = json.loads(meta.read_text())
            m.pop("started_at", None)  # use the folder's stamp
            meta.write_text(json.dumps(m))
        n += 1
    for i in range(10):
        dst = root / "runs" / f"20261202T00{i:02d}00Z"
        dst.mkdir(parents=True)
        (dst / "rank0.log").write_text(text + f"[copy {i}]\n")
        m = json.loads((TEMPLATE_RUN / "meta.json").read_text())
        m["run_id"] = dst.name
        m.pop("started_at")
        (dst / "meta.json").write_text(json.dumps(m))
    return root


def sharegpt_file(path, n=20000, seed=490):
    """ShareGPT-format chats with a length mix like the real file: mostly short, long
    ones rare (about 1 in 150 lands in the 4096-token bucket), 1 in 20 not English."""
    rng = random.Random(seed)
    # (share, token range) per length bucket; tokens are estimated as chars / 4
    mix = [(0.60, (40, 250)), (0.25, (260, 720)), (0.09, (730, 1440)),
           (0.053, (1450, 2890)), (0.007, (2900, 6000))]
    other = "这是一个测试句子，用于检查非英语对话的过滤。"
    with path.open("w") as f:
        f.write("[")
        for i in range(n):
            lo, hi = rng.choices([r for _, r in mix], weights=[w for w, _ in mix])[0]
            chars = 4 * rng.randint(lo, hi)
            n_turns = rng.choice([1, 3, 3, 5])  # ends on a user turn
            turns = []
            for t in range(n_turns):
                words = rng.choices(prompts.WORDS, k=max(3, chars // n_turns // 5))
                text = other * max(1, len(words) // 8) if i % 20 == 7 else " ".join(words)
                turns.append({"from": "human" if t % 2 == 0 else "gpt", "value": text})
            f.write(("," if i else "") + json.dumps({"id": f"chat-{i}", "conversations": turns}))
        f.write("]")
    return path


# ------------------------------------------------------------------ profiling

def profile(name, fn, repeat, outdir):
    times = []
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t)
    prof = cProfile.Profile()
    prof.enable()
    fn()
    prof.disable()
    buf = io.StringIO()
    st = pstats.Stats(prof, stream=buf).strip_dirs()
    buf.write(f"== {name}: median {statistics.median(times) * 1000:.1f} ms "
              f"(min {min(times) * 1000:.1f}, max {max(times) * 1000:.1f}, {repeat} runs)\n")
    buf.write("\n-- by own time (tottime)\n")
    st.sort_stats("tottime").print_stats(12)
    buf.write("-- by cumulative time\n")
    st.sort_stats("cumulative").print_stats(12)
    report = buf.getvalue()
    (outdir / f"{name}.txt").write_text(report)
    print(report.split("\n", 1)[0])
    return statistics.median(times)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="before", help="results go to profiling/results/<label>/")
    parser.add_argument("--repeat", type=int, default=5)
    args = parser.parse_args(argv)
    outdir = HERE / "results" / args.label
    outdir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        text = long_log()
        big_run = tmp / "big" / "20261202T120000Z"
        big_run.mkdir(parents=True)
        (big_run / "rank0.log").write_text(text)
        meta = json.loads((TEMPLATE_RUN / "meta.json").read_text())
        meta.pop("started_at")
        (big_run / "meta.json").write_text(json.dumps(meta))
        known = {"docs-v1-926"}
        zone = raw_zone(tmp / "raw", text)
        chats = sharegpt_file(tmp / "sharegpt.json")
        print(f"long log: {len(text) / 1e6:.2f} MB, {text.count('stage_timing:')} stage lines; "
              f"raw zone: {len(list((zone / 'runs').iterdir()))} runs; "
              f"sharegpt.json: {chats.stat().st_size / 1e6:.1f} MB")

        medians = {
            "1_parse_log.parse": profile("1_parse_log.parse", lambda: parse_log.parse(text), args.repeat, outdir),
            "2_stages.summarize": profile("2_stages.summarize", lambda: stages.summarize(text), args.repeat, outdir),
            "3_runs.build": profile("3_runs.build", lambda: runs.build(big_run, "prof", known), args.repeat, outdir),
            "4_ingest.ingest": profile("4_ingest.ingest", lambda: ingest.ingest(zone, tmp / "out", "prof"),
                                       args.repeat, outdir),
            "5_prompts.sharegpt": profile("5_prompts.sharegpt",
                                          lambda: prompts.sharegpt(tmp / "prompts", per_bucket=SHAREGPT_COUNT,
                                                                   source=chats),
                                          args.repeat, outdir),
        }
        # the outputs the "after" run must reproduce exactly
        check = {
            "parse": parse_log.parse(text),
            "summary": stages.summarize(text),
            "build": runs.build(big_run, "prof", known).run,
            "ingest": ingest.ingest(zone, tmp / "out", "prof"),
            "ingest_csv_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in sorted((tmp / "out").glob("*.csv"))},
            "sharegpt": prompts.sharegpt(tmp / "prompts", per_bucket=SHAREGPT_COUNT, source=chats),
        }
    (outdir / "medians.json").write_text(json.dumps({k: round(v * 1000, 2) for k, v in medians.items()}, indent=2) + "\n")
    (outdir / "outputs.json").write_text(json.dumps(check, indent=1, sort_keys=True, default=str) + "\n")


if __name__ == "__main__":
    main()
