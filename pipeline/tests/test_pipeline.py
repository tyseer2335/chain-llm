"""Unit tests for the pipeline (standard library only):

    cd pipeline && python3 -m unittest discover -s tests -v

Fixtures in tests/fixtures/raw mirror the results bucket. Their rank0.log files use
the exact print formats of the C++ code (llama-cli, Halda, llama_perf).
"""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from prima_pipeline import ingest, parse_log, prompts, runs, stages

RAW = Path(__file__).parent / "fixtures" / "raw"
GOOD = RAW / "runs" / "20261022T150000Z"
LEGACY = RAW / "runs" / "20261022T150500Z"
CRASHED = RAW / "runs" / "20261022T151000Z"


class ParseLog(unittest.TestCase):
    def setUp(self):
        self.log = parse_log.parse((GOOD / "rank0.log").read_text())

    def test_timings(self):
        self.assertEqual(self.log["prefill_ms"], 5321.4)
        self.assertEqual(self.log["prompt_tokens"], 512)
        self.assertEqual(self.log["decode_ms"], 8123.9)
        self.assertEqual(self.log["decode_steps"], 63)
        self.assertEqual(self.log["load_ms"], 1834.7)

    def test_run_settings(self):
        self.assertEqual(self.log["temperature"], 0.0)
        self.assertEqual(self.log["seed"], 490)
        self.assertEqual((self.log["ctx"], self.log["n_batch"], self.log["n_predict"]), (4096, 2048, 64))
        self.assertEqual(self.log["world"], 4)

    def test_model_metadata(self):
        m = self.log["model"]
        self.assertEqual(m["arch"], "llama")
        self.assertEqual(m["num_layers"], 32)
        self.assertEqual(m["hidden_dim"], 4096)
        self.assertEqual(m["param_count"], 8_030_000_000)
        self.assertEqual(m["quantization"], "Q4_K - Medium")
        self.assertAlmostEqual(m["size_gib"], 4.58)

    def test_halda_device_table_and_allocation(self):
        self.assertEqual(sorted(self.log["devices"]), [0, 1, 2, 3])
        self.assertEqual(self.log["devices"][3]["CPU flops (Q4K x F32, GFLOPS)"], "40.7")
        self.assertEqual(self.log["halda"], {0: (10, 0), 1: (10, 0), 2: (8, 0), 3: (4, 0)})
        self.assertEqual(self.log["rounds"], 1)

    def test_output_fingerprint_ignores_timings(self):
        other = parse_log.parse((RAW / "runs" / "20261022T150300Z" / "rank0.log").read_text())
        self.assertIsNotNone(self.log["output_sha256"])
        self.assertEqual(self.log["output_sha256"], other["output_sha256"])

    def test_fixed_split_has_no_device_table(self):
        log = parse_log.parse((LEGACY / "rank0.log").read_text())
        self.assertEqual(log["devices"], {})
        self.assertEqual(log["halda"], {})
        self.assertEqual(log["rank0_window"], (8, 0))

    def test_crashed_run_has_no_timings(self):
        log = parse_log.parse((CRASHED / "rank0.log").read_text())
        self.assertIsNone(log["prefill_ms"])
        self.assertIsNone(log["output_sha256"])


class RealProdLog(unittest.TestCase):
    """A real log from prod (Oct 22): Halda dropped ranks 1-3 and re-solved for rank 0."""

    def setUp(self):
        folder = Path(__file__).parent / "fixtures" / "real" / "runs" / "20261022T041842Z"
        self.r = runs.build(folder, "prima-prod", set())

    def test_uses_halda_final_allocation(self):
        self.assertTrue(self.r.ok, self.r.reasons)
        self.assertEqual(self.r.run["world"], 4)
        self.assertEqual(self.r.run["layer_window"], [32, 0, 0, 0])
        self.assertEqual(self.r.run["active_devices"], 1)
        self.assertIn("device_dropped", self.r.run["flags"])

    def test_timings_and_devices(self):
        self.assertEqual((self.r.run["ttft_ms"], self.r.run["prompt_tokens"]), (2836.1, 12))
        self.assertAlmostEqual(self.r.run["tpot_ms"], 400.565)
        self.assertEqual([d["cpu_gflops_q4k"] for d in self.r.devices], [54.9, 54.3, 54.5, 22.0])
        self.assertEqual([d["mem_total_gib"] for d in self.r.devices], [6.0, 5.0, 3.0, 1.0])


