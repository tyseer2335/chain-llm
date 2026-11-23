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

*About three and a half days, in three parts. This replaces the prototype and is where
the speedup for multi-round rings appears. Revised after A3 was built.*

**The idea.** Rank 0 gets one loop driven by messages, like the workers' loop from A3.
What differs between "pipelining off" and "pipelining on" is only the rule for when rank
0 may send. So there is one loop to test, and the fallback is the same code with the
stricter rule.

#### A4.0 Fix the prototype's one-round check (done)

A bug found on `main` while revising this plan, fixed in the same PR as this revision. The prototype decides "one round" from the number of rank 0's
sub-graphs (`lctx.sched.size() == 3`). That is wrong when rank 0 has layers in only one
round but the model's last layers are on a worker in a second round. On three devices
with `LAYER_WINDOW=2,6,2` and 16 layers, `PRIMA_PIPELINE=1` sends ahead and then stops
with "activation message out of order" (before A2 it would have given wrong output).

The right test is on the layer windows: the ring has one round exactly when the windows
of all devices add up to at least the number of layers. With that test the ring above
falls back, as it should. A4.2 removes this check altogether.

#### A4.1 Rank 0 on the message-driven loop, same order as today (a day and a half)

No change in output or timing. This is the step that moves rank 0 off the old loop.

1. **Chunk table on rank 0.** The same table the workers have, plus per chunk:
   - `out_offset`: where its logits go in the output buffer (the sum of the outputs of
     the chunks before it). Today this is a running count, which only works when chunks
     finish in order.
   - a buffer for the activations rank 0 holds between rounds (`n_tokens * n_embd`
     floats; 67 MB in total for a 4096-token prompt at hidden size 4096).
   - which round it is in, and whether it is finished.

2. **Find every chunk's KV slot first, in chunk order**, with the same steps as today
   (`llama_kv_cache_update`, the "start from 0" check, `llama_kv_cache_find_slot`,
   `kv_self.n`). The cache layout is the same as today. A full cache now fails before
   the ring has been given any work. The embedding graph for a chunk is then built with
   that chunk's own KV position, so the prototype's stand-in KV state is not needed.

3. **The loop.**

   ```
   while some chunk is not finished:
       while the send rule allows a send of (chunk c, round r):
           r == 0: restore c's KV position, build, compute the embedding
           r  > 0: take the activations from c's buffer
           send with tag (c, r);  in_flight += 1
       receive a message (with the timeout below), read its tag (c, r);  in_flight -= 1
       check the tag (see point 5)
       restore c's KV position; build the graph unless it is already built for c
       if r < number of rounds rank 0 has layers in:
           run rank 0's sub-graph for round r
           if that was the model's last layer: run the output head, copy the logits
               to c's out_offset, mark c finished
           else: keep the result in c's buffer; (c, r + 1) is now ready to send
       else:
           the message is the final activations from a worker: unpack it as the
           output embedding, run the output head, copy the logits, mark c finished
   ```

4. **Send rule for today's order** (used in A4.1, and later as the fallback): at most
   one message in the ring; send `(c, r + 1)` as soon as `(c, r)` is back and computed;
   start chunk `c + 1` only when chunk `c` is finished. This must reproduce `main`
   exactly.

5. **Checking tags on rank 0.** Rank 0 can receive from two devices: the last rank, and
   a middle worker that holds the model's last layer and sends on `master_socket`
   (`2,6,2`). Each sender delivers in order, but the two are not ordered against each
   other. So rank 0 must not expect "the next chunk". It accepts any message whose tag
   is a round that chunk was actually sent for and has not come back from, and aborts
   otherwise. Within one round, chunks must still arrive in increasing order; check that
   too.

6. **Prepare while waiting.** As in A3, when rank 0 is about to wait it restores and
   builds for the message it expects first (the oldest one in flight). If a different
   one arrives, it rebuilds. Without this, each chunk pays the build time (about 10 ms)
   after it arrives instead of while it is on its way.

7. **Copying out logits.** The copy is asynchronous today and the next step used to be
   the same chunk's bookkeeping. Now the next step may reset the schedulers for another
   chunk, so synchronize after the copy.

8. **Timeout.** Rank 0 waits forever today if a worker stops. Poll with a timeout
   before each receive and abort with a message that names the chunk and round it was
   waiting for. `PRIMA_RECV_TIMEOUT` in seconds, default 1800, 0 to wait forever. The
   default is long because a low-memory device can take minutes on one chunk.

