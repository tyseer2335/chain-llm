#!/usr/bin/env bash
# `./penv local ...`: a prima ring in Docker on your laptop. Sourced by ./penv.
#
# The ring runs llama-server on rank 0 (an OpenAI-style chat API on localhost) and
# stays up between prompts, so the model loads once.
#
# Uses $root, $infra and the helpers (run, die, info, bold, parse_kv, need) from ./penv.
# shellcheck disable=SC2154

# shellcheck source=infra/local/ring.sh
source "$infra/local/ring.sh"

local_models="${PRIMA_LOCAL_MODELS:-$root/download}"
local_image="prima-node:dev"
RING_PREFIX=prima-local
RING_NET=prima-local
RING_SUBNET=172.29.0

# Short names for models known to work. ./penv local models add <name>
local_preset_url() {
    local hf="https://huggingface.co"
    case "$1" in
        qwen2.5-0.5b) echo "$hf/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf" ;;
        qwen2.5-1.5b) echo "$hf/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf" ;;
        qwen2.5-3b)   echo "$hf/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf" ;;
        llama3.2-1b)  echo "$hf/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/main/Llama-3.2-1B-Instruct-Q4_K_M.gguf" ;;
        llama3.2-3b)  echo "$hf/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf" ;;
        *) return 1 ;;
    esac
}
local_presets="qwen2.5-0.5b qwen2.5-1.5b qwen2.5-3b llama3.2-1b llama3.2-3b"
local_preset_size() {
    case "$1" in
        qwen2.5-0.5b) echo "470 MB" ;; qwen2.5-1.5b) echo "1.1 GB" ;; qwen2.5-3b) echo "2.0 GB" ;;
        llama3.2-1b) echo "770 MB" ;; llama3.2-3b) echo "1.9 GB" ;;
    esac
}

# Resolve a model argument (preset name, file name, or path) to a local .gguf path
local_model_path() {
    local m="$1" url
    if [[ -f "$m" ]]; then echo "$m"; return; fi
    if [[ -f "$local_models/$m" ]]; then echo "$local_models/$m"; return; fi
    if [[ -f "$local_models/$m.gguf" ]]; then echo "$local_models/$m.gguf"; return; fi
    if url="$(local_preset_url "$m")"; then
        echo "$local_models/$(basename "$url")"
        return
    fi
    return 1
}

# Port of the chat API: PORT= if given, else whatever the running ring published, else 8080
local_port() {
    local published
    if [[ -n "${PORT:-}" ]]; then echo "$PORT"; return; fi
    published="$(docker port "$RING_PREFIX-0" 8080/tcp 2>/dev/null | head -1)"
    echo "${published##*:}" | grep -E '^[0-9]+$' || echo 8080
}
local_url() { echo "http://127.0.0.1:$(local_port)"; }

local_running() {
    [[ "$(docker inspect -f '{{.State.Running}}' "$RING_PREFIX-0" 2>/dev/null)" == "true" ]]
}

local_require_running() {
    local_running || die "the local ring isn't running; start it with ./penv local start"
}

# Model currently loaded by rank 0
local_current_model() {
    docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$RING_PREFIX-0" 2>/dev/null \
        | sed -n 's|^PRIMA_MODEL=/models/||p'
}

# ------------------------------------------------------------------ models

local_models_cmd() {
    local sub="${1:-list}" target url dest name f
    case "$sub" in
        list)
            bold "downloaded (in download/):"
            local found=0
            for f in "$local_models"/*.gguf; do
                [[ -f "$f" ]] || continue
                found=1
                printf '  %-45s %s\n' "$(basename "$f")" "$(du -h "$f" | cut -f1)"
            done
            (( found )) || echo "  (none)"
            bold "presets (./penv local models add <name>):"
            for name in $local_presets; do
                url="$(local_preset_url "$name")"
                if [[ -f "$local_models/$(basename "$url")" ]]; then
                    printf '  %-14s %-8s downloaded\n' "$name" "$(local_preset_size "$name")"
                else
                    printf '  %-14s %s\n' "$name" "$(local_preset_size "$name")"
                fi
            done
            echo "Any GGUF works too: ./penv local models add <huggingface-url | owner/repo:file.gguf>"
            ;;
        add)
            target="${2:-}"
            [[ -n "$target" ]] || die "usage: ./penv local models add <preset | url | owner/repo:file.gguf>"
            if url="$(local_preset_url "$target")"; then
                :
            elif [[ "$target" == https://* ]]; then
                # Hugging Face page links use /blob/; downloads need /resolve/
                local blob="/blob/" resolve="/resolve/"
                url="${target/$blob/$resolve}"
            elif [[ "$target" == */*:*.gguf ]]; then
                url="https://huggingface.co/${target%%:*}/resolve/main/${target#*:}"
            else
                die "don't know '$target'; use a preset ($local_presets), a URL, or owner/repo:file.gguf"
            fi
            [[ "$url" == *.gguf ]] || die "that doesn't look like a .gguf file: $url"
            dest="$local_models/$(basename "$url")"
            if [[ -f "$dest" ]]; then info "already have $(basename "$dest")"; return; fi
            mkdir -p "$local_models"
            info "downloading $(basename "$dest")"
            run curl -fL --progress-bar -o "$dest.part" "$url" || { rm -f "$dest.part"; die "download failed: $url"; }
            [[ -n "${PENV_DRY_RUN:-}" ]] || mv "$dest.part" "$dest"
            info "saved to download/$(basename "$dest"); start it with: ./penv local start MODEL=$(basename "$dest")"
            ;;
        rm)
            target="${2:-}"
            f="$(local_model_path "$target")" || die "no such model: $target"
            [[ -f "$f" ]] || die "not downloaded: $target"
            if local_running && [[ "$(local_current_model)" == "$(basename "$f")" ]]; then
                die "$(basename "$f") is loaded; ./penv local stop first"
            fi
            run rm -f "$f"
            info "removed $(basename "$f")"
            ;;
        *) die "usage: ./penv local models [list | add <model> | rm <model>]" ;;
    esac
}

