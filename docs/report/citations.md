# Citations for the final report

What each reference is for, grouped by where it goes in the report. The BibTeX is in [`references.bib`](references.bib); the keys below match it.

**Every entry has been checked** (November 2026): title, author order and venue were confirmed against arXiv, Semantic Scholar, Crossref, PMLR or the publisher's page, or come from the prima.cpp paper's own reference list. Fixes made while checking:
- GPipe: Mia Xu Chen comes before Dehao Chen.
- FlexGen: the ICML version has 10 authors and the arXiv version has 14. We cite ICML, so the entry uses its 10 authors and its PMLR pages.
- NetEm: cited as an Open Source Development Lab paper (April 2005), the way the `tc-netem` man page cites it, because its venue couldn't be confirmed.
- DOIs, arXiv ids and pages were added where found.

The course spec asks for related work from both academia and industry, with a shorter literature review than a paper and more focus on infrastructure. So each group below has a few core papers and a few systems people actually use.

---

## 1. What we build on (Intro and Background)

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `li2026primacpp` | prima.cpp (ICLR 2026) | The system we fork. Pipelined-ring parallelism, layer windows, prefetching, Halda. | ✔ |
| `gerganov2023llamacpp`, `gerganov2023ggml` | llama.cpp, ggml | What prima.cpp is built on: GGUF models, `n_ubatch` chunks, the compute graph. | ✔ |
| `li2025tpillm` | TPI-LLM (IEEE TSC 2025) | The same authors' earlier tensor-parallel system for 70B models on phones. | ✔ |
| `huangfu2018highs` | HiGHS solver | Halda solves its layer split with HiGHS. Cite it if we describe or change the split (Track B task 5). | ✔ |
| `hintjens2013zeromq` | ZeroMQ | The ring's transport. Its I/O threads are why a device can compute while a send is still going out. | ✔ |

## 2. Related work: LLMs across home and edge devices

The closest work to ours. **Jupiter is the most important one to discuss**: it pipelines the prompt *within one sequence* across edge devices, which is our idea. We need to say clearly how we differ: a ring with several laps and layer windows, models that don't fit in memory, `mmap` and prefetching, and the requirement that the output stays the same.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `ye2025jupiter` | Jupiter (INFOCOM 2025) | Intra-sequence pipelining for prefill across edge devices, plus speculative pipelined decoding. **Closest prior work.** | ✔ |
| `ye2024galaxy` | Galaxy (INFOCOM 2024) | Edge transformer inference with tensor and sequence parallelism. | ✔ |
| `hu2022pipeedge` | PipeEdge (DSD 2022) | Pipeline parallelism on heterogeneous edge devices, with a partitioner that knows about each device. | ✔ |
| `zhang2024edgeshard` | EdgeShard (IoT-J 2024) | Splitting an LLM's layers across edge devices. | ✔ |
| `zhao2023lingualinked` | LinguaLinked | Distributed LLM inference on phones. | ✔ |
| `zhao2024hetegen` | HeteGen (MLSys 2024) | CPU/GPU hybrid inference on devices with little memory. | ✔ |
| `lee2024autonomous` | Lee et al. (ICS 2024) | Automatic parallelization on heterogeneous edge devices. | ✔ |
| `macario2025mdillm` | MDI-LLM (2025) | "Recurrent pipeline parallelism" on edge devices. It keeps devices busy across several sequences, not within one prompt. | ✔ |
| `sun2025loip` | LOIP (2025) | Pipeline parallelism with offloading on Jetson boards. Close to prima.cpp's low-memory setting. | ✔ |
| `borzunov2023petals` | Petals (ACL 2023 demo) | Running large models over the internet on volunteer GPUs. The original "pool everyday hardware" system. | ✔ |
| `exo2025`, `tadych2025distributedllama` | exo, distributed-llama | **Industry / open source.** Home-cluster LLM systems people use today, and prima.cpp's baselines. | ✔ |
| `li2023airllm`, `ktransformers2025`, `mlcllm2025`, `ollama2025` | AirLLM, KTransformers, MLC-LLM, Ollama | **Industry / open source.** Single-device local inference, as context for "why a cluster at all". | ✔ |

## 3. Related work: models bigger than memory

Our fallback rule (pipeline only when the weights fit) and Track A task 5 (low-memory rings) are about this.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `sheng2023flexgen` | FlexGen (ICML 2023) | Offloading weights and KV cache to CPU memory and disk, with a schedule that overlaps I/O. | ✔ |
| `alizadeh2024flash` | LLM in a flash (ACL 2024) | Inference with weights read from flash storage. The same problem as `mmap`-ed layers. | ✔ |
| `song2024powerinfer` | PowerInfer (SOSP 2024) | Splitting work between a consumer GPU and the CPU. | ✔ |

## 4. Related work: pipeline parallelism

Background for the cost model in `docs/pipelining-design.md` (fill + (C − 1) × bottleneck). **TeraPipe is the key one**: it splits a *sequence* into token chunks and pipelines them, using the same causal-dependency argument we use for exactness. TeraPipe does this for training on GPU clusters; we do it for prefill on a ring of weak devices.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `huang2019gpipe` | GPipe (NeurIPS 2019) | Micro-batch pipelining and the bubble. | ✔ |
| `narayanan2019pipedream` | PipeDream (SOSP 2019) | Pipeline scheduling. PipeEdge compares against it. | ✔ |
| `shoeybi2019megatron`, `narayanan2021megatron` | Megatron-LM (2019, SC21) | Tensor and pipeline parallelism at scale, and the interleaved schedule, which is close to our multi-lap ring. | ✔ |
| `li2021terapipe` | TeraPipe (ICML 2021) | **Token-level pipelining within one sequence.** | ✔ |
| `aminabadi2022deepspeed` | DeepSpeed-Inference (SC22) | Pipeline-parallel inference in the data center. | ✔ |