9. **Scope.** As for workers in A3, the new loop is used for the simple split with
   causal attention. The old loop stays for recurrent models, non-causal attention and
   embedding output, on every rank.

**To check before coding:** what happens when rank 0 has no layers
(`n_layer_window[0] == 0`) on a ring with more than one round. The loop above assumes
every non-final round ends at rank 0. If that case chains differently, it falls back to
the old loop.

**Done when:** with the today's-order rule, output and timings match `main` on every
test ring, pipelining off and on (the prototype still handles one-round rings in this
step), and with the scramble hook on rank 0 as well as on the workers.

**Status: built and checked on a laptop.**

- **What was built.** Rank 0 has the chunk table, every chunk's KV slot is found before
  anything is sent, each chunk has its own activation buffer and a fixed place in the
  logits buffer, and rank 0 handles each returning message by its tag. It prepares for
  the oldest message in the ring while waiting. `PRIMA_RECV_TIMEOUT` works: with a
  worker stopped mid-prompt, rank 0 aborts and names the chunk and round it waited for.
- **Sends were not deferred in this step.** Rank 0 still sent a chunk's next round
  straight after computing it. A4.2 added the send rule and the sends that wait.
- **Rank 0 without layers, or with fewer than three sub-graphs, keeps the old loop.**
  That settles the "to check before coding" point above by falling back.
- **Results.** Same generated text and the same sequence of stage timing records as the
  build before, on every test ring, pipelining off and on, with and without
  `PRIMA_TEST_SCRAMBLE` on every rank. Prompt and generation times are within run-to-run
  noise. With the restore step removed from rank 0 in a throwaway build, the scramble
  test gives wrong output, so it does detect a table that is not used.
- **One odd run.** On `5,5,6` with pipelining off, the new build gave different (but
  sensible) text once in 105 runs, and the build before never in 105. Its logs and timing
  records match a normal run. This is within chance and looks like the unmodified
  system's known wobble on that ring, but a small new problem is not ruled out.
- **Not done.** No cluster run. The within-round order check from point 5 is left for
  A4.2, where more than one message per round can be in the ring.

#### A4.2 Send ahead, flow control, fallback (two days)

1. **Send rule for pipelining.** A message `(c, r)` may be sent when all of these hold:
   - it is ready (`r == 0`, or rank 0 has finished round `r - 1` for chunk `c`);
   - fewer than `depth` messages are in the ring;
   - every chunk's message for round `r - 1` has already been sent;
   - chunk `c - 1`'s message for round `r` has already been sent.

   The last two keep decision 3: every worker sees all of round `r - 1` before any of
   round `r`, and chunks in order within a round. Unlike the first version of this plan,
   rank 0 does not wait for a whole round to come back before starting the next one. It
   sends chunk 0 for round `r + 1` as soon as it is ready and the rule allows, so the
   ring does not run empty between rounds.

2. **Flow control.** `depth` is the most messages that may be out in the ring at once.
   It bounds the memory a slow device can queue (a 512-token chunk at hidden size 4096
   is 8 MB). Read it from `PRIMA_PIPELINE_DEPTH`; default 8. It does not slow anything
   down as long as it is at least the number of devices.

3. **Fallback.** The pipelining rule is used only when all of these hold; otherwise rank
   0 uses the today's-order rule from A4.1:
   - `PRIMA_PIPELINE=1`, more than one device, more than one chunk;
   - token input, one sequence (not server mode with several);
   - the conditions of A4.1 point 9.

   Keep the two log lines from the prototype (`pipeline: on ...` and
   `pipeline: off ...`), with the reason, the number of rounds and the depth. Add a line
   for the case that is silent today: pipelining asked for but the ring has one device.

4. **Remove the prototype code**: the send-ahead block with the stand-in KV state, the
   `pipelined && i == 0` skip, and the one-round check from A4.0.

5. **Stage timing.** Each record already carries its decode, chunk, rank and sub-graph,
   and rank 0 logs a chunk's records when it comes back. With several chunks in flight
   the lines of different chunks are interleaved in the log, and `wait_us` on any device
   now includes time a message spent queued behind others. Tell Track B before merging:
   the summary must group by the `chunk` field, not by line position.

