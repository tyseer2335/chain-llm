"""Bad and unusual input to ingest and runs.build: every rejection reason, every
fallback, and the problem reports. Runs are copies of the fixture runs, edited."""

import csv
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from prima_pipeline import ingest, runs

RAW = Path(__file__).parent / "fixtures" / "raw"
GOOD = RAW / "runs" / "20261022T150000Z"  # Halda, 4 devices, meta.json with the cluster
PROMPT_IDS = {"synthetic-v1-512"}


class RunCopy(unittest.TestCase):
    """A fresh copy of the good fixture run per test, to break one thing at a time."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def copy(self, name="20261022T150000Z", meta=None, log=None):
        folder = Path(self.tmp.name) / name
        shutil.copytree(GOOD, folder)
        if meta is not None:
            m = json.loads((folder / "meta.json").read_text())
            m.update(meta)
            (folder / "meta.json").write_text(json.dumps({k: v for k, v in m.items() if v is not ...}))
        if log is not None:
            text = (folder / "rank0.log").read_text()
            (folder / "rank0.log").write_text(log(text))
        return folder

    def build(self, folder):
        return runs.build(folder, "prima-test", PROMPT_IDS)


class Rejections(RunCopy):
    def test_no_log(self):
        folder = self.copy()
        (folder / "rank0.log").unlink()
        r = self.build(folder)
        self.assertEqual(r.reasons, ["no rank0.log"])
        self.assertEqual(r.log_sha256, "")

    def test_unreadable_meta(self):
        folder = self.copy()
        (folder / "meta.json").write_text("{not json")
        r = self.build(folder)
        self.assertTrue(r.reasons[0].startswith("unreadable meta: "))
        self.assertIn("no model in meta", r.reasons)  # nothing else is known without meta

    def test_no_meta_at_all(self):
        folder = self.copy()
        (folder / "meta.json").unlink()
        r = self.build(folder)
        self.assertEqual(r.reasons, ["no model in meta"])  # the start time comes from the run id

    def test_no_start_time(self):
        folder = self.copy(name="not-a-stamp", meta={"started_at": ...})
        self.assertEqual(self.build(folder).reasons,
                         ["no start time (meta.json started_at or a <UTC stamp> run id)"])

    def test_model_failed_to_load(self):
        folder = self.copy(log=lambda t: "\n".join(
            line for line in t.splitlines() if not line.startswith("llm_load_print_meta")))
        self.assertEqual(self.build(folder).reasons, ["model metadata missing from log (model failed to load?)"])

    def test_non_positive_prefill(self):
        folder = self.copy(log=lambda t: t.replace("5321.40 ms /   512 tokens", "0.00 ms /   512 tokens"))
        self.assertEqual(self.build(folder).reasons, ["non-positive prefill timing"])

    def test_no_decode_timing(self):
        folder = self.copy(log=lambda t: t.replace("       eval time =", "       eval tme ="))
        self.assertEqual(self.build(folder).reasons, ["no decode timing in log"])

    def test_several_reasons_are_all_reported(self):
        folder = self.copy(meta={"model": "", "prompt_id": "nope"}, log=lambda t: t.replace("eval time", "x"))
        reasons = self.build(folder).reasons
        self.assertEqual(len(reasons), 4, reasons)


class Fallbacks(RunCopy):
    def test_start_time_from_the_run_id(self):
        r = self.build(self.copy(meta={"started_at": ...}))
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual(r.run["started_at"], "2026-10-22T15:00:00+00:00")

    def test_bad_started_at_falls_back_to_the_run_id(self):
        r = self.build(self.copy(meta={"started_at": "yesterday"}))
        self.assertEqual(r.run["started_at"], "2026-10-22T15:00:00+00:00")

    def test_no_cluster_in_meta(self):
        r = self.build(self.copy(meta={"cluster": ..., "profile": ...}))
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual(r.run["cluster"], "unknown-4")  # world from the log
        self.assertIn("no_cluster_config", r.run["flags"])
        self.assertEqual([d["node_name"] for d in r.devices], [None] * 4)

    def test_cluster_label_from_node_names(self):
        r = self.build(self.copy(meta={"profile": ...}))
        self.assertEqual(r.run["cluster"], "desktop+laptop1+laptop2+phone")

    def test_fixed_window_from_meta_as_a_list(self):
        # without Halda's allocation the split comes from meta; 32 layers / 16 per lap = 2 rounds
        def no_halda(text):
            return text.split("----- Allocation Strategy")[0] + "\n" + text.split("Using window size")[1]
        r = self.build(self.copy(meta={"layer_window": [4, 4, 4, 4]}, log=no_halda))
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual((r.run["scheduler"], r.run["layer_window"], r.run["rounds"]), ("fixed", [4, 4, 4, 4], 2))
        self.assertIn("fixed_layer_window", r.run["flags"])
        self.assertEqual([d["layer_window"] for d in r.devices], [4, 4, 4, 4])

    def test_sampled_output_is_flagged(self):
        r = self.build(self.copy(log=lambda t: t.replace("temp = 0.000", "temp = 0.800")))
        self.assertIn("sampled_output", r.run["flags"])

    def test_zero_decode_steps(self):
        r = self.build(self.copy(log=lambda t: t.replace("8123.90 ms /    63 runs", "0.00 ms /     0 runs")))
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual((r.run["decode_steps"], r.run["tpot_ms"], r.run["decode_tok_per_s"]), (0, None, None))

    def test_unparseable_device_values_become_null(self):
        r = self.build(self.copy(log=lambda t: t.replace("| Number of CPU cores             | 2  ",
                                                         "| Number of CPU cores             | n/a")))
        self.assertIsNone(r.devices[0]["cpu_cores"])


class Helpers(unittest.TestCase):
    def test_model_id(self):
        self.assertEqual(runs.model_id_of("/models/A-Q4_K_M.gguf"), "A-Q4_K_M")
        self.assertEqual(runs.model_id_of(" /models/A-Q4_K_M.gguf\n"), "A-Q4_K_M")
        self.assertEqual(runs.model_id_of("plain-name"), "plain-name")
        self.assertEqual(runs.model_id_of(""), "")

    def test_parse_window(self):
        self.assertIsNone(runs.parse_window(None))
        self.assertIsNone(runs.parse_window(""))
        self.assertEqual(runs.parse_window("2,2, 2,"), [2, 2, 2])
        self.assertEqual(runs.parse_window(["8", 8]), [8, 8])

    def test_size_gb(self):
        self.assertIsNone(runs.size_gb(None))
        self.assertEqual(runs.size_gb("1073741824"), 1.0)  # bytes
        self.assertEqual(runs.size_gb("524288k"), 0.5)
        self.assertEqual(runs.size_gb("2GB"), 2.0)
        self.assertEqual(runs.size_gb("1t"), 1024)
        self.assertEqual(runs.size_gb(" 1.5g "), 1.5)
        self.assertIsNone(runs.size_gb("-1g"))
        self.assertIsNone(runs.size_gb("1.5 gigs"))

    def test_convert(self):
        self.assertEqual(runs.convert("3", int), 3)
        self.assertEqual(runs.convert("2.5", float), 2.5)
        self.assertIsNone(runs.convert("", float))
        self.assertIsNone(runs.convert(None, int))
        self.assertIsNone(runs.convert("2.5", int))

    def test_parse_time(self):
        utc = timezone.utc
        self.assertEqual(runs.parse_time("2026-11-22T04:25:00Z"), datetime(2026, 11, 22, 4, 25, tzinfo=utc))
        self.assertEqual(runs.parse_time("2026-11-22T04:25:00"), datetime(2026, 11, 22, 4, 25, tzinfo=utc))
        self.assertEqual(runs.parse_time("2026-11-22T00:25:00-04:00").astimezone(utc),
                         datetime(2026, 11, 22, 4, 25, tzinfo=utc))
        self.assertIsNone(runs.parse_time(None))
        self.assertIsNone(runs.parse_time("22/11/2026"))

    def test_stamp_time(self):
        self.assertEqual(runs.stamp_time("20261122T042500Z-retry"), datetime(2026, 11, 22, 4, 25, tzinfo=timezone.utc))
        self.assertIsNone(runs.stamp_time("run-7"))

    def test_read_meta_legacy_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(runs.read_meta(folder), {})
            (folder / "meta.txt").write_text("image=x=y\nnot a pair\nmodel=/m.gguf\n")
            self.assertEqual(runs.read_meta(folder), {"image": "x=y", "model": "/m.gguf", "legacy": True})


class IngestInputs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def manifest(self, dataset, lines):
        folder = self.root / "raw" / "prompts" / dataset / "v1"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.jsonl").write_text("\n".join(lines) + "\n")

    @staticmethod
    def prompt(prompt_id, **changes):
        p = {"prompt_id": prompt_id, "dataset": "d", "dataset_version": "v1", "token_length": 128,
             "length_bucket": 128, "s3_key": f"prompts/d/v1/{prompt_id}.txt", "text_sha256": "0" * 64}
        return json.dumps(p | changes)

    def test_an_empty_raw_zone(self):
        (self.root / "raw").mkdir()
        summary = ingest.ingest(self.root / "raw", self.root / "out", "x")
        self.assertEqual((summary["runs_seen"], summary["prompts_loaded"], summary["prompt_problems"]), (0, 0, []))
        with open(self.root / "out" / "runs.csv", newline="") as f:
            self.assertEqual(list(csv.reader(f)), [ingest.COLUMNS["runs"]])  # header only

    def test_runs_without_logs_are_rejected_not_deduped(self):
        # two folders with no rank0.log share an empty hash; neither is "a duplicate"
        for name in ("20261201T000000Z", "20261201T000100Z"):
            (self.root / "raw" / "runs" / name).mkdir(parents=True)
        summary = ingest.ingest(self.root / "raw", self.root / "out", "x")
        self.assertEqual(summary["rejected"], {"20261201T000000Z": ["no rank0.log"],
                                               "20261201T000100Z": ["no rank0.log"]})

    def test_prompt_problems(self):
        self.manifest("a", [
            self.prompt("p1"),
            "",
            self.prompt("p2", token_length=0),
            self.prompt("p3", token_length="128"),
            self.prompt("p5", s3_key=""),
        ])
        self.manifest("b", [self.prompt("p1")])  # same id in another manifest
        found, problems = ingest.load_prompts(self.root / "raw" / "prompts")
        self.assertEqual(list(found), ["p1"])
        self.assertEqual(problems, [
            "a/v1/manifest.jsonl:3: token_length must be a positive integer",
            "a/v1/manifest.jsonl:4: token_length must be a positive integer",
            "a/v1/manifest.jsonl:5: missing s3_key",
            "b/v1/manifest.jsonl:1: duplicate prompt_id p1",
        ])

    def test_reference_results(self):
        ref = self.root / "published.csv"
        ref.write_text(
            "source,system,model,hardware,prompt_tokens,ttft_ms,tpot_ms,note\n"
            "paper,prima.cpp,llama-8b,4 laptops,512,1200.5,,\n"
            "paper,prima.cpp,llama-8b,,512,1,1,missing hardware\n"
            "paper,prima.cpp,llama-8b,x,lots,1,1,not a number\n"
            "  , , , ,,,,blank\n"
        )
        rows, problems = ingest.load_references(ref)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["ttft_ms"], rows[0]["tpot_ms"], rows[0]["note"]), ("1200.5", None, None))
        self.assertEqual(problems, [
            "published.csv:3: source, system, model and hardware are required",
            "published.csv:4: prompt_tokens, ttft_ms and tpot_ms must be numbers",
            "published.csv:5: source, system, model and hardware are required",
        ])
        self.assertEqual(ingest.load_references(self.root / "missing.csv"), ([], []))

    def test_reference_results_reach_the_csv_and_summary(self):
        ref = self.root / "published.csv"
        ref.write_text("source,system,model,hardware,prompt_tokens,ttft_ms,tpot_ms,note\n"
                       "paper,prima.cpp,llama-8b,4 laptops,512,1200.5,90,\"has, a comma\"\n"
                       "paper,prima.cpp,llama-8b,,1,1,1,\n")
        (self.root / "raw").mkdir()
        with mock.patch.object(ingest, "REFERENCE", ref):
            summary = ingest.ingest(self.root / "raw", self.root / "out", "x")
        self.assertEqual(summary["prompt_problems"], ["published.csv:3: source, system, model and hardware are required"])
        with open(self.root / "out" / "reference_results.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["note"], "has, a comma")

    def test_cells(self):
        self.assertIsNone(ingest.cell(None))
        self.assertEqual(ingest.cell(False), "false")
        self.assertEqual(ingest.cell(7), 7)
        self.assertEqual(ingest.cell([1.5, "a\\b"]), '{1.5,"a\\\\b"}')
        self.assertEqual(ingest.cell([]), "{}")


if __name__ == "__main__":
    unittest.main()
