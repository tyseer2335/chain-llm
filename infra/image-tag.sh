#!/usr/bin/env bash
# Print the node image's content tag for a commit: "inputs-" + a hash of every file
# that goes into the image (the same paths that trigger .github/workflows/image.yml).
#
# Commits with identical image inputs share one tag, so `./penv up` can always find
# the image for your commit even when that commit only changed docs or Terraform.
# CI adds this tag to every image it builds.
#
#   infra/image-tag.sh [commit]      default: HEAD
set -euo pipefail

commit="${1:-HEAD}"
root="$(cd "$(dirname "$0")/.." && pwd)"

# Keep in sync with the `paths:` lists in .github/workflows/image.yml
inputs=(
    src common ggml include examples/main tools Makefile
    .devops/prima-node.Dockerfile .dockerignore infra/node infra/local/ring-check.sh pipeline
)

hash="$(git -C "$root" ls-tree -r "$commit" -- "${inputs[@]}" | git -C "$root" hash-object --stdin)"
echo "inputs-${hash:0:16}"
