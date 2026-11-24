"""Build versioned prompt sets in the layout the pipeline and `./penv bench` read:

    <out>/<dataset>/<version>/manifest.jsonl      one JSON object per prompt
    <out>/<dataset>/<version>/<prompt_id>.txt     the prompt text

Upload with:  aws s3 sync <out> s3://<results-bucket>/prompts/

Three sources (Part 2):
  synthetic   generated filler at exact lengths, for clean length sweeps
  sharegpt    real multi-turn chats, earlier turns joined into one prompt
  longbench   long-context tasks (QA, summarization, code), up to 16K tokens

The nodes have no tokenizer, so ShareGPT and LongBench lengths are estimated from
the text (ESTIMATE). Runs record the exact count the model saw (runs.prompt_tokens),
and prompts are grouped by length bucket, so an estimate is enough to pick prompts.
"""

import codecs
import hashlib
import json
import math
import os
import random
import urllib.request
import zipfile
from pathlib import Path

# Part 2: synthetic prompts at exact lengths sweep prompt length as a clean variable.
SYNTHETIC_LENGTHS = [128, 512, 1024, 2048, 4096, 8192, 16384]

# Common English words that are one token each (with their leading space) in the
# Llama 3 and Qwen 2.5 vocabularies, so N words is about N tokens. Prefill cost
# depends on the token count, not the content. Runs record the exact count the
# model saw (runs.prompt_tokens), so this only has to be close.
WORDS = (
    "the of and to in is that for it was on with as be at by this had not are but "
    "from or have an they which one you were all we her she there would their will "
    "when who him been has more if no out so said what up its about into than them "
    "can only other new some could time these two may then do first any my now such "
    "like our over man me even most made after also did many before must through back "
    "years where much your way well down should because each just those people how too "
    "little state good very make world still own see men work long get here between both "
    "life being under never day same another know while last might us great old year off "
    "come since against go came right used take three"
).split()

INSTRUCTION = "\n\nIn one sentence, what is the most common word in the text above?"
INSTRUCTION_TOKENS = 16  # approximate, plus the beginning-of-text token


def synthetic(out, version="v1", lengths=SYNTHETIC_LENGTHS, seed=490):
    """Write the synthetic prompt set; returns the manifest records."""
    rng = random.Random(seed)
    folder = Path(out) / "synthetic" / version
    folder.mkdir(parents=True, exist_ok=True)
    records = []
    for length in lengths:
        n_words = max(1, length - INSTRUCTION_TOKENS - 1)
        text = " ".join(rng.choice(WORDS) for _ in range(n_words)).capitalize() + "." + INSTRUCTION
        prompt_id = f"synthetic-{version}-{length}"
        records.append(write_prompt(folder, prompt_id, text, {
            "dataset": "synthetic",
            "dataset_version": version,
            "task_type": "filler",
            "num_turns": 1,
            "token_length": length,
            "length_bucket": length,
            "truncated": False,
        }))
    write_manifest(folder, records)
    return records


