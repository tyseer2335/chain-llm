# Final project: prima-batched

`final_report.pdf` is the final report, 11 pages plus references. It is the same file as
[`docs/report/final_report.pdf`](../docs/report/final_report.pdf), built from the LaTeX in
[`docs/report/`](../docs/report/) (build instructions in its README).

## Where each code-review item is

| Item | Where |
|---|---|
| Code | The engine change is in [`src/llama.cpp`](../src/llama.cpp) (about 1,080 added lines; the report's Table 2 maps it to pull requests #20 to #30). Also the results pipeline in [`pipeline/`](../pipeline/), the cluster in [`infra/`](../infra/) and the desktop app in [`app/`](../app/) |
| Documentation | The top-level [README](../README.md): the idea, results, architecture, setup and how to run everything. Design documents are in [`docs/`](../docs/), and the [pipelining design](../docs/pipelining-design.md) and [implementation plan](../docs/pipelining-implementation-plan.md) record each step's design, tests and results |
| Tests and coverage | README, [Run the tests](../README.md#run-the-tests): 145 pipeline unit tests at 100% line and branch coverage (enforced in CI), 49 app tests, shell and Terraform checks, and a real three-node ring in CI on every image change. [`infra/local/correctness-test.sh`](../infra/local/correctness-test.sh) checks that output is the same with pipelining off and on |
| Infrastructure as code | Terraform in [`infra/`](../infra/) (bootstrap, environment and cluster modules, device profiles), the node scripts in [`infra/node/`](../infra/node/), the `./penv` tool, and the workflows in [`.github/workflows/`](../.github/workflows/) |
| Benchmarking | README, [Reproduce our results](../README.md#reproduce-our-results): the `./penv bench` commands behind each result, [`infra/local/lowmem-test.sh`](../infra/local/lowmem-test.sh) for the low-memory test on a laptop, and [`infra/prod-bench.sh`](../infra/prod-bench.sh) for the production runs |
