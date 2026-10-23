"""Build versioned prompt sets in the layout the pipeline and `./penv bench` read:

    <out>/<dataset>/<version>/manifest.jsonl      one JSON object per prompt
    <out>/<dataset>/<version>/<prompt_id>.txt     the prompt text

Upload with:  aws s3 sync <out> s3://<results-bucket>/prompts/
"""

import hashlib
import json
import random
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
