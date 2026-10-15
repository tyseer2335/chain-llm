#!/usr/bin/env python3
"""Print the number of transformer layers in a GGUF model file.

Reads only the metadata header (the "<arch>.block_count" key), so it's instant even
for large models. Used by `./penv local start` to split layers evenly across nodes.

    infra/local/gguf-layers.py download/model.gguf   ->  24
"""
import struct
import sys

# GGUF metadata value types -> struct format (fixed-size types only)
SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
STRING, ARRAY = 8, 9


def read(f, fmt):
    return struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))[0]


def read_str(f):
    return f.read(read(f, "Q")).decode("utf-8", "replace")


def skip_value(f, vtype):
    if vtype in SCALARS:
        f.seek(struct.calcsize(SCALARS[vtype]), 1)
    elif vtype == STRING:
        f.seek(read(f, "Q"), 1)
    elif vtype == ARRAY:
        item_type, count = read(f, "I"), read(f, "Q")
        if item_type in SCALARS:
            f.seek(struct.calcsize(SCALARS[item_type]) * count, 1)
        else:
            for _ in range(count):
                skip_value(f, item_type)
    else:
        raise ValueError(f"unknown GGUF value type {vtype}")


def block_count(path):
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError("not a GGUF file")
        read(f, "I")  # version
        read(f, "Q")  # tensor count
        for _ in range(read(f, "Q")):
            key, vtype = read_str(f), read(f, "I")
            if key.endswith(".block_count") and vtype in SCALARS:
                return read(f, SCALARS[vtype])
            skip_value(f, vtype)
    raise ValueError("no block_count in metadata")


if __name__ == "__main__":
    try:
        print(block_count(sys.argv[1]))
    except (OSError, ValueError, IndexError, struct.error) as e:
        print(f"gguf-layers: {e}", file=sys.stderr)
        sys.exit(1)
