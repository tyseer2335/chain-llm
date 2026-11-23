"""The command line, `python3 -m prima_pipeline ...`, run in-process with its output
captured. Downloads are replaced by local files or mocks; nothing touches the network."""

import contextlib
import io
import json
import runpy
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

from prima_pipeline import __main__ as cli
from prima_pipeline import prompts

RAW = Path(__file__).parent / "fixtures" / "raw"
STAGED = RAW / "runs" / "20261122T042600Z" / "rank0.log"  # PRIMA_STAGE_TIMING=1, not pipelined
PLAIN = RAW / "runs" / "20261022T150000Z" / "rank0.log"  # no stage timings


def run(*argv):
    """main(argv) -> (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Ingest(unittest.TestCase):
    def test_writes_the_csvs_and_prints_the_summary(self):
        with tempfile.TemporaryDirectory() as out:
            code, stdout, _ = run("ingest", "--raw", str(RAW), "--out", out, "--env", "test")
            self.assertEqual(code, 0)
            summary = json.loads(stdout)
            self.assertEqual((summary["runs_seen"], summary["runs_loaded"]), (9, 6))
            self.assertEqual(json.loads((Path(out) / "summary.json").read_text()), summary)
            for table in ("models", "prompts", "runs", "run_devices", "rejected_runs", "reference_results"):
                self.assertTrue((Path(out) / f"{table}.csv").is_file(), table)

    def test_raw_and_out_are_required(self):
        with self.assertRaises(SystemExit) as e:
            run("ingest", "--raw", str(RAW))
        self.assertEqual(e.exception.code, 2)


class Stages(unittest.TestCase):
    def test_table(self):
        code, text, _ = run("stages", str(STAGED))
        self.assertEqual(code, 0)
        self.assertIn("best possible pipeline speedup", text)

    def test_json(self):
        code, text, _ = run("stages", str(STAGED), "--json")
        self.assertEqual(code, 0)
        summary = json.loads(text)
        self.assertFalse(summary["pipelined"])
        self.assertGreater(summary["ceiling"], 1)

    def test_a_log_without_stage_timings_fails_with_a_hint(self):
        code, out, err = run("stages", str(PLAIN))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("PRIMA_STAGE_TIMING=1", err)

    def test_a_missing_log_raises(self):
        with self.assertRaises(FileNotFoundError):
            run("stages", str(RAW / "no-such.log"))


class Prompts(unittest.TestCase):
    def test_synthetic_with_lengths(self):
        with tempfile.TemporaryDirectory() as out:
            code, text, _ = run("prompts", "synthetic", "--out", out, "--version", "v9", "--lengths", "128,512")
            self.assertEqual(code, 0)
            self.assertIn(f"wrote 2 prompts to {out}/synthetic/v9/", text)
            names = sorted(p.name for p in (Path(out) / "synthetic" / "v9").iterdir())
            self.assertEqual(names, ["manifest.jsonl", "synthetic-v9-128.txt", "synthetic-v9-512.txt"])

    def test_synthetic_defaults_to_every_length(self):
        with tempfile.TemporaryDirectory() as out:
            _, text, _ = run("prompts", "synthetic", "--out", out)
            self.assertIn(f"wrote {len(prompts.SYNTHETIC_LENGTHS)} prompts to {out}/synthetic/v1/", text)

    def test_sharegpt_from_a_local_file_prints_its_report(self):
        chats = [{"id": "a", "conversations": [{"from": "human", "value": "word " * 100}]}]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "chats.json"
            src.write_text(json.dumps(chats))
            code, text, _ = run("prompts", "sharegpt", "--out", tmp, "--lengths", "128", "--count", "1",
                                "--source", str(src))
            self.assertEqual(code, 0)
            first, report = text.splitlines()
            self.assertEqual(first, f"wrote 1 prompts to {tmp}/sharegpt/v1/")
            self.assertEqual(json.loads(report)["scanned"], 1)

    def test_sharegpt_defaults(self):
        # no --source: the default download URL; no --count: 3 per bucket
        with mock.patch.object(cli.prompts, "sharegpt", return_value=([], {})) as builder:
            code, text, _ = run("prompts", "sharegpt", "--out", "somewhere")
        self.assertEqual(code, 0)
        builder.assert_called_once_with("somewhere", "v1", 3, prompts.SHAREGPT_BUCKETS)
        self.assertEqual(text, "wrote 0 prompts to somewhere/sharegpt/v1/\n")  # an empty report isn't printed

    def test_longbench_from_a_local_zip(self):
        rows = [{"_id": "1", "context": "x" * 800, "input": "Q?"}]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "data.zip"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("data/qasper.jsonl", json.dumps(rows[0]))
            code, text, _ = run("prompts", "longbench", "--out", tmp, "--tasks", "qasper", "--count", "1",
                                "--source", str(src))
            self.assertEqual(code, 0)
            self.assertTrue(text.startswith(f"wrote 1 prompts to {tmp}/longbench/v1/"))
            self.assertEqual(json.loads(text.splitlines()[1]), {"truncated": 0})

    def test_longbench_defaults(self):
        with mock.patch.object(cli.prompts, "longbench", return_value=([], {})) as builder:
            run("prompts", "longbench", "--out", "somewhere")
        builder.assert_called_once_with("somewhere", "v1", prompts.LONGBENCH_DEFAULT, 3)

    def test_unknown_dataset_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as e:
            run("prompts", "wikipedia", "--out", "x")
        self.assertEqual(e.exception.code, 2)

    def test_lengths_must_be_numbers(self):
        with self.assertRaises(ValueError):
            run("prompts", "synthetic", "--out", "x", "--lengths", "128,lots")


class EntryPoint(unittest.TestCase):
    def test_python_dash_m_exits_with_mains_code(self):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["prima_pipeline", "stages", str(PLAIN)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # __main__ is already imported above
            with self.assertRaises(SystemExit) as e:
                runpy.run_module("prima_pipeline", run_name="__main__")
        self.assertEqual(e.exception.code, 1)

    def test_no_command_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as e:
            run()
        self.assertEqual(e.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
