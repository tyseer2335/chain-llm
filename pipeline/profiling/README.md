# Profiling the data pipeline

We profiled the five functions that do the pipeline's work with `cProfile`, Python's
built-in profiler, on input the size prod produces. The profiles pointed to three changes.
After them the same input gives byte-for-byte the same output, 1.3 to 4.6 times faster.

| # | Function | Before | After | Faster by |
|---|---|---:|---:|---:|
| 1 | `parse_log.parse`, one 16K-token log | 3.93 ms | 1.55 ms | 2.5× |
| 2 | `stages.summarize`, the same log | 14.31 ms | 11.21 ms | 1.3× |
| 3 | `runs.build`, a run folder with that log | 18.66 ms | 12.24 ms | 1.5× |
| 4 | `ingest.ingest`, a raw zone of 200 runs | 312.6 ms | 209.5 ms | 1.5× |
| 5 | `prompts.sharegpt`, 100 prompts per bucket | 693.9 ms | 151.7 ms | 4.6× |

Times are the median of 5 runs without the profiler, Python 3.12.10 on an Apple M3. The
full `cProfile` tables are in [results/before](results/before) and [results/after](results/after).

```bash
cd pipeline
python3 profiling/profile_pipeline.py --label after    # about 10 seconds
```

## The five functions, and why these

| Function | What it does | Why it matters |
|---|---|---|
| `parse_log.parse` | Reads everything we use out of one `rank0.log` | Every run goes through it, more than once (below) |
| `stages.summarize` | Totals the per-chunk stage timings into time per device and link | The numbers behind pipelining and A5; its input grows with the prompt |
| `runs.build` | Cleans one run folder into rows for three tables | Calls the two above; ingest calls it for every run |
| `ingest.ingest` | Turns the whole raw zone into CSVs for the database | Runs after every `./penv run` and `bench`, nightly, and at boot. It re-reads every run each time, so its cost grows with the bucket |
| `prompts.sharegpt` | Builds a prompt set from the 670 MB ShareGPT file, streamed | The largest input the pipeline reads |

## The input

[profile_pipeline.py](profile_pipeline.py) builds it in a temporary folder from the real
logs in `tests/fixtures`, so anyone can rerun it without prod:

- **A 16K-token log.** 16,384 tokens is the longest prompt we run (`CAP_TOKENS`). With
  64-token chunks and `PRIMA_STAGE_TIMING=1`, that makes 3,190 stage lines and 0.68 MB of
  log. It is made from the real 926-token laptop run `20261122T042500Z` by repeating its
  per-chunk records with new chunk numbers.
- **A raw zone of 200 runs.** It holds copies of every fixture run, good and bad, plus ten
  runs with the long log. Each log is made unique, so ingest's duplicate check keeps them.
- **A ShareGPT-style file:** 20,000 chats (41 MB), mostly short, and 1 in 20 not English.
  About 1 in 150 is long enough for the 4,096-token bucket, which is rare as in the real
  file. Building 100 prompts per bucket (`--count 100`) reads 17,899 chats.

## What the profiles showed, and what we changed

### 1. Regular expressions that tried every character (`parse_log`)

Before, one `findall` took 2.6 of `parse`'s 3.9 ms. It was the pattern for model
metadata lines, `^llm_load_print_meta: ...`, compiled with `re.MULTILINE`.

**Why it was slow:** a pattern that starts with plain text lets Python's regex engine jump
straight to the places where that text occurs. A pattern that starts with `^` doesn't, so
the engine tried a match at all 680,000 characters of the log. The metadata is about 50
lines near the top, while most of a long log is stage lines. Three other patterns that scan
the whole log had the same problem:
- `STAGE` (stage lines)
- `REMOVED` (devices Halda drops)
- `HALDA_DEVICE` (Halda's allocation)

**Change:** these patterns now start with a literal `"\n"` and run on `"\n" + text`, so
the first line still counts. They match exactly the same lines. Tests check this,
including the first line, text in the middle of a line, and `\r\n` line endings (`LineStarts` in
[test_parse_edges.py](../tests/test_parse_edges.py)). One scan went from 2.6 ms to 0.27 ms,
and `parse` from 3.9 to 1.6 ms.

### 2. Every log parsed twice (`runs.build`)

Before, `runs.build` called `parse_log.parse(text)`, then `stages.summarize(text)`, which
called `parse_log.parse(text)` again. The profile showed it as two calls to `parse` per
run.

**Change:** `stages.summarize(text, log=None)` takes the parsed log when the caller has it,
and `runs.build` passes it. `summarize` called on its own (from the command line) still
parses for itself.

### 3. A Python function call per character (`prompts.sharegpt`)

Before, `sharegpt` spent 94% of its time in one line of `mostly_english`, which checks
whether a chat is at least 95% ASCII:

```python
sum(c.isascii() for c in text) >= share * len(text)
```

The generator ran once per character: 30.7 million steps for 17,899 chats.

**Change:** most chats are all ASCII, and `text.isascii()` answers that in one C call.
For the rest, `len(text.encode("ascii", "ignore"))` counts the ASCII characters in C. The
answer is the same, and tests check the 95% boundary exactly. Now JSON decoding and
writing the 500 prompt files take most of the 152 ms.

### `ingest`

Ingest got faster from changes 1 and 2 alone, since it calls `runs.build` once per run.

## What we left alone, and why

- **Splitting the stage lines** (`parse_log.parse_stage_timings`) is now the largest
  cost. It takes 7 of `summarize`'s 11 ms and about half of ingest. Each line has 14
  `key=value` fields, so a long log needs about 45,000 `split` and `int` calls. We
  benchmarked three rewrites. The best was 10% faster, and the fastest of them accepted
  some lines cut off mid-field that the current code rightly skips. That isn't worth it. If logs
  get much longer, the next step would be to stop at the end of the prompt (generation
  lines are about 20% of a log).
- **`parse_log.parse_device_table`** splits the whole log into lines to find a table near
  the top. That is now about 1 ms of `parse`. A lazy version must treat unusual line breaks
  (`\r`, form feeds) exactly as `str.splitlines` does, which is easy to get subtly wrong,
  for 1 ms per run.
- **Ingest now costs about 1 ms per run.** Today's prod bucket has 33 runs, so a full
  re-ingest takes well under a second.
- **In real use, downloading dominates `sharegpt`.** It streams the file and stops once
  every bucket is full, which for the default 3 per bucket is a few MB in.

## How we know nothing else changed

- The profiler saves the five functions' results to `results/<label>/outputs.json`. For
  ingest it also saves the SHA-256 of all six CSVs it writes. The file from the original
  code (`--label before`, run on `main`) and from the changed code are byte-identical. The
  file isn't committed (it's in `.gitignore`).
- All 118 unit tests pass, with 100% line and branch coverage of `prima_pipeline/`.
