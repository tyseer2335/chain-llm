# Pipelining engine: implementation plan (Track A)

This is the code-level plan for Track A tasks 2 to 5 in the README work plan. The design
and the reasons behind it are in [pipelining-design.md](pipelining-design.md). This file
says what to change in `src/llama.cpp`, in what order, and how to tell each step is done.

All line numbers are for the prototype branch (`feat/rank0-pipeline-prototype`) and will
drift. Function names are the stable reference.

## Contents

- [Where we are](#where-we-are)
- [What the code does today](#what-the-code-does-today)
- [Three decisions](#three-decisions)
- [Steps](#steps)
  - [A2. Tagged messages](#a2-tagged-messages)
  - [A3. Workers follow the tag](#a3-workers-follow-the-tag)
  - [A4. Rank 0 loop, flow control and fallback](#a4-rank-0-loop-flow-control-and-fallback)
  - [A5. Low-memory rings](#a5-low-memory-rings)
- [Test rings](#test-rings)
- [What Track B needs from this](#what-track-b-needs-from-this)
- [Risks and things to check](#risks-and-things-to-check)
- [Not in this plan](#not-in-this-plan)

## Where we are

A1, the rank 0 prototype, is done. On a dev cluster of four machines it cut prompt time
from about 235 s to about 163 s on a two-chunk prompt, with the same output. It only
works when every device runs its layers once (one round). The steps below remove that
limit and replace the prototype with the real loop.

## What the code does today

Everything is in `llama_decode_internal` (about line 18311). Rank 0 and the workers run
the same function.

- **One call handles one batch.** Rank 0 sends a meta message around the ring
  (`llama_send_meta`) with the positions and sequence ids for the whole batch. Each
  worker receives it, forwards it, and splits the batch into chunks the same way rank 0
  does (`sbatch.split_simple(n_ubatch)`). So every device already knows where each chunk
  starts and ends.
- **Chunk loop outside, round loop inside.** For each chunk a device finds a place in
  the KV cache (`llama_kv_cache_find_slot`), resets its schedulers, builds the graph for
  all of its sub-graphs (`llama_build_graph`), and then loops over the sub-graphs: wait
  for activations, compute, send. A worker has one sub-graph per round. Rank 0 has the
  embedding, one sub-graph per round, and the output head.
- **Rank 0's layers come last in each round.** `this_layer_is_mine` starts counting at
  rank 1. A round is: rank 1, rank 2, ..., last rank, rank 0. If the model's last layer
  lands on a worker, that worker sends straight to rank 0 on `master_socket`.
- **Messages carry no identity.** `llama_send_tensors` sends the activations and the
  positions, plus the timing records when stage timing is on. A device assumes the next
  message is for the chunk and round it is currently on.
- **One set of buffers.** The chunk's small arrays and its activation buffers live in
  `lctx.sbatch` and are reused by the next chunk. The graph lives in one metadata buffer
  (`lctx.buf_compute_meta`) that the next build overwrites.
- **Attention reads the cache by cell, not by chunk.** The graph writes this chunk's keys
  and values at `kv_self.head` and attends over cells `0` to `kv_self.n`. The mask
  (`llama_set_inputs`) hides every cell whose position is later than the token's.

That last point is what makes the reordering safe: a cell that belongs to a later chunk
is hidden from an earlier chunk whether or not it has been filled in.

## Three decisions

These settle the points the design doc left open.

**1. Rebuild the graph for each chunk and round. Do not keep one graph per chunk.**
Keeping a graph alive needs its own metadata buffer and its own scheduler memory for
every chunk in the ring, and that memory grows with the chunk size. Rebuilding costs
about 10 ms
(the measured `prep_us`), against tens of seconds of compute per chunk. So the only state
kept per chunk is small: its token slice and its place in the KV cache.

**2. Keep each chunk's KV position in a small table, filled in chunk order.**
For each chunk we save the `kv_self.head` and `kv_self.n` it got the first time it was
seen, and put them back before every later round. Chunks are first seen in order, so the
cache ends up laid out exactly as it is today, and each graph has exactly the shapes it
has today. This is what keeps the output bit-for-bit the same.

**3. Round loop outside, chunk loop inside, with ordinary blocking receives.**
Rank 0 sends every chunk for round 0, and only starts sending round 1 after round 0 is
fully sent. Every link is first-in first-out, so every worker then sees all of round 0
before any of round 1. That gives the round-by-round order the low-memory case needs
without polling, extra threads, or any scheduling logic on the workers. With one round
it is the same as the prototype.

## Steps

Each step is one PR and leaves `main` working. Steps A2 and A3 must not change the
output or the timing at all.

### A2. Tagged messages

*About half a day. No behaviour change.*

Add a small header to every activation message:

```cpp
struct chunk_tag {
    uint32_t version  = 1;
    uint32_t chunk_id = 0;  // index of the chunk in this llama_decode call, from 0
    uint32_t round_id = 0;  // which round's layers the receiver should run, from 0
    uint32_t n_tokens = 0;
    int32_t  pos_0    = 0;  // position of the chunk's first token
    uint32_t flags    = 0;  // bit 0: last chunk of the batch
};
```

- **Send:** in `llama_send_tensors`, add it as one more three-part entry with the key
  `"tag"`, next to `"sub_gf_out"`, `"inp_pos"` and `"stage_t"`.
- **Receive:** in `llama_recv_tensors`, read it into an optional out-parameter. The
  receive loop already skips keys it does not know.
- **Who sets it:** rank 0 sets `round_id = 0` when it sends the embedding, and
  `round_id = r + 1` when it sends on after its own layers for round `r`. A worker passes
  the tag on unchanged.
- **Check, do not act:** each device compares the tag with the chunk and round it thinks
  it is on, and stops with a clear error if they differ.
- **Stage timing:** put the chunk id in the `reserved` field of `stage_time`, so rank 0
  logs the chunk a record belongs to instead of its own loop counter.

**Done when:** the output hash and the stage timings match `main` on every test ring, and
the check never fires.

### A3. Workers follow the tag

*About two days. No behaviour change while rank 0 still sends in today's order.*

This is README task 3, "per-chunk state on the workers". After it, a worker handles
chunks in whatever order rank 0 chooses.

1. **Chunk table.** A table local to the `llama_decode_internal` call (as built; it
   does not need to outlive the call):

   ```cpp
   struct chunk_state {
       uint32_t offset = 0, n_tokens = 0;   // slice of the batch
       int32_t  n_outputs = 0;
       bool     has_slot  = false;
       uint32_t kv_head = 0, kv_n = 0;      // set the first time the chunk is seen
       std::vector<llama_pos>    pos;       // copies of the chunk's small arrays
       std::vector<int32_t>      n_seq_id;
       std::vector<llama_seq_id> seq_id;
       std::vector<int8_t>       output;
   };
   std::vector<chunk_state> chunks;
   ```

   Fill it once per call, right after `sbatch.from_batch`, by splitting the whole batch
   in one pass and copying each chunk's arrays. One pass matters: `sbatch.out_ids` is
   filled as chunks are split and must be filled exactly once.

2. **Split receive from unpack.** `llama_recv_tensors` copies straight into the current
   chunk's buffer, but now the chunk is not known until the tag is read. Change it to
   receive the message, read the tag, and only then copy into the buffer.

3. **Message-driven loop for workers** (`my_rank != 0`), replacing the chunk and
   sub-graph loops:

   ```
   left = n_chunks * (number of sub-graphs on this device)
   kv_next = kv_self.head
   while left > 0:
       receive a message, read its tag (chunk c, round r)
       if chunk c has no slot yet:
           kv_self.head = kv_next
           do what the loop does today: llama_kv_cache_update, the "start from 0"
           heuristic, llama_kv_cache_find_slot, compute kv_self.n
           save kv_self.head and kv_self.n in chunks[c]
           kv_next = kv_self.head + n_tokens   (wrap to 0 at the end, as today)
       else:
           kv_self.head, kv_self.n = saved values for chunk c
       make a ubatch that points at chunks[c]'s arrays
       reset the schedulers, build the graph, allocate sub-graph r
       set inputs, compute sub-graph r, copy the result out
       send it on with the same tag (to rank 0 on master_socket if it is the last layer)
       left -= 1
   kv_self.head = kv_next;  kv_self.n = value for the last chunk
   ```

4. **Prefetch.** Today a device asks the system to load its next sub-graph's weights
   after each send (`manage_graph_tensors`). Keep that only when the next message will
   need a different sub-graph: in today's order that is every time, in round order it is
   only after the last chunk of a round. Until rank 0 changes order (A4) this is the same
   as today.

**Done when:** with rank 0 unchanged, the output hash and timings match `main` on every
test ring, including the three-round ring.

**Status: built and checked on a laptop.** Same output as before in 63 runs (the five
test rings, pipelining off and on where it applies, three repetitions, with and without
the test hook below), and the same number of stage timing records.

- **Test hook.** With `PRIMA_TEST_SCRAMBLE=1` set on a worker, it leaves the KV position
  wrong and throws its graph away after every message. The output is then only right if
  each chunk's state is put back from the table. With the restore step removed in a
  throwaway build, this test gives wrong output, so it does detect the failure.
- **Kept from today's loop.** A worker still prepares the chunk it expects next while
  the message is on its way, so times are unchanged when chunks go round one at a time.
  If a different chunk arrives, it is prepared when its tag is read.
- **Not done here.** All sub-graphs are still allocated on each build, not only the one
  for the round. Prefetch still asks for the next sub-graph after every send (step 4
  above is left for A4 and A5). No cluster or low-memory run yet.

### A4. Rank 0 loop, flow control and fallback

*About three days. This replaces the prototype and is where the speedup for multi-round
rings appears.*

1. **Rank 0 uses the chunk table too**, with one addition: a buffer per chunk for the
   activations it holds between rounds (`n_tokens * n_embd` floats). For a 4096-token
   prompt at hidden size 4096 that is 67 MB in total.

2. **Find every chunk's KV slot before sending anything**, in chunk order. The cache
   layout is the same as today. A full cache now fails before the ring has been given
   any work, instead of part-way through the prompt.

3. **The loop**, when pipelining is on:

   ```
   for round r in 0 .. n_rounds - 1:
       sent = 0;  back = 0
       while back < n_chunks:
           if sent < n_chunks and sent - back < depth:
               send chunk `sent` for round r
                   (r == 0: compute the embedding first; else: from its buffer)
               sent += 1
           else:
               receive a message; its tag must be (chunk `back`, round r)
               top up: send more chunks while sent - back - 1 < depth
               restore chunk `back`'s KV position, build the graph
               if rank 0 has layers in round r: run them
               if that was the model's last layer (or the worker sent the final output):
                   run the output head and copy out the logits, as today
               else:
                   store the result in the chunk's buffer for round r + 1
               back += 1
   ```

   Sending comes before receiving, so the ring is filled before rank 0 starts on its own
   layers. The "top up" line keeps the ring fed while rank 0 is busy computing.

4. **Flow control.** `depth` is the most chunks that may be out in the ring at once. It
   bounds the memory a slow device can queue (a 512-token chunk at hidden size 4096 is
   8 MB). Read it from `PRIMA_PIPELINE_DEPTH`; default 8. It does not slow anything down
   as long as it is at least the number of devices.

5. **Fallback.** Pipelining is used only when all of these hold; otherwise rank 0 sends
   in today's order, which workers still handle because they follow the tag:
   - `PRIMA_PIPELINE=1`, more than one device, more than one chunk;
   - token input, one sequence (not server mode with several);
   - causal attention, not a recurrent model, no embedding output.

   Keep the two log lines from the prototype (`pipeline: on ...` and
   `pipeline: off ...`), with the reason and the number of rounds. Add a line for the
   case that is silent today: pipelining asked for but the ring has one device.

6. **Remove the prototype code**: the send-ahead block with the stand-in KV state, and
   the `pipelined && i == 0` skip.

**Done when:**
- Output matches the unpipelined run on every test ring, at the rate Track B's
  correctness test accepts.
- One-round rings are as fast as the prototype (about 163 s on the `hetero-4` case in the
  design doc).
- A multi-round ring is faster than unpipelined, and within about 20% of what the cost
  model predicts from its stage timings.
- With `PRIMA_PIPELINE` unset, output and timings match `main`.

### A5. Low-memory rings

*About two days, mostly measurement.*

After A4 the order is already round by round, so each device needs one slice of layers in
memory at a time. What is left is making sure memory behaves that way.

1. **Prefetch at round boundaries only** (from A3 step 4), and check with stage timing
   that `post_us` drops to near zero for all but the last chunk of a round.
2. **Release the finished slice.** After the last chunk of round `r`, tell the system the
   weights for round `r` are no longer needed, before asking for round `r + 1`. Check
   whether `manage_graph_tensors` can do this with a "don't need" advice; today it is
   only called with "will need".
3. **Run on the `lowmem` profile**, pipelining off and on, and compare prompt time and
   disk reads per device.

**Done when:** on `lowmem`, each device reads each slice of layers once per prompt
instead of once per chunk, and prompt time is lower than unpipelined.

## Test rings

Run every step on all of these. The first five run on a laptop with Llama-3.2-1B (16
layers); use a prompt of at least four chunks. Windows are listed in rank order, and
rank 0's layers come last in each round.

| Ring | Layer windows | Rounds | What it covers |
|---|---|---|---|
| 2 devices | `8,8` | 1 | The simplest case |
| 3 devices | `5,5,6` | 1 | Rank 0 owns the last layer |
| 3 devices | `2,3,3` | 2 | Two rounds, even |
| 3 devices | `2,2,2` | 3 | Three rounds; the last one is partial, so rank 0 has no layers in it and gets the final output directly |
| 3 devices | `2,6,2` | 2 | The last layer is on rank 1, a middle device, so the final output reaches rank 0 on `master_socket` |
| `hetero-4` on dev | `12,12,6,2` | 1 | Real machines; compare with the prototype's numbers |
| `lowmem` on dev | automatic | several | A5 only |

For each ring, compare pipelining off and on at chunk sizes 64 and 256, and also check a
prompt of exactly one chunk (must take the normal path).

## What Track B needs from this

- **The tag changes nothing they read** until A4. From A2 on, each `stage_timing:` record
  can carry its chunk id; agree the log format with Track B before changing the line, as
  the README rule says.
- **Queue time.** Once chunks overlap, a chunk waits in a device's queue, and
  `python -m prima_pipeline stages` counts that wait as link time. The fix belongs with
  the summary, but it needs A4 merged to test against.
- **Correctness test.** A3 and A4 both lean on it. If it is not ready, fall back to
  comparing output hashes by hand over several runs, as was done for the prototype.

## Risks and things to check

- **Output is not always repeatable today.** The design doc records a mismatch in about
  3% of runs on the unmodified system with three devices and two rounds. That is exactly
  the kind of ring A3 and A4 are tested on, so a single mismatch proves nothing either
  way. Compare rates.
- **Graph buffer size on many-round rings.** `buf_compute_meta` is sized for
  `ceil(n_layer / n_window_sum)` graphs, but both numbers are integers, so the division
  rounds down before `ceil` runs, and rank 0's embedding and output graphs are not
  counted. It works today because the buffer has slack. A ring with many rounds or a
  partial last round (`2,2,2` on 16 layers) could run out; if a build fails with an
  out-of-memory-pool error on such a ring, look here first. This is an existing problem,
  not one this plan adds.
- **Allocating one sub-graph of a built graph.** Today every sub-graph is allocated for
  every chunk. A3 allocates only the one being run. If the scheduler objects, allocate
  them all as today; the cost is small.
- **Two senders into rank 0.** Rank 0's receive socket takes messages from the last rank
  and from whichever worker holds the last layer. ZeroMQ does not order messages across
  two senders. The round order means only one of them is sending at a time, and the tag
  check will catch it if that is ever wrong.
- **GPU backends are untested.** Every ring we run is CPU only.
- **Stopping mid-prompt.** A worker that is waiting for a message waits forever, as it
  does today. This plan does not make that better or worse.

## Not in this plan

- Skipping the return trip for chunks whose output is not needed (a "smaller win" in the
  design doc). It saves one 8 MB transfer per chunk and can be added after A4.
- Choosing the chunk size automatically, the layer split tuned for pipelining, and
  compressed activations. The first two are Track B; the third is unassigned.
