"""Tests for the log reader, the stage summary and the benchmark prompts.

The logs in tests/fixtures use the exact print formats of the C++ code.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chain_llm import parse_log, prompts, stages  # noqa: E402

LOGS = Path(__file__).parent / "fixtures"


class ParseLog(unittest.TestCase):
    def setUp(self):
        self.log = parse_log.parse((LOGS / "plain-a.log").read_text())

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
        other = parse_log.parse((LOGS / "plain-b.log").read_text())
        self.assertIsNotNone(self.log["output_sha256"])
        self.assertEqual(self.log["output_sha256"], other["output_sha256"])

    def test_fixed_split_has_no_device_table(self):
        log = parse_log.parse((LOGS / "fixed-split.log").read_text())
        self.assertEqual(log["devices"], {})
        self.assertEqual(log["halda"], {})
        self.assertEqual(log["rank0_window"], (8, 0))

    def test_crashed_run_has_no_timings(self):
        log = parse_log.parse((LOGS / "crashed.log").read_text())
        self.assertIsNone(log["prefill_ms"])
        self.assertIsNone(log["output_sha256"])


class Prompts(unittest.TestCase):
    def test_length_tracks_the_target(self):
        # one token per filler word, so the word count tracks the target length
        self.assertAlmostEqual(len(prompts.synthetic(1024).split()), 1024, delta=40)

    def test_same_text_every_time(self):
        self.assertEqual(prompts.synthetic(512), prompts.synthetic(512))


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
        s = stages.summarize((LOGS / "pipelined.log").read_text())
        self.assertTrue(s["pipelined"])
        self.assertIsNone(s["ceiling"])
        self.assertIsNone(s["ceiling_devices_only"])
        self.assertEqual(s["chunks"], 15)
        text = stages.render(s)
        self.assertIn("this run was pipelined", text)
        self.assertNotIn("best possible pipeline speedup", text)

    def test_unpipelined_run_keeps_its_ceiling(self):
        s = stages.summarize((LOGS / "unpipelined.log").read_text())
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

    def test_no_stage_timings(self):
        self.assertIsNone(stages.summarize("generate: n_ctx = 64, n_batch = 8, n_predict = 1\n"))


if __name__ == "__main__":
    unittest.main()