# ------------------------------------------------------------------ ring

local_start() {
    parse_kv "$@"
    local model_arg="${MODEL:-qwen2.5-0.5b}" model nodes="${NODES:-3}" split="${SPLIT:-even}"
    local layers window="" i per rest
    [[ "$nodes" =~ ^[2-4]$ ]] || die "NODES must be 2, 3 or 4"

    model="$(local_model_path "$model_arg")" || die "unknown model '$model_arg' (./penv local models)"
    if [[ ! -f "$model" ]]; then
        local_models_cmd add "$model_arg"
    fi

    if [[ -n "${LAYER_WINDOW:-}" ]]; then
        window="$LAYER_WINDOW"
    elif [[ "$split" == "even" ]]; then
        if layers="$(python3 "$infra/local/gguf-layers.py" "$model" 2>/dev/null)"; then
            per=$(( layers / nodes )); rest=$(( layers % nodes ))
            for (( i = 0; i < nodes; i++ )); do
                window+="$(( per + (i < rest ? 1 : 0) )),"
            done
            window="${window%,}"
        else
            info "couldn't read the layer count (needs python3); letting Halda decide"
        fi
    elif [[ "$split" != "halda" ]]; then
        die "SPLIT must be even or halda"
    fi

    if [[ "${BUILD:-1}" != "0" ]]; then
        info "building $local_image from your working copy (cached builds take seconds)"
        run_quiet docker build -q -f "$root/.devops/prima-node.Dockerfile" -t "$local_image" "$root"
    fi

    bold "starting a $nodes-node ring: $(basename "$model")${window:+, layers $window}"
    local settings=(PRIMA_MODE=server "PRIMA_SERVER_PORT=8080" "PRIMA_CTX=${CTX:-4096}")
    [[ -n "$window" ]] && settings+=("PRIMA_LAYER_WINDOW=$window")
    if [[ -n "${PENV_DRY_RUN:-}" ]]; then
        printf '[dry-run] ring_start'; printf ' %q' "${settings[@]}"; printf '\n'
        return
    fi
    RING_IMAGE="$local_image" RING_MODEL="$model" RING_NODES="$nodes" \
        RING_PUBLISH="127.0.0.1:$(local_port):8080" ring_start "${settings[@]}"

    printf '→ waiting for the model to load'
    for (( i = 0; i < 180; i++ )); do
        if curl -sf "$(local_url)/health" >/dev/null 2>&1; then break; fi
        if ! local_running; then
            echo; docker logs --tail 30 "$RING_PREFIX-0" >&2
            die "rank 0 exited; see the log above (./penv local logs 0)"
        fi
        printf '.'; sleep 2
    done
    echo
    curl -sf "$(local_url)/health" >/dev/null || die "timed out waiting for the server (./penv local logs 0)"
    RING_NODES="$nodes" ring_layers
    bold "ready at $(local_url)"
    echo "  ./penv local prompt \"Why is the sky blue?\""
    echo "  ./penv local chat"
    echo "  ./penv local stop"
}

# Seconds since the epoch with millisecond precision (bash 3.2 has no EPOCHREALTIME)
local_now() { perl -MTime::HiRes=time -e 'printf "%.3f", time' 2>/dev/null || date +%s; }