**Tests for A4.2**, on top of the test rings below:
- `2,6,2` with pipelining on (it falls back until A4.2, see A4.0).
- Depth 1, 2 and 8 on a multi-round ring, and a prompt with more chunks than the depth
  (chunk size 64 gives 14 chunks for the laptop prompt).
- A one-chunk prompt, and generation after the prompt.
- The scramble hook on every rank.
- Several runs of each, because the unmodified system already differs about once in 12
  runs on one ring.

**Done when:**
- Output matches the unpipelined run on every test ring, at the rate Track B's
  correctness test accepts.
- One-round rings are as fast as the prototype (about 163 s on the `hetero-4` case in the
  design doc).
- A multi-round ring is faster than unpipelined, and within about 20% of what the cost
  model predicts from its stage timings.
- With `PRIMA_PIPELINE` unset, output and timings match `main`.

**Status: built, checked on a laptop, and run on a dev cluster of four machines.**

- **What was built.** Rank 0 sends ahead on any ring with the send rule above and
  `PRIMA_PIPELINE_DEPTH`. Sends that have to wait keep their activations and their shape
  in the chunk table. The prototype and its one-round check are gone. A worker now
  guesses the next message in round order as well, so it still prepares while waiting.
- **Fallback.** With a multi-chunk prompt and `PRIMA_PIPELINE=1`, rank 0 prints either
  `pipeline: on, N tokens in chunks of up to M, R rounds, depth D` or
  `pipeline: off ... (reason)`. Reasons: one device, a model or layer split that uses the
  old loop, embedding input, more than one sequence or positions that do not go up. In
  the normal order a chunk gets its KV slot when it starts, as before; slots are taken up
  front only when pipelining.
- **Stage timing.** Records are now printed sorted by decode and chunk, so each chunk's
  records are together and in ring order, exactly as without pipelining. The summary
  tool reads a pipelined log without changes. What it calls link time now includes the
  time a message waited in a busy device's queue, and the parts add up to more than the
  prompt time because devices overlap. The summary now marks a pipelined log, labels its
  link times as including queueing, and leaves out the speedup ceiling.
- **Output.** Laptop, Llama-3.2-1B, 834 tokens. Rings `8,8`, `5,5,6`, `2,3,3`, `2,2,2`
  and `2,6,2`; chunks of 256 (4 chunks) and of 64 (14 chunks); depth 1, 2, 3, 4 and 8;
  with and without the scramble hook on every rank; a one-chunk prompt. Pipelining on
  gave the same text as off in 82 of 83 runs; off gave the same text in 54 of 54.
- **The one different run** was `5,5,6`, 14 chunks, depth 8: a sensible sentence, not
  garbage. The same setup then gave the normal text 12 times out of 12. This is the same
  ring and the same kind of deviation seen before with the old code, at a rate too low
  to compare from this many runs. The cause is still unknown.
- **Speed on the laptop** (mean of 4 runs, chunks of 256; all devices are the same
  machine, so this shows direction only):

  | Ring | Rounds | Off, ms | On, ms | Speedup |
  |---|---|---|---|---|
  | `8,8` | 1 | 3585 | 3019 | 1.19 |
  | `5,5,6` | 1 | 3476 | 2791 | 1.25 |
  | `2,3,3` | 2 | 3640 | 2663 | 1.37 |
  | `2,2,2` | 3 | 3684 | 2630 | 1.40 |
  | `2,6,2` | 2 | 3532 | 3074 | 1.15 |

  The three multi-round rings fell back before this step.
- **Timeout** checked with pipelining on: with a worker stopped mid-prompt, rank 0
  aborts and reports how many messages were in the ring.
- **Dev cluster** (`hetero-4`, four separate machines, Llama-3.1-8B Q4_K_M, 32 layers,
  an 833-token prompt in two chunks of up to 512, 18 generated tokens):

  | Layer split | Rounds | Off, s | On, s | Speedup |
  |---|---|---|---|---|
  | `12,12,6,2` | 1 | 213.8, 199.8 | 136.8, 156.5 | 1.41 |
  | `6,6,3,1` | 2 | 206.2, 213.0 | 140.5, 146.6 | 1.46 |

  All eight runs gave the same generated text. Each device's own compute time is the
  same with pipelining off and on (two-round split: rank 0 74.3 s and 75.8 s, rank 1
  64.6 s and 64.8 s, rank 2 42.2 s and 42.0 s, rank 3 22.5 s and 22.4 s); what changes is
  how long devices wait. Generation speed is unchanged (450 to 478 ms per token). The
  one-round result matches the prototype (235 s to 163 s, 1.44 times). The two-round
  split fell back before this step.