class BuildRun(unittest.TestCase):
    prompt_ids = {"synthetic-v1-128", "synthetic-v1-512"}

    def test_good_run(self):
        r = runs.build(GOOD, "prima-dev-x", self.prompt_ids)
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual(r.run["cluster"], "hetero-4")
        self.assertEqual(r.run["model_id"], "Meta-Llama-3.1-8B-Instruct-Q4_K_M")
        self.assertEqual(r.run["layer_window"], [10, 10, 8, 4])
        self.assertEqual(r.run["scheduler"], "halda")
        self.assertEqual(r.run["flags"], [])
        self.assertEqual(r.run["active_devices"], 4)
        self.assertAlmostEqual(r.run["tpot_ms"], 8123.9 / 63)
        self.assertEqual(len(r.devices), 4)
        phone = r.devices[3]
        self.assertEqual((phone["node_name"], phone["ram_limit_gb"], phone["cpu_gflops_q4k"]), ("phone", 1.0, 40.7))

    def test_legacy_run_is_flagged_not_rejected(self):
        r = runs.build(LEGACY, "prima-dev-x", self.prompt_ids)
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual(r.run["env"], "prima-dev-x")
        self.assertEqual(r.run["world"], 4)
        self.assertEqual(r.run["layer_window"], None)
        for flag in ("legacy_meta", "fixed_layer_window", "ad_hoc_prompt", "sampled_output"):
            self.assertIn(flag, r.run["flags"])

    def test_crashed_run_is_rejected(self):
        r = runs.build(CRASHED, "prima-dev-x", self.prompt_ids)
        self.assertFalse(r.ok)
        self.assertTrue(any("no prefill timing" in reason for reason in r.reasons))

    def test_unknown_prompt_is_rejected(self):
        r = runs.build(RAW / "runs" / "20261022T152000Z", "prima-dev-x", self.prompt_ids)
        self.assertEqual(r.reasons, ["prompt_id sharegpt-v9-1 is not in any prompt manifest"])

    def test_sizes(self):
        self.assertEqual(runs.size_gb("6g"), 6.0)
        self.assertEqual(runs.size_gb("1536m"), 1.5)
        self.assertEqual(runs.size_gb("768m"), 0.75)
        self.assertIsNone(runs.size_gb("lots"))


