#!/usr/bin/env bash
# prod-bench.sh: the production benchmarks the final report still needs, and no more.
#
#   infra/prod-bench.sh plan                 what runs, how long, what it costs (no AWS)
#   infra/prod-bench.sh inmem                1. 8B in-memory result on prod (replaces the dev numbers)
#   infra/prod-bench.sh chunks               2. baseline chunk-size check (experiments.tex:15)
#   infra/prod-bench.sh qwen32b              3. 32B model, prompt-length sweep, weights streamed from disk
#   infra/prod-bench.sh results              print the report tables from prod's database
#   infra/prod-bench.sh all                  inmem, chunks, qwen32b, results
#
# Needs: prod already running (./penv prod-start) on the hetero-4 profile, and a machine
# where ./penv doctor passes and prod commands work (README: Team member setup, steps 1-3).
# DRY_RUN=1 prints the ./penv commands instead of running them. REPEAT=n overrides the
# repeats of a stage. Every run goes to prod's database tagged with its image.
#
# Off and on runs alternate (rep 1 off, rep 1 on, rep 2 off, ...) so a flex/t3 instance
# slowing down mid-session hits both systems, and a stage stopped early still has pairs.
#
# Deliberately left out, to keep AWS costs down:
#   - prompts of 4K-16K tokens: a 16K prompt is over an hour per run without pipelining
#   - chunk sizes 32 and 64: tiny chunks only make the baseline slower; 128/256/512 bracket it
#   - the lowmem profile at other lengths: switching profile redeploys shared prod, and the
#     32B stage already streams weights from disk on every device (the same regime)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

LLAMA8B="llama3.1-8b"   # the report's model (Llama-3.1-8B-Instruct, Q4_K_M)
# No ~30B Llama 3 exists. Qwen2.5-32B-Instruct is the 30B-class model prima.cpp's paper
# runs, at the same 4-bit quantization (Q4_K_M) and from the same GGUF publisher as our
# 8B. 64 layers, ~19.9 GB, so it cannot fit in hetero-4's 15 GB and streams from disk.
QWEN32B="bartowski/Qwen2.5-32B-Instruct-GGUF:Qwen2.5-32B-Instruct-Q4_K_M.gguf"
SET="synthetic/v1"

pe() {  # run (or print) one ./penv command against prod
    if [[ -n "${DRY_RUN:-}" ]]; then printf '  ./penv'; printf ' %s' "$@" ENV=prod; echo
    else ./penv "$@" ENV=prod; fi
}
say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

# pair <repeats> <settings...>: alternate pipelining off/on, one run each, <repeats> times
pair() {
    local reps="$1" rep p; shift
    for (( rep = 1; rep <= reps; rep++ )); do
        for p in 0 1; do
            echo "-- rep $rep/$reps, PIPELINE_PROMPT=$p: $*"
            pe bench PROMPT_SET="$SET" REPEAT=1 TEMP=0 STAGE_TIMING=1 PIPELINE=0 PIPELINE_PROMPT="$p" "$@"
        done
    done
}

preflight() {
    [[ -n "${DRY_RUN:-}" ]] && return
    say "checking prod"
    ./penv status ENV=prod
    echo "Most recent cluster profile in prod's database (must be hetero-4):"
    ./penv db ENV=prod "select cluster, max(started_at) as last_run from runs group by cluster order by last_run desc limit 3"
    read -r -p "Is prod on the hetero-4 profile and nobody else benchmarking right now? [y/N] " ok
    [[ "$ok" == [yY]* ]] || {
        echo "Stopped. To switch prod back to hetero-4: ./penv prod-apply (on main; asks first)."
        exit 1
    }
}

# 1. In-memory speedup on prod. Same splits as the report's table (one pass 12,12,6,2;
#    two passes 6,6,3,1) and two chunks of 512, on the 1024-token synthetic prompt so
#    anyone can rerun it. 3 repeats, 12 runs.
stage_inmem() {
    say "1/3 in-memory, $LLAMA8B, 1024 tokens, UBATCH=512 (~40 min)"
    local split
    for split in 12,12,6,2 6,6,3,1; do
        pair "${REPEAT:-3}" MODEL="$LLAMA8B" LENGTHS=1024 N_PREDICT=8 UBATCH=512 LAYER_WINDOW="$split"
    done
    pe pipeline
}

