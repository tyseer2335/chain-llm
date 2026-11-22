#!/usr/bin/env bash
# Tests for ./penv in dry-run mode with stub aws/terraform. No AWS or Terraform needed.
set -uo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
stubs="$(mktemp -d)"
trap 'rm -rf "$stubs"' EXIT

cat >"$stubs/terraform" <<'EOF'
#!/usr/bin/env bash
[[ "$1 $2" == "version -json" ]] && echo '{"terraform_version": "1.16.5"}'
exit 0
EOF
for tool in aws session-manager-plugin docker; do
    printf '#!/usr/bin/env bash\nexit 0\n' >"$stubs/$tool"
done
chmod +x "$stubs"/*

penv() { PATH="$stubs:$PATH" PENV_DRY_RUN=1 PRIMA_LOCAL_MODELS="$stubs/models" "$repo/penv" "$@" 2>&1; }

fails=0
expect() {
    local name="$1" pattern="$2" out="$3"
    if grep -qE -- "$pattern" <<<"$out"; then
        echo "ok   - $name"
    else
        echo "FAIL - $name: expected /$pattern/ in:"
        # shellcheck disable=SC2001  # indent every line of the output
        sed 's/^/       /' <<<"$out"
        fails=$((fails + 1))
    fi
}

out="$(penv help)"
expect "help lists commands" "penv: manage prima environments" "$out"

out="$(penv up NAME=Alice_B PROFILE=lowmem TAG=abc123)"
expect "up uses a personal workspace from NAME" "workspace select -or-create alice-b" "$out"
expect "up applies the chosen profile" "profiles/lowmem.tfvars" "$out"
expect "up deploys the requested image tag" "image_tag=abc123" "$out"
expect "up targets envs/dev" "envs/dev apply" "$out"
expect "up points the backend at the state bucket" "bucket=prima-tfstate-123456789012" "$out"

out="$(penv up NAME=bob TAG=abc PROFILE=nope)"
expect "unknown profile is rejected" "no profile 'nope'" "$out"

out="$(penv up FOO=1)"
expect "unknown setting is rejected" "unknown setting 'FOO'" "$out"

out="$(penv down NAME=bob)"
expect "down destroys only your workspace" "workspace select -or-create bob" "$out"
expect "down runs terraform destroy" "envs/dev destroy" "$out"

out="$(PRIMA_PROD_ACCOUNT='' PENV_YES=1 penv prod-apply TAG=def456)"
expect "prod commands need PRIMA_PROD_ACCOUNT" "PRIMA_PROD_ACCOUNT isn't set" "$out"

export PRIMA_PROD_ACCOUNT=123456789012
out="$(PENV_YES=1 penv prod-apply TAG=def456)"
expect "prod-apply targets envs/prod" "envs/prod apply -input=false -auto-approve" "$out"
expect "prod-apply deploys the given tag" "image_tag=def456" "$out"

out="$(penv prod-destroy TAG=x <<<"nope")"
expect "prod-destroy needs typed confirmation" "cancelled" "$out"

out="$(penv models upload /tmp/llama.gguf)"
expect "models upload goes to the models bucket" "s3://prima-models-123456789012/llama.gguf" "$out"

out="$(penv models add qwen2.5-3b)"
expect "models add copies a preset from Hugging Face into the library" \
    "curl -fL https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf \| aws s3 cp - s3://prima-models-123456789012/qwen2.5-3b-instruct-q4_k_m.gguf" "$out"

out="$(penv models add https://example.com/readme.md)"
expect "models add rejects non-GGUF files" "doesn't look like a .gguf" "$out"

out="$(penv models load llama3.1-8b NAME=bob)"
expect "models load targets your dev env" "workspace select -or-create bob" "$out"
expect "models load runs on every node" "rank 1: .*Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf" "$out"
expect "models load falls back to Hugging Face" "curl -fsSL --retry 5 .*bartowski/Meta-Llama-3.1-8B-Instruct-GGUF" "$out"
expect "models load checks free disk first" "not enough disk" "$out"

out="$(penv models load bartowski/Llama-3.2-3B-Instruct-GGUF:Llama-3.2-3B-Instruct-Q4_K_M.gguf ENV=prod)"
expect "models load ENV=prod targets prod" "envs/prod init" "$out"

out="$(penv models load nonsense NAME=bob)"
expect "models load rejects unknown models" "don't know 'nonsense'" "$out"

out="$(penv models rm qwen2.5-3b NAME=bob)"
expect "models rm removes the file from the nodes" "rm -f \"\\\$f\"" "$out"
expect "models rm refuses while a ring uses the model" "in use by a running ring" "$out"

out="$(penv models list NAME=bob)"
expect "models list shows the library" "s3://prima-models-123456789012/" "$out"
expect "models list shows what's on the nodes" "on dev-bob's nodes" "$out"

out="$(penv models ENV=prod)"
expect "models ENV=prod lists prod's models" "on prod's nodes" "$out"

out="$(penv models frob)"
expect "models rejects unknown subcommands" "usage: ./penv models" "$out"

out="$(penv run NAME=bob MODEL=qwen2.5-3b)"
expect "run MODEL= accepts presets and checks the nodes have it" \
    "rank 0: .*\[ -f /var/lib/prima/models/qwen2.5-3b-instruct-q4_k_m.gguf \]" "$out"

out="$(penv run NAME=bob PROMPT="hi there" TEMP=0)"
expect "run records the run on rank 0 for the pipeline" "run-prompt.sh [0-9]{8}T[0-9]{6}Z PRIMA_TEMP=0 PRIMA_PROMPT=hi.+there" "$out"
out="$(penv run NAME=bob PROMPT=hi STAGE_TIMING=1)"
expect "run passes STAGE_TIMING to the ring" "run-prompt.sh [0-9TZ]+ PRIMA_STAGE_TIMING=1 PRIMA_PROMPT=hi" "$out"
out="$(penv run NAME=bob PROMPT=hi PIPELINE_PROMPT=1)"
expect "run passes PIPELINE_PROMPT to the ring" "run-prompt.sh [0-9TZ]+ PRIMA_PIPELINE=1 PRIMA_PROMPT=hi" "$out"
expect "run loads the result into the database" "/opt/prima/pipeline/run.sh" "$out"
out="$(penv run NAME=bob PROMPT=hi PIPELINE_PROMPT=1 PIPELINE_DEPTH=4 UBATCH=64)"
expect "run passes the chunk size and depth (workers get the same settings)" \
    "run-prompt.sh [0-9TZ]+ PRIMA_PIPELINE=1 PRIMA_PIPELINE_DEPTH=4 PRIMA_UBATCH=64 PRIMA_PROMPT=hi" "$out"
out="$(penv run NAME=bob PROMPT=hi COLD=1)"
expect "run can empty each node's page cache first" "run-prompt.sh [0-9TZ]+ PRIMA_COLD=1 PRIMA_PROMPT=hi" "$out"
out="$(penv run NAME=bob PROMPT=hi UBATCH=lots)"
expect "run rejects a chunk size that isn't a number" "UBATCH must be a positive whole number" "$out"

out="$(penv run NAME=bob PIPELINE=0)"
if grep -q "pipeline/run.sh" <<<"$out"; then
    echo "FAIL - run PIPELINE=0 still ran the pipeline"; fails=$((fails + 1))
else
    echo "ok   - run PIPELINE=0 skips the pipeline"
fi

out="$(penv bench NAME=bob REPEAT=2)"
expect "bench copies the prompt set to rank 0" "s3://prima-dryrun-results/prompts/synthetic/v1/ /var/lib/prima/prompts/synthetic/v1/" "$out"
expect "bench runs each prompt from its file at temperature 0" \
    "run-prompt.sh [0-9TZ]+-synthetic-v1-128-r2 PRIMA_N_PREDICT=32 PRIMA_TEMP=0 PRIMA_CTX=320 +PRIMA_PROMPT_FILE=/prompts/synthetic/v1/synthetic-v1-128.txt PROMPT_ID=synthetic-v1-128" "$out"
expect "bench loads the results into the database" "/opt/prima/pipeline/run.sh" "$out"

out="$(penv bench NAME=bob PROMPT_SET='x;rm')"
expect "bench rejects a malformed prompt set" "PROMPT_SET is <dataset>/<version>" "$out"

out="$(penv prompts synthetic NAME=bob LENGTHS=128,512)"
expect "prompts uploads the set to the results bucket" "aws s3 sync .* s3://prima-dryrun-results/prompts/" "$out"

out="$(penv prompts wikipedia NAME=bob)"
expect "prompts rejects unknown datasets" "usage: ./penv prompts synthetic\|sharegpt\|longbench" "$out"

out="$(penv pipeline ENV=prod)"
expect "pipeline runs on prod's node 0" "on i-dryrun0: /opt/prima/pipeline/run.sh" "$out"

out="$(penv db "select count(*) from runs" ENV=prod)"
expect "db runs the query on node 0" "on i-dryrun0: /opt/prima/pipeline/query.sh select.+count.+from.+runs" "$out"

out="$(penv db ENV=prod "select 1")"
expect "db takes the SQL after the settings too" "on i-dryrun0: /opt/prima/pipeline/query.sh select.+1" "$out"

out="$(penv db NAME=bob)"
expect "db without SQL shows the summary" "on i-dryrun0: /opt/prima/pipeline/query.sh$" "$out"

out="$(penv up NAME=bob TAG=abc PROFILE=lowmem)"
expect "up records the profile name with each run" "profile=lowmem" "$out"

out="$(penv up NAME=bob TAG=abc SPOT=0)"
expect "up SPOT=0 uses on-demand nodes" "spot=false" "$out"

out="$(penv up NAME=bob TAG=abc)"
expect "up uses spot nodes by default" "spot=true" "$out"

out="$(penv prod-stop)"
expect "prod-stop stops the nodes" "ec2 stop-instances" "$out"
expect "prod-stop stops the database" "rds stop-db-instance" "$out"

out="$(penv prod-start)"
expect "prod-start starts the nodes" "ec2 start-instances" "$out"

out="$(PRIMA_PROD_ACCOUNT=999999999999 PRIMA_ALERT_EMAIL=team@example.com penv bootstrap)"
expect "bootstrap skips CI roles outside the prod account" "enable_github_oidc=false" "$out"
expect "bootstrap sends budget alerts to the team e-mail" 'budget_emails=.*team@example\.com' "$out"

out="$(PRIMA_ALERT_EMAIL=team@example.com penv bootstrap)"
expect "bootstrap creates CI roles in the prod account" "enable_github_oidc=true" "$out"
expect "bootstrap migrates its state into the new bucket" "migrate-state" "$out"

out="$(PRIMA_TEAM_ACCOUNTS="111111111111 222222222222" PRIMA_ALERT_EMAIL=t@example.com penv bootstrap)"
expect "bootstrap grants listed teammates prod access" 'team_account_ids=.*111111111111.*222222222222' "$out"

out="$(PRIMA_PROD_ACCOUNT=999999999999 penv prod-access)"
expect "prod-access points a CLI profile at the prima-team role" \
    "role_arn arn:aws:iam::999999999999:role/prima-team --profile prima-prod" "$out"
expect "prod-access uses your own credentials as the source" "source_profile default --profile prima-prod" "$out"

out="$(penv prod-access)"
expect "prod-access is a no-op in the prod account" "already signed in to the prod account" "$out"

# Dry runs must never touch real files (bootstrap's backend.tf once got deleted)
backend="$repo/infra/bootstrap/backend.tf"
before="$(ls "$backend" 2>/dev/null || true)"
penv bootstrap >/dev/null
after="$(ls "$backend" 2>/dev/null || true)"
if [[ "$before" == "$after" ]]; then echo "ok   - dry-run bootstrap leaves backend.tf alone"
else echo "FAIL - dry-run bootstrap changed $backend"; fails=$((fails + 1)); fi

out="$(penv up NAME=bob)"
expect "up deploys the image matching your code by default" "image_tag=inputs-[0-9a-f]{16}" "$out"

out="$(PENV_YES=1 penv up NAME=bob TAG=abc)"
expect "up honours PENV_YES" "envs/dev apply -input=false -auto-approve" "$out"

out="$(penv up NAME=bob TAG=abc)"
if grep -q -- "-auto-approve" <<<"$out"; then echo "FAIL - up asks for confirmation without PENV_YES"; fails=$((fails + 1))
else echo "ok   - up asks for confirmation without PENV_YES"; fi

out="$(penv frobnicate)"
expect "unknown command is rejected" "unknown command 'frobnicate'" "$out"

out="$(penv local models add bartowski/Llama-3.2-1B-Instruct-GGUF:Llama-3.2-1B-Instruct-Q4_K_M.gguf)"
expect "local models add owner/repo:file builds a Hugging Face URL" \
    "huggingface.co/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/main/Llama-3.2-1B-Instruct-Q4_K_M.gguf" "$out"

out="$(penv local models add https://huggingface.co/a/b/blob/main/m.gguf)"
expect "local models add turns /blob/ page URLs into download URLs" "huggingface.co/a/b/resolve/main/m.gguf" "$out"

out="$(penv local models add qwen2.5-3b)"
expect "local models add knows presets" "Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf" "$out"

out="$(penv local models add https://example.com/readme.md)"
expect "local models add rejects non-GGUF files" "doesn't look like a .gguf" "$out"

out="$(mkdir -p "$stubs/models" && touch "$stubs/models/m.gguf" && penv local start MODEL=m.gguf LAYER_WINDOW=2,2,2 BUILD=0 RAM=1g,256m,256m UBATCH=64 PIPELINE_PROMPT=1)"
expect "local start passes pipelining to rank 0" "PRIMA_PIPELINE=1" "$out"
expect "local start gives every node the chunk size and the memory limits" "every node: PRIMA_UBATCH=64; memory: 1g,256m,256m" "$out"

out="$(penv local start NODES=7)"
expect "local start limits the ring to 2-4 nodes" "NODES must be 2, 3 or 4" "$out"

out="$(penv local start MODEL=no-such-model)"
expect "local start rejects unknown models" "unknown model 'no-such-model'" "$out"

(( fails == 0 )) && echo "all penv tests passed" || exit 1