- **Limits of the cluster run.** Dev only, two runs per case, two chunks, hand-set
  layer splits, CPU only. Numbers for the report still have to come from prod. The
  comparison with the cost model's prediction has not been done.
- **Not done.** GPU is untested. The `lowmem` profile was run in A5, below.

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
instead of once per chunk, and prompt time is lower than unpipelined. Met on prod with
steps 1 and 2 left out; see the cluster result at the end of this section.

**Measured before building it (laptop).** To find out whether steps 1 and 2 are needed,
we first measured what the A4 engine reads from disk when memory is short.

- **How.** `infra/local/lowmem-test.sh`: three containers on one laptop, Llama-3.2-1B,
  `LAYER_WINDOW=2,2,2` (three rounds), a 926-token prompt in 15 chunks of 64. Each worker
  runs three slices of two layers, 74 MB each and 222 MB in total, and needs about 170 MB
  besides the weights. The workers' memory limit (`RAM=`) is what we vary. Each rank reads
  its own copy of the model, and the page cache is emptied before the ring starts.
  Without both, weights cached by one container are not charged to another one that
  uses them, and the limits do not hold (see the note below). Disk reads come from each
  container's cgroup counters, and with stage timing from the device's own count
  (`read_kb` in each `stage_timing:` record, new in this step). The two agree within 3%.
- **Results** (rank 1; rank 2 is similar; three prompts after a warm-up):

  | Worker memory | Room for weights | Off: read per prompt | On: read per prompt |
  |---|---|---|---|
  | 1 GB | all three slices | 0 | 0 |
  | 360 MB | about 2.5 slices | 1.6 to 1.7 GB | |
  | 280 MB | about 1.4 slices | 3.25 GB (all of it, every chunk) | 0.22 GB (once) |
  | 260 MB | just over one slice | | 0.22 GB (once) |
  | 240 MB | under one slice | 3.29 GB | 1.4 to 1.7 GB |
  | 220 MB | about half a slice | | 2.5 to 3.4 GB |

- **What this shows.**
  - The round-by-round order from A4 already reads each slice once per prompt, as long
    as a device has room for one slice. The normal order needs room for all of a
    device's slices, or it reads them again for every chunk: 15 times as much here.
  - Prefetching the next round's slice after every chunk did not cause extra reads at
    any limit we tried. With stage timing, the reads after chunk 0 are 6% to 18% of the
    total with pipelining on (the next slice read early) and 93% with it off (the same
    slices read again).
  - Turning prefetch off altogether (`PREFETCH=0`) changed nothing either. Pipelining on
    at 260 MB: 213 to 220 MB read in 6.1 to 6.2 s without prefetch, 217 to 229 MB in 6.0
    to 6.2 s with it. At 240 MB both read 1.6 to 2.8 GB. Off at 280 MB: 3.24 GB without
    and 3.25 GB with it, 45 to 48 s both ways. So moving the prefetch to round ends
    (step 1) or releasing the finished slice (step 2) cannot reduce disk reads here. They
    may still matter for time on the cluster, where disk reads are slower and limited.
  - With less room than one slice, pipelining reads parts of the slice again for every
    chunk too. Smaller windows (more rounds) would fix that. So with pipelining, the
    memory a device needs is one round's window, not all of its layers, and the layer
    split could use that.
  - Output: identical in all runs, off and on, old and new build.
- **Times are not for the report.** Pipelining on took 5.6 to 6.1 s and off 46 to 48 s
  at 280 MB, but disk reads here hit a VM disk that macOS caches, and off spends most of
  its time between devices, not computing (rank 1 computes for 6.6 s of 47 s). That is
  not explained yet. It is not dropped packets (no TCP retransmissions). The cluster has
  to give the time numbers.