# local_ask <messages-json>: stream the reply to stdout; full text saved to $local_reply_file
local_ask() {
    local messages="$1" body start end tokens=0 line piece
    body="$(jq -cn --argjson m "$messages" --argjson n "${N_PREDICT:-512}" \
        '{messages: $m, max_tokens: $n, stream: true}')"
    : >"$local_reply_file"
    start="$(local_now)"
    while IFS= read -r line; do
        [[ "$line" == data:* ]] || continue
        line="${line#data: }"
        [[ "$line" == "[DONE]" ]] && break
        piece="$(jq -rj '.choices[0].delta.content // empty' <<<"$line")"
        [[ -n "$piece" ]] || continue
        printf '%s' "$piece"
        printf '%s' "$piece" >>"$local_reply_file"
        tokens=$(( tokens + 1 ))
    done < <(curl -sN "$(local_url)/v1/chat/completions" -H 'Content-Type: application/json' -d "$body")
    end="$(local_now)"
    echo
    awk -v t="$tokens" -v a="$start" -v b="$end" 'BEGIN {
        s = b - a; if (s <= 0) s = 0.001
        printf "\033[2m(%d tokens in %.1fs, %.1f tok/s)\033[0m\n", t, s, t / s }'

}

local_prompt() {
    local text=""
    local kvs=()
    local a
    for a in "$@"; do
        if [[ "$a" =~ ^[A-Z_]+= ]]; then kvs+=("$a"); else text+="${text:+ }$a"; fi
    done
    (( ${#kvs[@]} == 0 )) || parse_kv "${kvs[@]}"
    text="${text:-${PROMPT:-}}"
    [[ -n "$text" ]] || die "usage: ./penv local prompt \"your question\""
    local_require_running
    local_reply_file="$(mktemp)"
    local_ask "$(jq -cn --arg t "$text" '[{role: "user", content: $t}]')"
    rm -f "$local_reply_file"
}

local_chat() {
    local start_messages messages line
    parse_kv "$@"
    local_require_running
    start_messages="$(jq -cn --arg s "${SYSTEM:-}" 'if $s == "" then [] else [{role: "system", content: $s}] end')"
    messages="$start_messages"
    local_reply_file="$(mktemp)"
    bold "chatting with $(local_current_model) across the ring"
    echo "  /reset clears the conversation, /exit quits"
    while :; do
        printf '\033[1myou>\033[0m '
        IFS= read -r -e line || { echo; break; }
        case "$line" in
            "") continue ;;
            /exit|/quit) break ;;
            /reset) messages="$start_messages"; info "conversation cleared"; continue ;;
        esac
        messages="$(jq -c --arg t "$line" '. + [{role: "user", content: $t}]' <<<"$messages")"
        printf '\033[1mllm>\033[0m '
        local_ask "$messages"
        messages="$(jq -c --rawfile r "$local_reply_file" '. + [{role: "assistant", content: $r}]' <<<"$messages")"
    done
    rm -f "$local_reply_file"
}

local_status() {
    if ! local_running; then
        info "not running (./penv local start)"
        return
    fi
    local nodes
    nodes="$(docker ps --filter "name=^$RING_PREFIX-" --format '{{.Names}}' | wc -l | tr -d ' ')"
    bold "running: $(local_current_model) on $nodes nodes at $(local_url)"
    RING_NODES="$nodes" ring_layers
    # shellcheck disable=SC2046  # one argument per container name
    docker stats --no-stream --format '  {{.Name}}  cpu {{.CPUPerc}}  mem {{.MemUsage}}' \
        $(docker ps --filter "name=^$RING_PREFIX-" --format '{{.Names}}' | sort)
}

local_logs() {
    local rank="${1:-0}"
    [[ "$rank" =~ ^[0-3]$ ]] || die "usage: ./penv local logs <rank>"
    docker logs --tail 100 -f "$RING_PREFIX-$rank"
}

cmd_local() {
    local sub="${1:-help}"
    [[ $# -gt 0 ]] && shift
    need docker
    case "$sub" in
        start)   need curl jq; local_start "$@" ;;
        prompt)  need curl jq; local_prompt "$@" ;;
        chat)    need curl jq; local_chat "$@" ;;
        stop)    run ring_stop; info "stopped" ;;
        status)  local_status ;;
        logs)    local_logs "$@" ;;
        models)  local_models_cmd "$@" ;;
        check)   local_check ;;
        help|*)  cmd_help | sed -n '/^Local/,/^$/p' ;;
    esac
}

local_check() {
    local model
    model="$(local_model_path qwen2.5-0.5b)"
    [[ -f "$model" ]] || local_models_cmd add qwen2.5-0.5b
    info "building $local_image"
    run_quiet docker build -q -f "$root/.devops/prima-node.Dockerfile" -t "$local_image" "$root"
    run "$infra/local/ring-check.sh" "$local_image" "$model"
}
