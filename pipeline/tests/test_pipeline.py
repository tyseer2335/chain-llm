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

from prima_pipeline import ingest, parse_log, prompts, runs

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
            self.assertEqual((summary["runs_seen"], summary["runs_loaded"], summary["runs_rejected"]), (6, 3, 3))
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


if __name__ == "__main__":
    unittest.main()