- **Note for the cluster run (step 3).** `./penv bench` restarts the containers for every
  run, and nothing empties the page cache. Weights cached during the previous run stay
  charged to the old container, so the next one can use them without its memory limit
  applying. On `lowmem` (2 to 8 GB of real memory per node) that makes the profile less
  short of memory than it says after the first run. `COLD=1` on `./penv run` and
  `./penv bench` empties each node's page cache before its container starts, and the
  run gets the `cold_cache` flag in the database. Use it for every `lowmem` run.
- **In the database.** With `STAGE_TIMING=1`, each `run_devices` row now has the device's
  prompt totals: `prefill_compute_ms`, `prefill_wait_ms`, `prefill_prefetch_ms`,
  `prefill_disk_read_mb` and `prefill_majflt`. Fixed layer splits also get `rounds`.

**Cluster result (prod, `lowmem`, 23 November).** This meets the "done when" above.

- **How.** Prod brought up with `PROFILE=lowmem`: four machines with memory limits of
  1.5 GB, 1 GB, 1 GB and 768 MB. Llama-3.1-8B Q4_K_M (32 layers of about 130 MB),
  `LAYER_WINDOW=2,2,2,2` (four rounds), so each device has 8 layers (about 1 GB) but
  needs only 2 per round. The 1024-token synthetic prompt in 8 chunks of 128, 8 generated
  tokens, `COLD=1`, stage timing on. Three runs each way, off and on alternated. Image
  `inputs-4cc8e75b8b6b3afb` (`main` at `a612399`), built on a laptop because CI was not
  running:

  ```
  ./penv bench ENV=prod PROMPT_SET=synthetic/v1 LENGTHS=1024 REPEAT=1 N_PREDICT=8 \
      LAYER_WINDOW=2,2,2,2 UBATCH=128 COLD=1 STAGE_TIMING=1 PIPELINE_PROMPT=0   # then 1
  ```

- **Prompt time.** Off 400.2 s (399.9 to 400.5), on 130.3 s (130.1 to 130.5): **3.07 times**
  faster. On `hetero-4`, where memory is not short, pipelining gave 1.41 to 1.46 times.
- **Per device** (mean of three runs; reads are the lowest and highest of the three):

  | Rank (memory) | Off: read | On: read | Off: compute, waiting | On: compute, waiting |
  |---|---|---|---|---|
  | 0 desktop (1.5 GB) | 1.4 GB | 1.4 GB | 61.0 s, 339.1 s | 62.6 s, 67.6 s |
  | 1 laptop1 (1 GB) | 4.9 to 5.5 GB | 0.96 to 0.98 GB | 84.2 s, 304.5 s | 65.3 s, 34.7 s |
  | 2 laptop2 (1 GB) | 5.5 to 5.9 GB | 0.97 to 0.99 GB | 95.6 s, 296.2 s | 75.4 s, 26.9 s |
  | 3 phone (768 MB) | 7.5 to 7.7 GB | 0.97 to 1.0 GB | 150.7 s, 246.0 s | 120.8 s, 6.2 s |

- **What this shows.**
  - With pipelining each worker reads its 8 layers once per prompt (about 1 GB). Without
    it, the workers read them 5 to 8 times over the 8 chunks. Rank 0 reads its layers,
    the embeddings and the output layer once either way, because they fit in 1.5 GB.
  - The time saved is mostly waiting. With pipelining off, every device waits 250 to
    340 s. With it on, the phone (the slowest device, one CPU) is busy for 121 of the
    130 s. Workers also compute less with pipelining on (84 s to 65 s on rank 1), because
    time spent waiting for the disk inside a layer counts as compute.
  - The same generated text in all six runs.
  - Generation is just as slow both ways (17.6 s per token off, 17.8 s on). Each new token
    runs through all four rounds, and a device's slices do not fit in memory together.
    Pipelining only changes the prompt.
- **Steps 1 and 2 are not needed, so we did not build them.** Prefetch took no
  measurable time on any device, and the pipelined ring is limited by the phone's
  compute. Prefetching only at round ends or releasing the finished slice has nothing
  left to save here, and on the laptop neither could reduce reads. They might matter on
  a ring where one round's slice only just fits in a device's memory.
- **Limits.** One prompt length, one layer split, one chunk size, three runs each way,
  CPU only. The runs are in prod's database (`cluster = 'lowmem'`, flag `cold_cache`) and
  in the `speedup_vs_baseline` view.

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
| `lowmem` on prod | `2,2,2,2` | 4 | A5 only |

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