class Ingest(unittest.TestCase):
    def test_fixture_bucket(self):
        with tempfile.TemporaryDirectory() as out:
            summary = ingest.ingest(RAW, out, "prima-dev-x")
            self.assertEqual((summary["runs_seen"], summary["runs_loaded"], summary["runs_rejected"]), (9, 6, 3))
            self.assertIn("duplicate of run 20261022T150000Z", summary["rejected"]["20261022T151500Z"][0])
            with open(Path(out) / "runs.csv", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(list(rows[0]), ingest.COLUMNS["runs"])
            self.assertEqual(rows[0]["layer_window"], "{10,10,8,4}")
            self.assertEqual(rows[0]["chunk_size"], "")  # NULL

    def test_bad_manifest_lines_are_reported(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw) / "prompts" / "x" / "v1"
            folder.mkdir(parents=True)
            (folder / "manifest.jsonl").write_text('not json\n{"prompt_id": "a"}\n')
            found, problems = ingest.load_prompts(Path(raw) / "prompts")
            self.assertEqual(found, {})
            self.assertEqual(len(problems), 2)

    def test_cells(self):
        self.assertEqual(ingest.cell(["a", 'b"c']), '{"a","b\\"c"}')
        self.assertEqual(ingest.cell([1, 2]), "{1,2}")
        self.assertEqual(ingest.cell(True), "true")
        self.assertEqual(json.loads(ingest.cell({"k": "v"})), {"k": "v"})


class Prompts(unittest.TestCase):
    def test_synthetic_set(self):
        with tempfile.TemporaryDirectory() as out:
            records = prompts.synthetic(out, "v9", [128, 1024])
            self.assertEqual([r["prompt_id"] for r in records], ["synthetic-v9-128", "synthetic-v9-1024"])
            text = (Path(out) / "synthetic" / "v9" / "synthetic-v9-1024.txt").read_text()
            # one token per filler word, so the word count tracks the target length
            self.assertAlmostEqual(len(text.split()), 1024, delta=40)
            manifest = (Path(out) / "synthetic" / "v9" / "manifest.jsonl").read_text().splitlines()
            self.assertEqual(json.loads(manifest[1])["s3_key"], "prompts/synthetic/v9/synthetic-v9-1024.txt")

    def test_synthetic_set_is_reproducible(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.assertEqual(prompts.synthetic(a, "v1", [512]), prompts.synthetic(b, "v1", [512]))


class RealPromptSets(unittest.TestCase):
    """ShareGPT and LongBench builders on tiny local stand-ins for the downloads."""

    def test_sharegpt_joins_turns_and_buckets(self):
        convs = [
            {"id": "a", "conversations": [{"from": "human", "value": "word " * 400}, {"from": "gpt", "value": "ok"},
                                          {"from": "human", "value": "and again?"}, {"from": "gpt", "value": "sure"}]},
            {"id": "b", "conversations": [{"from": "gpt", "value": "no user turn"}]},
            {"id": "c", "conversations": [{"from": "human", "value": "\u4f60\u597d" * 200}]},
            {"id": "d", "conversations": [{"from": "human", "value": "short question"}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "sharegpt.json"
            src.write_text(json.dumps(convs, indent=1))
            records, report = prompts.sharegpt(tmp, "t1", per_bucket=2, buckets=[128, 512], source=src)
            by_id = {r["source_id"]: r for r in records}
            self.assertEqual(sorted(by_id), ["a", "d"])
            self.assertEqual((by_id["a"]["num_turns"], by_id["a"]["length_bucket"]), (3, 512))
            self.assertEqual(by_id["d"]["length_bucket"], 128)
            self.assertEqual((report["skipped_empty"], report["skipped_not_english"]), (1, 1))
            text = (Path(tmp) / "sharegpt" / "t1" / f"{by_id['a']['prompt_id']}.txt").read_text()
            self.assertTrue(text.startswith("User: word") and text.endswith("User: and again?\n\nAssistant:"))

    def test_json_stream_reads_across_chunks(self):
        import io
        items = [{"n": i, "s": "\u00e9" * i} for i in range(50)]
        stream = io.BytesIO(json.dumps(items).encode())
        self.assertEqual(list(prompts.iter_json_array(stream, chunk=7)), items)

    def test_longbench_spreads_lengths_and_caps(self):
        import zipfile
        rows = [{"_id": str(n), "context": "x" * (n * 4), "input": "Q?", "length": n} for n in (500, 2000, 90000)]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "data.zip"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("data/qasper.jsonl", "\n".join(json.dumps(r) for r in rows))
            records, report = prompts.longbench(tmp, "t1", ["qasper"], per_task=3, source=src)
            self.assertEqual([r["source_id"] for r in records], ["qasper/500", "qasper/2000", "qasper/90000"])
            self.assertEqual([r["truncated"] for r in records], [False, False, True])
            self.assertLessEqual(records[-1]["token_length"], prompts.CAP_TOKENS + 10)
            self.assertEqual(records[0]["task_type"], "qa")
            self.assertEqual(report["truncated"], 1)
            with self.assertRaises(ValueError):
                prompts.longbench(tmp, "t2", ["nope"], source=src)


# Two devices, one round, a 6-token prompt in chunks of 4 and 2, then one generated
# token. Rank 0 embeds (sub 0), rank 1 runs its layers, rank 0 runs its layers (sub 1)
# and the output head (sub 2). Wall clocks are in microseconds.
STAGE_LOG = """\
generate: n_ctx = 64, n_batch = 2048, n_predict = 1, n_keep = 1
hello
llama_perf_context_print: prompt eval time =     100.00 ms /     6 tokens (   16.67 ms per token,    60.00 tokens per second)
stage_timing: decode=0 chunk=0 rank=0 sub=0 n_tokens=4 prep_us=1000 wait_us=0 compute_us=1000 post_us=0 recv_wall_us=0 send_wall_us=5000000
stage_timing: decode=0 chunk=0 rank=1 sub=0 n_tokens=4 prep_us=1000 wait_us=4000 compute_us=40000 post_us=0 recv_wall_us=5002000 send_wall_us=5043000
stage_timing: decode=0 chunk=0 rank=0 sub=1 n_tokens=4 prep_us=0 wait_us=45000 compute_us=20000 post_us=2000 recv_wall_us=5046000 send_wall_us=0
stage_timing: decode=0 chunk=0 rank=0 sub=2 n_tokens=4 prep_us=0 wait_us=0 compute_us=1000 post_us=0 recv_wall_us=0 send_wall_us=0
stage_timing: decode=0 chunk=1 rank=0 sub=0 n_tokens=2 prep_us=0 wait_us=0 compute_us=1000 post_us=0 recv_wall_us=0 send_wall_us=6000000
stage_timing: decode=0 chunk=1 rank=1 sub=0 n_tokens=2 prep_us=0 wait_us=30000 compute_us=19000 post_us=0 recv_wall_us=6001000 send_wall_us=6020000
stage_timing: decode=0 chunk=1 rank=0 sub=1 n_tokens=2 prep_us=0 wait_us=21000 compute_us=9000 post_us=0 recv_wall_us=6021000 send_wall_us=0
stage_timing: decode=0 chunk=1 rank=0 sub=2 n_tokens=2 prep_us=0 wait_us=0 compute_us=1000 post_us=0 recv_wall_us=0 send_wall_us=0
stage_timing: decode=1 chunk=0 rank=0 sub=0 n_tokens=1 prep_us=0 wait_us=0 compute_us=900000 post_us=0 recv_wall_us=0 send_wall_us=7000000
stage_timing: decode=1 chunk=0 rank=1 sub=0 n_tokens=1 prep_us=0 wait_us=0 compute_us=900000 post_us=0 recv_wall_us=7001000 send_wall_us=7002000
stage_timing: decode=1 chunk=0 rank=0 sub=1 n_tokens=1 prep_us=0 wa
"""


class Stages(unittest.TestCase):
    def test_parses_stage_lines_and_skips_a_cut_off_one(self):
        found = parse_log.parse_stage_timings(STAGE_LOG)
        self.assertEqual(len(found), 10)
        self.assertEqual(found[1]["rank"], 1)
        self.assertEqual(found[1]["compute_us"], 40000)

    def test_stage_lines_stay_out_of_the_output_fingerprint(self):
        output = parse_log.printed_output(STAGE_LOG)
        self.assertTrue(output.endswith("hello"))
        self.assertNotIn("stage_timing", output)

    def test_summary_covers_the_prompt_only(self):
        s = stages.summarize(STAGE_LOG)
        self.assertEqual(s["chunks"], 2)
        self.assertEqual(s["chunk_tokens"], 4)
        # rank 0: 1+1+20+2+1 (chunk 0) + 1+9+1 (chunk 1); rank 1: 1+40 + 19
        self.assertEqual(s["devices"][0]["busy_ms"], 36.0)
        self.assertEqual(s["devices"][1]["busy_ms"], 60.0)
        self.assertEqual(s["links_ms"], {"0->1": 3.0, "1->0": 4.0})
        self.assertEqual(s["bottleneck"], "rank 1")
        self.assertEqual(s["accounted_ms"], 103.0)
        self.assertEqual(s["ceiling"], 1.72)          # 103 / 60
        self.assertEqual(s["ceiling_devices_only"], 1.6)  # 96 / 60

    def test_disk_reads_per_device(self):
        # same log with storage counters: rank 1 reads 8 MB on chunk 0 and 2 MB on chunk 1
        log = STAGE_LOG
        for old, extra in [("send_wall_us=5043000", " read_kb=8192 majflt=40"),
                           ("send_wall_us=6020000", " read_kb=2048 majflt=10"),
                           ("send_wall_us=5000000", " read_kb=1024 majflt=3")]:
            log = log.replace(old, old + extra)
        s = stages.summarize(log)
        self.assertEqual(s["devices"][1]["disk_mb"], 10.0)
        self.assertEqual(s["devices"][1]["disk_mb_after_chunk0"], 2.0)
        self.assertEqual(s["devices"][1]["majflt"], 50)
        self.assertEqual(s["devices"][0]["disk_mb"], 1.0)
        self.assertIn("disk MB", stages.render(s))

    def test_pipelined_run_has_no_ceiling(self):
        s = stages.summarize((RAW / "runs" / "20261122T042500Z" / "rank0.log").read_text())
        self.assertTrue(s["pipelined"])
        self.assertIsNone(s["ceiling"])
        self.assertIsNone(s["ceiling_devices_only"])
        self.assertEqual(s["chunks"], 15)
        text = stages.render(s)
        self.assertIn("this run was pipelined", text)
        self.assertNotIn("best possible pipeline speedup", text)

    def test_unpipelined_run_keeps_its_ceiling(self):
        s = stages.summarize((RAW / "runs" / "20261122T042600Z" / "rank0.log").read_text())
        self.assertFalse(s["pipelined"])
        self.assertIsNotNone(s["ceiling"])
        self.assertIn("best possible pipeline speedup", stages.render(s))

    def test_old_logs_have_no_disk_columns(self):
        s = stages.summarize(STAGE_LOG)
        self.assertNotIn("disk_mb", s["devices"][1])
        self.assertNotIn("disk MB", stages.render(s))

    def test_pipeline_note_stays_out_of_the_output_fingerprint(self):
        # stderr lands at a different spot each run, even mid-line
        note = "pipeline: on, 6 tokens in chunks of up to 4, 1 rounds, depth 8\n"
        a = STAGE_LOG.replace("hello\n", "hel" + note + "lo\n")
        b = STAGE_LOG.replace("generate: n_ctx = 64, n_batch = 2048, n_predict = 1, n_keep = 1\n",
                              "generate: n_ctx = 64, n_batch = 2048, n_predict = 1, n_keep = 1\n" + note)
        self.assertNotEqual(a, b)
        self.assertEqual(parse_log.printed_output(a), parse_log.printed_output(STAGE_LOG))
        self.assertEqual(parse_log.printed_output(b), parse_log.printed_output(STAGE_LOG))

    def test_device_rows_get_prompt_totals_from_stage_timing(self):
        # laptop ring, workers limited to 280 MB, pipelining on: a worker reads its
        # 222 MB of layers once; the same prompt without pipelining reads them per chunk
        prompts, _ = ingest.load_prompts(RAW / "prompts")
        on = runs.build(RAW / "runs" / "20261122T042500Z", "x", prompts)
        off = runs.build(RAW / "runs" / "20261122T042600Z", "x", prompts)
        self.assertEqual((on.reasons, off.reasons), ([], []))
        self.assertEqual((on.run["system"], off.run["system"]), ("prima-batched", "prima.cpp"))
        self.assertIn("cold_cache", on.run["flags"])
        self.assertEqual(on.run["rounds"], 3)  # 16 layers, windows 2,2,2
        self.assertEqual(on.devices[1]["prefill_disk_read_mb"], 228.1)
        self.assertEqual(off.devices[1]["prefill_disk_read_mb"], 3261.0)
        self.assertEqual(on.devices[1]["prefill_compute_ms"], 5930.7)
        self.assertEqual(on.devices[1]["ram_limit_gb"], 0.273)
        self.assertEqual(on.run["output_sha256"], off.run["output_sha256"])

    def test_device_rows_without_stage_timing_are_null(self):
        prompts, _ = ingest.load_prompts(RAW / "prompts")
        r = runs.build(RAW / "runs" / "20261022T150000Z", "x", prompts)
        self.assertIsNone(r.devices[0]["prefill_compute_ms"])
        self.assertIsNone(r.devices[0]["prefill_disk_read_mb"])

    def test_no_stage_timings(self):
        self.assertIsNone(stages.summarize("generate: n_ctx = 64, n_batch = 8, n_predict = 1\n"))


if __name__ == "__main__":
    unittest.main()
