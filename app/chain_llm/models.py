"""Model presets and Hugging Face names, the same rules as local/models.sh.

A model can be a preset name, a Hugging Face URL, or owner/repo:file.gguf. Every device
needs the .gguf file in its own models folder; the file name is how devices are matched.
"""

import re
from dataclasses import dataclass

HF = "https://huggingface.co"


@dataclass(frozen=True)
class Model:
    key: str          # preset name, or the file name for others
    label: str
    file: str         # .gguf file name, the same on every device
    url: str          # where a device downloads it from
    size: str = ""    # as local/models.sh prints it; "" when unknown


# Kept in step with model_preset_url / model_preset_size in local/models.sh
PRESETS = [
    Model("llama3.1-8b", "Llama 3.1 8B Instruct", "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
          f"{HF}/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf", "4.9 GB"),
    Model("llama3.2-3b", "Llama 3.2 3B Instruct", "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
          f"{HF}/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf", "1.9 GB"),
    Model("llama3.2-1b", "Llama 3.2 1B Instruct", "Llama-3.2-1B-Instruct-Q4_K_M.gguf",
          f"{HF}/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/main/Llama-3.2-1B-Instruct-Q4_K_M.gguf", "770 MB"),
    Model("qwen2.5-3b", "Qwen 2.5 3B Instruct", "qwen2.5-3b-instruct-q4_k_m.gguf",
          f"{HF}/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf", "2.0 GB"),
    Model("qwen2.5-1.5b", "Qwen 2.5 1.5B Instruct", "qwen2.5-1.5b-instruct-q4_k_m.gguf",
          f"{HF}/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf", "1.1 GB"),
    Model("qwen2.5-0.5b", "Qwen 2.5 0.5B Instruct", "qwen2.5-0.5b-instruct-q4_k_m.gguf",
          f"{HF}/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf", "470 MB"),
]
BY_KEY = {m.key: m for m in PRESETS}
BY_FILE = {m.file: m for m in PRESETS}

SAFE_FILE = re.compile(r"^[\w.+-]+\.gguf$")


def resolve(spec):
    """A preset, a Hugging Face URL or owner/repo:file.gguf -> Model. Raises ValueError."""
    spec = spec.strip()
    if spec in BY_KEY:
        return BY_KEY[spec]
    if spec.startswith("https://"):
        url = spec.replace("/blob/", "/resolve/")  # page links use /blob/, downloads /resolve/
        file = url.rsplit("/", 1)[-1].split("?", 1)[0]
    elif m := re.fullmatch(r"([\w.-]+/[\w.-]+):([\w.+-]+\.gguf)", spec):
        url, file = f"{HF}/{m[1]}/resolve/main/{m[2]}", m[2]
    else:
        raise ValueError("Use a preset name, a Hugging Face URL, or owner/repo:file.gguf")
    if not SAFE_FILE.match(file):
        raise ValueError("That doesn't look like a .gguf file: " + file)
    return BY_FILE.get(file) or Model(file, file[:-5], file, url)


def for_file(file):
    """The Model for a .gguf found on a device (a preset if it is one)."""
    return BY_FILE.get(file) or Model(file, file[:-5], file, "")