def write_prompt(folder, prompt_id, text, fields):
    (folder / f"{prompt_id}.txt").write_text(text)
    dataset, version = fields["dataset"], fields["dataset_version"]
    return {
        "prompt_id": prompt_id,
        **fields,
        "s3_key": f"prompts/{dataset}/{version}/{prompt_id}.txt",
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


def write_manifest(folder, records):
    with (folder / "manifest.jsonl").open("w") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


# ---------------------------------------------------------------- real datasets

SHAREGPT_URL = ("https://huggingface.co/datasets/anon8231489123/ShareGPT_Vicuna_unfiltered"
                "/resolve/main/ShareGPT_V3_unfiltered_cleaned_split.json")
LONGBENCH_URL = "https://huggingface.co/datasets/THUDM/LongBench/resolve/main/data.zip"

# Prompt lengths we bucket by. ShareGPT chats are mostly short, so its default stops at 4K.
BUCKETS = [128, 512, 1024, 2048, 4096, 8192, 16384]
SHAREGPT_BUCKETS = [128, 512, 1024, 2048, 4096]
CAP_TOKENS = 16384  # longest prompt the laptops' RAM holds next to the model (Part 2)

# English LongBench tasks we use, by the task type the report groups them under
LONGBENCH_TASKS = {
    "narrativeqa": "qa", "qasper": "qa", "multifieldqa_en": "qa",
    "hotpotqa": "multi-doc qa", "2wikimqa": "multi-doc qa", "musique": "multi-doc qa",
    "gov_report": "summarization", "qmsum": "summarization", "multi_news": "summarization",
    "lcc": "code", "repobench-p": "code",
}
LONGBENCH_DEFAULT = ["narrativeqa", "qasper", "hotpotqa", "gov_report", "qmsum", "lcc", "repobench-p"]

CHARS_PER_TOKEN = 4  # English text in Llama 3 / Qwen 2.5 vocabularies; code runs a little denser


def estimate_tokens(text):
    return max(1, round(len(text) / CHARS_PER_TOKEN))


def bucket_of(tokens, buckets=BUCKETS):
    """The bucket nearest on a log scale (512 and 1024 split at about 724)."""
    return min(buckets, key=lambda b: abs(math.log(tokens / b)))


def mostly_english(text, share=0.95):
    """At least `share` of the characters are ASCII.

    Counted in C (encode drops the non-ASCII characters): a Python loop over every
    character took 94% of sharegpt()'s time (pipeline/profiling/README.md).
    """
    if text.isascii():
        return True
    return len(text.encode("ascii", "ignore")) >= share * len(text)


def sharegpt(out, version="v1", per_bucket=3, buckets=SHAREGPT_BUCKETS, source=SHAREGPT_URL,
             max_scan=30000):
    """Real chats: each conversation up to its last user turn, joined into one prompt.

    Reads the 670 MB file as a stream and stops once every bucket has `per_bucket`
    prompts (or after `max_scan` conversations), so it usually downloads a few MB.
    Returns (records, report).
    """
    folder = Path(out) / "sharegpt" / version
    folder.mkdir(parents=True, exist_ok=True)
    chosen = {b: [] for b in buckets}
    report = {"scanned": 0, "skipped_not_english": 0, "skipped_empty": 0, "skipped_too_long": 0}
    with open_source(source) as stream:
        for conv in iter_json_array(stream):
            report["scanned"] += 1
            if report["scanned"] > max_scan or all(len(v) >= per_bucket for v in chosen.values()):
                break
            turns = [t for t in conv.get("conversations") or [] if t.get("value", "").strip()]
            while turns and turns[-1].get("from") != "human":
                turns.pop()  # the prompt ends with what the user asked last
            if not turns:
                report["skipped_empty"] += 1
                continue
            text = "\n\n".join(
                f"{'User' if t.get('from') == 'human' else 'Assistant'}: {t['value'].strip()}" for t in turns
            ) + "\n\nAssistant:"
            if not mostly_english(text):
                report["skipped_not_english"] += 1
                continue
            tokens = estimate_tokens(text)
            if tokens > CAP_TOKENS:
                report["skipped_too_long"] += 1
                continue
            b = bucket_of(tokens)
            if b in chosen and len(chosen[b]) < per_bucket:
                chosen[b].append((conv.get("id"), text, tokens, len(turns)))
    records = []
    for b in buckets:
        for i, (source_id, text, tokens, n_turns) in enumerate(chosen[b], 1):
            records.append(write_prompt(folder, f"sharegpt-{version}-{b}-{i}", text, {
                "dataset": "sharegpt", "dataset_version": version, "task_type": "chat",
                "num_turns": n_turns, "token_length": tokens, "length_bucket": b,
                "truncated": False, "source_id": source_id, "token_length_estimated": True,
            }))
    report["short_buckets"] = {b: len(v) for b, v in chosen.items() if len(v) < per_bucket}
    write_manifest(folder, records)
    return records, report


def longbench(out, version="v1", tasks=LONGBENCH_DEFAULT, per_task=3, source=LONGBENCH_URL):
    """Long-context tasks: context + question, capped at CAP_TOKENS by cutting the middle
    of the context (LongBench's own convention). Per task, picks records spread evenly on
    a log scale from its shortest record up to the cap. Returns (records, report)."""
    folder = Path(out) / "longbench" / version
    folder.mkdir(parents=True, exist_ok=True)
    unknown = [t for t in tasks if t not in LONGBENCH_TASKS]
    if unknown:
        raise ValueError(f"unknown LongBench tasks: {', '.join(unknown)}")
    report = {"truncated": 0}
    records = []
    with zipfile.ZipFile(cached(source, "longbench-data.zip")) as z:
        for task in tasks:
            with z.open(f"data/{task}.jsonl") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            rows.sort(key=lambda r: r.get("_id", ""))
            picks = spread(rows, per_task)
            for i, r in enumerate(picks, 1):
                context, question = (r.get("context") or "").strip(), (r.get("input") or "").strip()
                tail = f"\n\n{question}" if question else ""
                budget = CAP_TOKENS * CHARS_PER_TOKEN - len(tail)
                truncated = len(context) > budget
                if truncated:
                    report["truncated"] += 1
                    context = context[: budget // 2] + "\n...\n" + context[-(budget // 2):]
                text = context + tail
                tokens = estimate_tokens(text)
                records.append(write_prompt(folder, f"longbench-{version}-{task}-{i}", text, {
                    "dataset": "longbench", "dataset_version": version,
                    "task_type": LONGBENCH_TASKS[task], "num_turns": 1, "token_length": tokens,
                    "length_bucket": bucket_of(tokens), "truncated": truncated,
                    "source_id": f"{task}/{r.get('_id')}", "token_length_estimated": True,
                }))
    write_manifest(folder, records)
    return records, report


def spread(rows, n):
    """n records whose lengths are evenly spaced on a log scale, shortest to the cap."""
    size = {id(r): estimate_tokens((r.get("context") or "") + (r.get("input") or "")) for r in rows}
    if not rows or n < 1:
        return []
    lo, hi = min(size.values()), min(max(size.values()), CAP_TOKENS)
    targets = [lo * (hi / lo) ** (i / max(1, n - 1)) for i in range(n)]
    picks = []
    for t in targets:
        left = [r for r in rows if all(r is not q for q in picks)]
        if left:
            picks.append(min(left, key=lambda r: abs(math.log(size[id(r)] / t))))
    return picks


def open_source(source):
    """A URL (streamed) or a local path, as a binary file object."""
    if str(source).startswith(("http://", "https://")):
        return urllib.request.urlopen(source, timeout=60)
    return open(source, "rb")


def cached(source, name):
    """A local path for `source`: as is, or downloaded once into the cache folder."""
    if not str(source).startswith(("http://", "https://")):
        return source
    folder = Path(os.environ.get("PRIMA_DATA_CACHE", Path.home() / ".cache" / "prima-pipeline"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if not path.exists():
        partial = path.with_suffix(".part")
        with urllib.request.urlopen(source, timeout=60) as r, partial.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        partial.rename(path)
    return path


# What can follow a number in an array. Objects, strings and arrays end themselves; a
# number is only complete once one of these comes after it.
NUMBER_END = {" ", "\t", "\r", "\n", ",", "]"}


def iter_json_array(stream, chunk=1 << 20):
    """Yield the elements of a JSON array from a byte stream without reading it all.

    Raises ValueError unless the stream holds one whole array: an empty stream, something
    else, or an array cut off by a broken download (even right after an element).
    """
    decoder, text = json.JSONDecoder(), codecs.getincrementaldecoder("utf-8")()
    buf, pos, started = "", 0, False
    while True:
        data = stream.read(chunk)
        buf = buf[pos:] + text.decode(data, final=not data)
        pos = 0
        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if not started:
                if pos == len(buf):
                    break
                if buf[pos] != "[":
                    raise ValueError("expected a JSON array")
                started, pos = True, pos + 1
                continue
            if pos < len(buf) and buf[pos] == "]":
                return
            try:
                item, end = decoder.raw_decode(buf, pos)
            except json.JSONDecodeError:
                break  # incomplete element: read more
            if data and type(item) in (int, float) and buf[end:end + 1] not in NUMBER_END:
                break  # a number may go on in the next chunk: "12" of "123", "1." of "1.5"
            pos = end
            yield item
        if not data:
            raise ValueError("JSON array ended early" if started else "expected a JSON array")