# 2. Is 512 the baseline's best chunk size? 128 and 256 against stage 1's 512, both
#    systems, one-pass split. 2 repeats, 8 runs.
stage_chunks() {
    say "2/3 chunk size, $LLAMA8B, 1024 tokens, UBATCH=128,256 (~35 min)"
    local ub
    for ub in 128 256; do
        pair "${REPEAT:-2}" MODEL="$LLAMA8B" LENGTHS=1024 N_PREDICT=8 UBATCH="$ub" LAYER_WINDOW=12,12,6,2
    done
    pe pipeline
}

# 3. 32B model on hetero-4. Windows 6,6,3,1 (the report's two-pass split) give 4 rounds of
#    16 layers; every device holds more layers than its memory limit, so weights stream
#    from disk as in the lowmem result. UBATCH=128 and COLD=1 as in that result. Shortest
#    prompt first, so you see how long a run takes before committing to the longer ones.
stage_qwen32b() {
    say "3/3 $QWEN32B, 512/1024/2048 tokens, streamed (~4-5 h, estimate)"
    pe models load "$QWEN32B"   # ~20 GB onto each node's 40 GB disk
    echo "-- smoke test: one short prompt, checks the model loads and answers"
    pe run MODEL="$QWEN32B" LAYER_WINDOW=6,6,3,1 N_PREDICT=16 PIPELINE=0 PROMPT="What is edge AI?"
    local len
    for len in 512 1024 2048; do
        pair "${REPEAT:-2}" MODEL="$QWEN32B" LENGTHS="$len" N_PREDICT=8 UBATCH=128 COLD=1 LAYER_WINDOW=6,6,3,1
        pe pipeline   # load after each length, so a stop keeps what finished
    done
}

stage_results() {
    say "results"
    # Paired on chunk size too (the speedup_vs_baseline view does not match the baseline's
    # chunk size, so a chunk sweep gives it every off/on combination).
    pe db "with m as (select cluster, model_id, split, length_bucket, chunk_size, percentile_cont(0.5) within group (order by ttft_ms) filter (where system = 'prima.cpp') as off_ms, percentile_cont(0.5) within group (order by ttft_ms) filter (where system = 'prima-batched') as on_ms, count(*) as n_runs from runs_enriched where run_id not in (select run_id from run_outliers) group by 1, 2, 3, 4, 5) select cluster, model_id, split, length_bucket, chunk_size, n_runs, round(off_ms) as off_ms, round(on_ms) as on_ms, round((off_ms / on_ms)::numeric, 2) as speedup from m order by cluster, model_id, split, chunk_size, length_bucket"
    pe db "select system, model_id, split, length_bucket, n_runs, round(median_ttft_ms) as median_ms, round(stddev_ttft_ms) as sd_ms from ttft_by_prompt_length order by model_id, split, length_bucket, system"
    pe db "select model_id, prompt_id, n_runs, distinct_outputs from correctness_checks where not outputs_match"
}

plan() {
    cat <<'EOF'
Stage     Runs  Time (est.)  What it gives the report
inmem       12  ~40 min      Prod numbers for the 1.41x/1.46x table (now labelled dev)
chunks       8  ~35 min      Whether the baseline's chunk size was unfair (experiments.tex:15)
qwen32b     13  ~4-5 h       TTFT vs prompt length on a 30B-class model, weights from disk
Total       33  ~6 h         prod at ~$0.32/hour => about $2, if you prod-stop afterwards

The 32B times are scaled from the 8B lowmem result (~4x the weights and compute); the
smoke test and the first 512-token pair show the real speed, so stop (Ctrl-C) if needed.
EOF
}

finish() {
    [[ -n "${DRY_RUN:-}" ]] && return
    read -r -p "Stop prod now to save credits (./penv prod-stop)? [Y/n] " ok
    if [[ "$ok" == [nN]* ]]; then
        echo "Prod is still running (~\$7.70/day). Stop it with ./penv prod-stop."
    else
        ./penv prod-stop
    fi
}

case "${1:-}" in
    plan)    plan ;;
    inmem)   preflight; stage_inmem; stage_results; finish ;;
    chunks)  preflight; stage_chunks; stage_results; finish ;;
    qwen32b) preflight; stage_qwen32b; stage_results; finish ;;
    results) stage_results ;;
    all)     plan; preflight; stage_inmem; stage_chunks; stage_qwen32b; stage_results; finish ;;
    *) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
