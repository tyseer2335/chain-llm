<!-- Moved out of the top-level README, unchanged, so the README stays readable for newcomers.
     It records how the work was split while the engine was being built. -->

# Work plan: who did what

Two people work on the research changes, on two tracks that touch different files. One builds the pipelining. The other builds what we need to measure it and to show the output is still correct.

| Track | Owner | Main files |
|---|---|---|
| **A. Pipelining engine** | _name to fill in_ | `src/llama.cpp` |
| **B. Measurement, testing and cluster** | _name to fill in_ | `penv`, `infra/`, `pipeline/`, later `common/common.cpp` |

The design, the cost model and the checks behind this plan are in `docs/pipelining-design.md` (added in [PR #20](https://github.com/UofT-CSC490-F2026/prima-batched/pull/20), together with the per-stage timing that Track B uses). The step-by-step plan for Track A, with the test results of each step, is in `docs/pipelining-implementation-plan.md`.

## Track A: pipelining engine

Tasks are in order. Each one builds on the one before. All five are done and in `main`.

1. ✅ **Rank 0 prototype** ([#22](https://github.com/UofT-CSC490-F2026/prima-batched/pull/22)). Rank 0 sends every chunk into the ring without waiting for the previous one to come back. It only covered rings where each device runs its layers once, and has since been replaced by task 4.
2. ✅ **Tagged messages** ([#23](https://github.com/UofT-CSC490-F2026/prima-batched/pull/23)). Each message carries a chunk number and a lap number, and every device checks them.
3. ✅ **Per-chunk state** ([#24](https://github.com/UofT-CSC490-F2026/prima-batched/pull/24) for the workers, [#26](https://github.com/UofT-CSC490-F2026/prima-batched/pull/26) for rank 0). Each device keeps a table of chunks, with each chunk's place in its KV cache, and handles every message by its tag. No device assumes an order any more.
4. ✅ **Send ahead on any ring, flow control and fallback** ([#27](https://github.com/UofT-CSC490-F2026/prima-batched/pull/27)). Rank 0 sends lap by lap, in chunk order within a lap, with at most `PRIMA_PIPELINE_DEPTH` messages (default 8) in the ring. When pipelining cannot apply it uses the normal order and logs why. If no message arrives for `PRIMA_RECV_TIMEOUT` seconds (default 1800), rank 0 stops with an error.
5. ✅ **Low-memory rings** ([#30](https://github.com/UofT-CSC490-F2026/prima-batched/pull/30), [#31](https://github.com/UofT-CSC490-F2026/prima-batched/pull/31), [#32](https://github.com/UofT-CSC490-F2026/prima-batched/pull/32)). The lap-by-lap order from task 4 already means a device needs only one slice of layers at a time, and measurement showed no engine change was needed. On prod with the `lowmem` profile (Llama-3.1-8B, four laps, a 1024-token prompt in 8 chunks), each worker read its layers once per prompt (about 1 GB) instead of 5 to 8 times, and prompt time fell from 400 s to 130 s (3.07 times), with the same output. The planned changes to prefetch and release had nothing left to save, so they were not built. What was added: per-device disk reads in the stage timing and the database, `COLD=1` so memory limits hold from run to run, and `UBATCH=` to set the chunk size. Details are in the plan (A5).

**Results so far.** On a dev cluster of four machines (`hetero-4`, Llama-3.1-8B, an 833-token prompt in two chunks), pipelining gave the same generated text in every run and cut prompt time from about 207 s to 147 s (1.41 times) on a one-lap layer split and from about 210 s to 144 s (1.46 times) on a two-lap split. These are dev numbers from two runs per case. On prod with low memory (`lowmem`, see task 5), it cut prompt time from 400 s to 130 s (3.07 times, three runs each way), because without pipelining the devices re-read their layers from disk for every chunk. Numbers for the report on `hetero-4` still have to come from prod (Track B, tasks 3 and 4).

**Known gaps.** Only two chunks have been run on a cluster, because the chunk size cannot be set there yet (Track B, task 1). Layer splits were set by hand. Nothing has been run on a GPU. On a laptop, one pipelined run in 83 gave different text, on a ring where the unmodified system also does this now and then; see "Why the output isn't always repeatable" below.

## Track B: measurement, testing and cluster

Tasks 1 to 3 run against the unmodified system, so they can start right away.

1. **`PRIMA_UBATCH` setting and chunk-size sweep.** Every device must use the same chunk size (`-ub`) or the ring hangs. The setting exists now (`UBATCH=64` on `./penv run`, `./penv bench` and `./penv local start` sets it on every node). What is left is the sweep: run the same prompt at chunk sizes 32, 64, 128, 256 and 512 with `STAGE_TIMING=1`. The result is the fixed cost per chunk on each device and the chunk size Track A should use.
2. **Correctness test.** A script that runs a prompt several times on the old and the new build and compares the outputs. The unmodified system already gives a different output in about 3% of runs at temperature 0, so the test compares mismatch rates, not single runs.
3. **AWS cluster and baseline.** Apply the prod Terraform, then run the stage timing on the real rings. This gives the baseline numbers and the speedup limit for each ring.
4. **Benchmarks.** Store stage timings in the database and report time-to-first-token before and after, across prompt lengths and rings. The "before" half can be done early. The "after" half needs Track A's prototype.
5. **Layer split tuned for pipelining.** Today's split (`assign_layers_to_device` in `common/common.cpp`) minimises the total work across devices. Pipelining is limited by the slowest device, so a split that balances the devices should do better. This can be written at any time but only shows a gain once pipelining works.

## Where the tracks meet

| Track A needs | From Track B | When |
|---|---|---|
| The chunk size to use | Task 1, the sweep | Before the prototype's final numbers. Use 256 until then. |
| A pass/fail check on the output | Task 2, the correctness test | When the prototype first runs |
| Real before/after numbers | Tasks 3 and 4 | After the prototype works locally |

Two rules keep the tracks from colliding:

- **Only Track A edits the processing loop** (`llama_decode_internal` in `src/llama.cpp`) until the prototype is merged. It is merged now, so say so before a larger change there.
- **Agree before changing the `stage_timing:` log lines.** The line format has not changed. With pipelining, chunks overlap, and each chunk's lines are still printed together and in ring order, so Track B's summary (`python -m prima_pipeline stages`) reads a pipelined log. But the link times it reports now include the time a message waited in a busy device's queue, and its parts add up to more than the prompt time. For a pipelined log the summary now says so and leaves out the speedup ceiling, which only means something for a run without pipelining.

## Not assigned yet

- **Compressed activations.** This doesn't depend on pipelining. Whoever is free first takes it, most likely Track B after the "before" benchmarks.
- **Why the output isn't always repeatable.** Only needed if the correctness test can't tell our bugs apart from the mismatch that already exists. While building Track A it showed up four times on a laptop, always on the three-device ring with `LAYER_WINDOW=5,5,6` and always as a different but sensible sentence: twice with pipelining off (before and after the rank 0 rewrite) and twice with it on (once with the prototype, once with the final engine). It has not shown up on the cluster. Nobody has looked for the cause yet.