## 5. Related work: prefill, chunked prefill and TTFT

Data-center work on our metric. Chunked prefill is the same split our engine does, but it is used for scheduling *between requests*, while we use it to overlap devices *within one request*.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `agrawal2023sarathi`, `agrawal2024sarathiserve` | Sarathi, Sarathi-Serve (OSDI 2024) | Where chunked prefill comes from. Also discusses chunked prefill with pipeline parallelism. | ✔ |
| `zhong2024distserve`, `patel2024splitwise` | DistServe (OSDI 2024), Splitwise (ISCA 2024) | Prefill and decode behave differently and are worth optimizing apart, which is why TTFT is our metric. | ✔ |
| `kwon2023vllm`, `yu2022orca` | vLLM / PagedAttention (SOSP 2023), Orca (OSDI 2022) | Standard serving systems and KV-cache management. Context for per-chunk KV placement. | ✔ |
| `yang2025contextparallel` | Context parallelism (MLSys 2025, Meta) | Spreading one long prefill across hosts. Notes that it still works over TCP links. **Industry.** | ✔ |
| `liu2024ringattention` | Ring Attention (ICLR 2024) | Another ring-shaped way to split a long sequence, splitting attention rather than layers. Shows the difference from our layer ring. | ✔ |
| `shi2026vpp` | VPP (2026) | Chunked prefill with pipeline parallelism and fewer bubbles on long contexts. The most recent data-center take on our idea. | ✔ |
| `lmsys2026sglangpp` | SGLang chunked pipeline blog (2026) | **Industry.** A production engine shipping chunked pipeline prefill. | ✔ |
| `leviathan2023speculative` | Speculative decoding (ICML 2023) | Future work: what to do about decode speed once TTFT is down. | ✔ |

## 6. Related work: compressing activations

For the second change (fp16/int8 activations on the ring). Most prior work is on training or on tensor parallelism. Results for pipeline-parallel *inference* over slow home links are rare, which is a gap we can claim.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `wang2022aqsgd` | AQ-SGD (NeurIPS 2022) | Quantizing activations between pipeline stages over slow networks (training). | ✔ |
| `bian2024compress` | Bian et al. (MLSys 2024) | Mixed results: compression helps only in some settings, and compressing early layers hurts accuracy. A useful warning for our design. | ✔ |
| `hansenpalmus2024tpcomp` | Hansen-Palmus et al. (2024) | Compressing activations in tensor-parallel inference: 3.5–4.5× smaller, up to 2× faster TTFT on slow links. **Closest inference result.** | ✔ |
| `dong2024lowbit` | Dong et al. (2024, Apple/CMU) | Low-bit communication for tensor-parallel inference by keeping outlier features in BF16. **Industry.** | ✔ |
| `dettmers2022llmint8`, `xiao2023smoothquant` | LLM.int8(), SmoothQuant | Activation outliers make int8 hard. This is why int8 needs scaling and isn't a free 4×. | ✔ |
| `micikevicius2018mixed`, `micikevicius2022fp8` | Mixed precision, FP8 formats | Background on fp16/bf16/fp8 number formats. | ✔ |

## 7. Correctness and repeatability (Experiments)

We claim the output doesn't change, and the unmodified system already differs in about 3% of runs. These two explain why, and support comparing mismatch rates instead of single runs.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `he2025nondeterminism` | Thinking Machines blog (2025) | Inference is non-deterministic because results depend on batch size and chunk size, not just because of concurrency. Directly relevant: changing the chunk size can change the output. | ✔ |
| `goldberg1991floating` | Goldberg (1991) | Floating-point addition isn't associative. The classic citation. | ✔ |

## 8. Method, infrastructure and models (Technical approach, Experiments)

The spec weights infrastructure heavily, so cite the tools.

| Key | What it is | Why we cite it | |
|---|---|---|---|
| `hoefler2015benchmarking` | Hoefler & Belli (SC15) | Rules for reporting performance numbers: repeats, medians, confidence intervals. Supports the reproducibility section. | ✔ |
| `reddi2020mlperf` | MLPerf Inference (ISCA 2020) | The standard definitions of TTFT and latency metrics. | ✔ |
| `hemminger2005netem` | NetEm (OSDL, 2005) | How we add Wi-Fi-like delay and bandwidth limits to ring links. | ✔ |
| `cgroupsv2` | cgroups v2 docs | How we limit memory, CPU and disk to act like home devices. | ✔ |
| `merkel2014docker` | Docker | One node image for all ranks. | ✔ |
| `terraform`, `awsssm` | Terraform, AWS SSM | Infrastructure as code, and node access without SSH. | ✔ |
| `grattafiori2024llama3`, `qwen2024qwen25` | Llama 3, Qwen2.5 | The models we run (Llama-3.1-8B, Llama-3.2-1B, Qwen2.5-3B). | ✔ |

---

## Before the report goes in

1. Cite the OpenReview version of prima.cpp, not arXiv v3. Both are the ICLR 2026 camera-ready, but the venue counts.
2. Read Jupiter and TeraPipe properly. Reviewers will ask how we differ from them.
3. References don't count toward the 12-page limit, so keep any that support a sentence we actually write. Drop the ones we never cite.
