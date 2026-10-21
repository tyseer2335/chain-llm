#!/usr/bin/env bash
# Model names shared by `./penv local models` and `./penv models` (AWS). Sourced by ./penv.
#
# A model can be given as a preset name, a Hugging Face URL, or owner/repo:file.gguf.
# Uses die from ./penv.

# Short names for models known to work
model_presets="qwen2.5-0.5b qwen2.5-1.5b qwen2.5-3b llama3.2-1b llama3.2-3b llama3.1-8b"

model_preset_url() {
    local hf="https://huggingface.co"
    case "$1" in
        qwen2.5-0.5b) echo "$hf/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf" ;;
        qwen2.5-1.5b) echo "$hf/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf" ;;
        qwen2.5-3b)   echo "$hf/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf" ;;
        llama3.2-1b)  echo "$hf/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/main/Llama-3.2-1B-Instruct-Q4_K_M.gguf" ;;
        llama3.2-3b)  echo "$hf/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf" ;;
        llama3.1-8b)  echo "$hf/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf" ;;
        *) return 1 ;;
    esac
}

model_preset_size() {
    case "$1" in
        qwen2.5-0.5b) echo "470 MB" ;; qwen2.5-1.5b) echo "1.1 GB" ;; qwen2.5-3b) echo "2.0 GB" ;;
        llama3.2-1b) echo "770 MB" ;; llama3.2-3b) echo "1.9 GB" ;; llama3.1-8b) echo "4.9 GB" ;;
    esac
}

# model_url <preset | url | owner/repo:file.gguf>: print the download URL, or die
model_url() {
    local target="$1" url
    if url="$(model_preset_url "$target")"; then
        :
    elif [[ "$target" == https://* ]]; then
        # Hugging Face page links use /blob/; downloads need /resolve/
        local blob="/blob/" resolve="/resolve/"
        url="${target/$blob/$resolve}"
    elif [[ "$target" == */*:*.gguf ]]; then
        url="https://huggingface.co/${target%%:*}/resolve/main/${target#*:}"
    else
        die "don't know '$target'; use a preset ($model_presets), a URL, or owner/repo:file.gguf"
    fi
    [[ "$url" == *.gguf ]] || die "that doesn't look like a .gguf file: $url"
    echo "$url"
}

# model_file <model>: the .gguf file name a model is stored under (on nodes and in S3)
model_file() {
    case "$1" in
        *.gguf) basename "$1" ;;
        *) basename "$(model_url "$1")" ;;
    esac
}
