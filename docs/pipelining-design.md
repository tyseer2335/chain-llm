# Pipelined prompt processing: design

**Status:** proposal. Nothing here is implemented or measured yet. The cost model and
speedup bound are reasoning from the code, to be checked by the validation steps in
[Validate before committing](#validate-before-committing).

## Contents

1. [Goal](#goal)
2. [What the code does today](#what-the-code-does-today)
3. [Why pipelining gives the same output](#why-pipelining-gives-the-same-output)
4. [Cost model](#cost-model)
5. [Design](#design)
6. [The low-memory case: round-by-round order](#the-low-memory-case-round-by-round-order)
7. [Smaller wins](#smaller-wins)
8. [Validate before committing](#validate-before-committing)
9. [Build order](#build-order)
10. [Open questions and risks](#open-questions-and-risks)

## Goal

Cut time-to-first-token (TTFT) for long prompts on a prima.cpp ring, without changing the
output. Today the prompt is processed one chunk at a time and every device except one is
idle. We want devices to work on different chunks at the same time.

Terms used below:

| Term | Meaning |
|---|---|
| Chunk | A slice of the prompt processed in one pass. In the code this is a *ubatch* of `n_ubatch` tokens (default 512). |
| Round | One trip around the ring. A model that doesn't fit in memory needs several rounds per chunk; each device runs one *layer window* per round. |
| Stage | One device running one layer window on one chunk. |
| Rank 0 | The master device: takes the prompt, embeds it, and computes the output. Layers are assigned starting at rank 1, so rank 0's layer window is the **last** one in each round. |

## What the code does today

`llama_decode_internal` ([src/llama.cpp](../src/llama.cpp)) does this for each batch:

1. Rank 0 sends one metadata message (token count, positions) around the ring.
2. The batch is split into chunks of `n_ubatch` tokens.
3. For each chunk, each device loops over its sub-graphs (one per round): receive
   activations, compute, send to the next device.
4. Rank 0 **blocks in `llama_recv_tensors`** until the chunk has come back before it starts
   the next one.

Two things, and only these two, stop a pipeline from forming:

- Rank 0's blocking receive between its sub-graphs.
- Workers expect messages in a fixed order (chunk 1 round 1, chunk 1 round 2, chunk 2
  round 1, ...). Messages carry no chunk or round id.

The transport is already suitable: sockets are ZeroMQ push/pull queues, and sends are
done by ZeroMQ's I/O threads, so a device can compute the next chunk while the previous
one is still being sent.

Also relevant: `examples/main/main.cpp` splits prompts longer than `n_batch` (default
2048) across separate `llama_decode` calls, so a pipeline must span those calls.

## Why pipelining gives the same output

Chunk `c` at layer `l` depends on exactly two things:

- chunk `c` at layer `l-1` (the activations passed along the ring), and
- the KV cache entries of chunks before `c` at layer `l` (stored on the device that owns
  layer `l`).

So any schedule is exact as long as **each device processes chunks in order for a given
layer window**. A pipeline does that.

"Exact" means identical to today's system run with the same chunk size. Changing the
chunk size can change floating-point rounding, so correctness checks must compare
pipelined and sequential runs at the same `n_ubatch`, at temperature 0, using
`output_sha256` in the `runs` table.

## Cost model

For one chunk, let `b_d` be the total time device `d` is busy (summed over its rounds),
and `B` the largest busy time of any device or link (the bottleneck). With `C` chunks:

```
today:      T = C × (sum of all b_d and link times)
pipelined:  T ≈ (one chunk's trip through all stages) + (C − 1) × B
```

Two consequences:

- **Speedup limit.** Speedup is at most `sum(b_d) / max(b_d)`. Four balanced devices give
  up to 4×. One dominant device gives almost nothing. Halda minimizes the *sum* of device
  times (right for generation), not the *maximum*, so its layer split is not tuned for a
  pipeline.
- **Best chunk size.** If a stage costs `o + c × k` for `c` tokens (fixed overhead `o`,
  per-token cost `k`), then for a prompt of `N` tokens:

  ```
  c* ≈ sqrt( N × o_B / (sum(k) − k_B) )
  ```

  where `o_B` and `k_B` belong to the bottleneck. The best chunk size grows with the
  square root of prompt length, so a single fixed size is wrong for both short and long
  prompts.

The model ignores that attention gets more expensive as the KV cache fills. That is the
same for both schedules, so it shifts the numbers but not the comparison.

## Design

Put the scheduling policy on rank 0 only. Workers stay simple.

### 1. Tagged messages

Every tensor message carries a small header: chunk id, round id, token count, first
position. A worker's loop becomes: receive, find the sub-graph for that round, compute,
send. Workers process messages in arrival order and know nothing about the schedule.

### 2. Rank 0 event loop

Rank 0 has two sources of work:

- new chunks to inject (embed and send, which is cheap), and
- chunks arriving back from the last device (run its layer window, then send the chunk
  on its next round or compute the output).

It polls its receive socket instead of blocking. Which source it prefers is the whole
policy:

| Policy | Prefers | Result |
|---|---|---|
| Sequential (today) | Wait for the chunk to return | No overlap |
| Round-by-round | Injecting, until all chunks have passed this round | Pipeline within each round |

One compute thread on rank 0 is enough: the device is a single compute resource anyway.

### 3. Per-chunk state

Today, building the graph for a chunk resets every scheduler and reuses one metadata
buffer, which would destroy a chunk that still has rounds left. Each in-flight chunk
needs its own: token slice, KV cache slot, activation buffer, and graph (or the graph is
rebuilt per chunk and round). **This is the hardest engineering piece.**

**Seen in a run.** With the prototype's one-round check removed in a throwaway build,
rank 0 sent every chunk ahead on a two-round ring (three devices, `LAYER_WINDOW=2,3,3`,
Llama-3.2-1B, 834 tokens in four chunks):

| Run | Generated text |
|---|---|
| One chunk at a time | `The laptop runs a series of tasks, including passing phone calls, ...` |
| Send ahead, tag check on | none: rank 1 stops with "activation message out of order" |
| Send ahead, tag check off | `. (o.  }" (  }"  }"  }"  }" (  (` |

Without per-chunk state the output is wrong and nothing reports an error. With the
worker side of this section built (step A3 of the implementation plan), the workers
handle the same mixed order, and rank 0 is the only device that stops.

### 4. Flow control

A queued chunk of 512 tokens at hidden size 8192 is about 16 MB. Rank 0 caps the number
of chunks in flight so a slow device cannot build an unbounded queue.

### 5. Fallback

Use today's path when the case is not a plain single-sequence prompt: server mode with
several sequences, embeddings, recurrent models, or prompts of one chunk.

## The low-memory case: round-by-round order

The README describes pipelining as unsafe when weights don't fit in memory. That is true
for the obvious pipeline: if chunk 2 enters round 1 while chunk 1 is in round 2, a device
wants two layer windows in memory at once and thrashes the disk.

Swap the loop order instead: send **all chunks through round 1, then all chunks through
round 2**, and so on.

- Each device needs only one window in memory at a time, the same as today.
- Each window is read from disk once per prompt. Today it is read once per chunk.
- Rank 0 holds the activations between rounds: about 134 MB for 4096 tokens at hidden
  size 8192.
- With one round this is the same as the simple pipeline, so there is one mechanism.

The cost: today a device uses its idle time to prefetch its next window. In a pipeline
there is no idle time, so the (fewer) disk reads are no longer hidden.

The dependency rule in [Why pipelining gives the same output](#why-pipelining-gives-the-same-output)
still holds, so the output is unchanged.

## Smaller wins

- **Skip the return hop for non-final chunks.** Their output is not needed, only the KV
  cache they leave behind. The final chunk needs only its last token sent back.
- **Compressed activations** (the project's second change) only help when a link is the
  bottleneck or dominates the first chunk's trip. They break bit-exactness, so they stay
  behind their own flag and are evaluated separately.
- **Pipeline-aware layer split.** Balance device times for the prompt phase instead of
  minimizing their sum. This trades TTFT against per-token speed.

## Validate before committing

Four steps, cheapest first. Each one can stop the project early or change the design.
Steps 1 to 3 need no change to the ring protocol.

### Step 1: measure where the time goes (about a day)

**Status: the instrumentation is built and checked on a laptop. The cluster runs are
still to do.**

How it works: with `PRIMA_STAGE_TIMING=1` on rank 0, rank 0 attaches a small timing
record to the activations it sends. Each device that receives records appends its own
and forwards them, so everything ends up in `rank0.log` and no worker logs need
collecting. The lines are printed after the perf report, so they stay out of the
generated text and `output_sha256`. With the setting off, nothing extra is sent.

Each `stage_timing:` line is one device running one sub-graph on one chunk: setup
(`prep_us`), waiting for activations (`wait_us`), compute (`compute_us`), prefetch after
the previous send (`post_us`), and wall-clock receive and send times. Link time is the
next device's receive time minus this device's send time, so it is only as accurate as
the two clocks' sync.

```bash
./penv run PROMPT="..." STAGE_TIMING=1          # or ./penv bench ... STAGE_TIMING=1
python3 -m prima_pipeline stages rank0.log      # from pipeline/; add --json for a script
```

The summary prints busy time per device, time per link, the bottleneck, and the speedup
ceiling.

Run it on `small-2`, `hetero-4` and `lowmem` with 1K, 4K and 16K prompts.

**What it tells us:** `sum(b_d) / max(b_d)`, the hard ceiling on speedup for each cluster.

**Stop or rethink if:** the ceiling is below about 1.5× on `hetero-4`. Then the layer
split, not the schedule, is the first problem to solve.

### Step 2: sweep the chunk size on the unmodified system (hours)

Run the same prompts with `n_ubatch` at 32, 64, 128, 256 and 512.

**Every rank must get the same `-ub` value.** Workers split the batch with their own
`n_ubatch`; if it differs from rank 0's, the ring deadlocks (rank 0 waits for
activations while a worker waits for the next batch). `start-ring.sh` has no setting
for this yet, so the sweep needs a `PRIMA_UBATCH` option passed to all nodes.

**What it tells us:**

- The fixed overhead `o` and per-token cost `k` for each device, by fitting a line.
- The honest baseline: today's system at its best chunk size, not just the default.
- Whether output is stable across chunk sizes at temperature 0.

**Stop or rethink if:** fixed overhead is so large that small chunks are far slower. Then
only very long prompts have enough chunks to fill a pipeline.

### Step 3: replay the measurements in a simulator (about a day)

A short Python script that takes the per-stage times from steps 1 and 2 and replays them
under each schedule: sequential, pipelined, and round-by-round. No C++ involved.

**What it tells us:** predicted TTFT and the best chunk size per cluster and prompt
length, including the low-memory case, before any of it is built.

**Stop or rethink if:** predicted speedup is under about 1.3× for 4K prompts on the
clusters we care about.

### Step 4: a rank 0 only prototype for one round (two to three days)

When the ring needs only one round, workers already do the right thing: they receive,
compute and send in arrival order. So a prototype needs changes on rank 0 only:

1. Embed every chunk and send each one, without waiting.
2. Then receive the returning chunks in order, run rank 0's layer window on each, and
   compute the output for the last.

Run it in the local sandbox (`./penv local`) and on `small-2` with a fixed
`--layer-window` that covers the model in one round.

**What it tells us:**

- Whether the output hash matches the sequential run. This is the real test of the
  exactness argument, including the KV cache question below.
- Whether measured TTFT matches the simulator. If it does, the model can be trusted for
  the multi-round design.

**Commit to the full design if:** hashes match and measured speedup is within about 20%
of the simulator's prediction.

**Status: built, checked on a laptop for output, and measured on a dev cluster of four
separate machines (about 1.44 times faster on a two-chunk prompt, same output). Numbers
for the report still have to come from prod.**

How to use it: set `PRIMA_PIPELINE=1` on rank 0 (`./penv run ... PIPELINE_PROMPT=1`). It
applies when the prompt has more than one chunk and rank 0 has one layer window. Anything
else takes the normal path. The other devices run unchanged code.

Rank 0's log says which path a prompt took: `pipeline: on, sent N chunks ...` or
`pipeline: off for this batch ...`. Check for it before comparing times, because a prompt
that took the normal path looks the same as "pipelining gave no speedup".

What the laptop runs showed (Llama-3.2-1B, CPU, all devices on one machine):

- **Output:** 24 runs, half with pipelining and half without, gave the same output in
  every pair of settings tried: 2 devices (`8,8`) at chunk sizes 256 and 128, and 3
  devices (`5,5,6`) at chunk sizes 128 and 64.
- **Order of work:** the stage timings show rank 0 sending every chunk within about a
  millisecond, and the next device starting each chunk as soon as it finished the one
  before, with almost no waiting.
- **Speed:** only 2% to 14% faster. On one laptop the devices share the same processor,
  so when two of them work at once each one takes 1.5 to 2 times as long per chunk. Two
  unrelated copies of the model run side by side also slowed each other, by about 1.45
  times. The laptop was also busy with other programs during these runs. So these
  numbers say little about a real ring, where each device has its own processor.

What the dev cluster runs showed (2026-11-11, `hetero-4` profile, Llama-3.1-8B Q4_K_M,
`LAYER_WINDOW=12,12,6,2`, a 901-token prompt in two chunks of 512 and 389 tokens,
`TEMP=0 SEED=1`):

| Pair | Prompt time, pipelining off | Prompt time, pipelining on | Speedup |
|---|---|---|---|
| 1 | 230.3 s | 164.5 s | 1.40x |
| 2 | 236.2 s | 161.1 s | 1.47x |
| 3 | 237.8 s | 164.4 s | 1.45x |

- **Output:** the generated text was identical in all six runs.
- **Speed:** about 235 s down to about 163 s. The cost model predicted about 160 s from
  the per-device times of the first unpipelined run, so the measurement is within a few
  percent of the prediction.
- **No slowdown per device:** each device took the same time per chunk with pipelining
  on or off (for example rank 1 took about 52 s for the 512-token chunk both ways). The
  whole gain comes from devices no longer waiting for the first chunk to finish its
  trip. Generation speed did not change.

Limits of these runs:

- They are from a dev environment, so they are a check, not numbers for the report.
- The prompt had only two chunks. More chunks should give a larger gain; not yet run.
- The layer split was set by hand. The automatic split put all 32 layers on rank 0 for
  this prompt, which leaves a ring of one device where pipelining has nothing to do, and
  rank 0 prints no `pipeline:` line in that case.

One note for the timing summary: with pipelining on, `python -m prima_pipeline stages`
counts the time a chunk waits in a device's queue as link time, so its link and ceiling
numbers are wrong for pipelined runs. The per-device compute times are still right.

## Build order

**Status.** Steps A1 to A4 of the implementation plan are built: tagged messages,
per-chunk state on every device, and a rank 0 loop that sends ahead on rings with any
number of rounds. The plan has the test results for each step. Only the one-round
prototype has been run on a cluster so far.

After validation passes:

1. Tagged messages and message-driven workers, with no behaviour change. The output hash
   must stay identical.
2. Rank 0 event loop and per-chunk state for one-round clusters, plus skipping the return
   hop.
3. Round-by-round order for multi-round clusters, tested on `lowmem`.
4. Automatic chunk size from the fitted cost model.
5. Compressed activations, then the pipeline-aware layer split.

## Open questions and risks

- **Output is not always repeatable today.** On a laptop ring of 3 devices and 2 rounds
  (Llama 3.2 1B, `--layer-window 2,3,3`, 901-token prompt, temperature 0, CPU only),
  unmodified `main` printed different generated text in 2 of 60 runs. This branch did
  the same in 4 of 92. A 2-device, 1-round ring matched in all 4 runs, which is too few
  to clear it. The cause is unknown. Until it is found, a hash mismatch in an exactness
  test does not by itself mean pipelining is wrong: repeat each configuration several
  times and compare the most common output.

- **Stale KV cells.** In a pipeline, KV cache cells for a later chunk are allocated
  before an earlier chunk finishes on the same device. They are masked out by position,
  but the mask is added to the attention scores, so a NaN in an unwritten cell would
  still spread. Check that the cache starts zeroed, or clear cells on allocation.
- **Balance.** Halda's split may leave one device dominant. Step 1 measures this.
- **GPU backends.** Compute is asynchronous there; per-chunk buffers need care.
- **Lost prefetch slack.** Disk reads that today hide in idle time become visible in the
  low-memory case. Step 3 estimates this; only a real `lowmem` run confirms it.
- **Prompts over `n_batch`.** The pipeline must span several `llama_decode` calls, or the
  whole prompt must be handed over in one call.
