"""Edge cases for the log parser and the stage summary: missing sections, odd layouts,
and the line-start rule of the patterns that scan the whole log (parse_log.py, top)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chain_llm import parse_log, stages  # noqa: E402


def allocation(*devices, k=1):
    """Halda's allocation block, as common/common.cpp prints it: (index, window, gpu)."""
    text = f"----- Allocation Strategy (by HiGHS) -----\n\nParameters:\n  - k = {k}\n  - W = 32\n\n"
    for i, w, g in devices:
        text += (f"device-{i}:\n  - Device Index   : {i}\n  - Assignment Set : M4\n"
                 f"  - N Layer Window : {w}\n  - N GPU Layers   : {g}\n\n")
    return text


def stage(decode, chunk, rank, sub, n_tokens, compute_us, send=0, recv=0):
    return (f"stage_timing: decode={decode} chunk={chunk} rank={rank} sub={sub} n_tokens={n_tokens} "
            f"prep_us=0 wait_us=0 compute_us={compute_us} post_us=0 recv_wall_us={recv} send_wall_us={send}\n")


class EmptyAndPartialLogs(unittest.TestCase):
    def test_empty_log(self):
        log = parse_log.parse("")
        self.assertIsNone(log["model"])
        self.assertEqual((log["halda"], log["devices"]), ({}, {}))
        for key in ("load_ms", "prefill_ms", "decode_ms", "world", "rounds", "rank0_window", "output_sha256"):
            self.assertIsNone(log[key], key)

    def test_binary_noise_does_not_raise(self):
        log = parse_log.parse("\x00\xff garbage | Property\n|\n---\n" * 100)
        self.assertEqual(log["devices"], {})

    def test_printed_output_needs_both_ends(self):
        self.assertIsNone(parse_log.printed_output("no generate line\nllama_perf_x"))
        self.assertIsNone(parse_log.printed_output("generate: n_ctx = 1, n_batch = 1, n_predict = 1\nhi\n"))
        self.assertEqual(parse_log.printed_output(
            "generate: n_ctx = 1, n_batch = 1, n_predict = 1\n hi \nllama_perf_x"), "hi")

    def test_model_sizes_and_missing_params(self):
        meta = "llm_load_print_meta: model size       = 770.28 MiB (5.13 BPW)\nllm_load_print_meta: n_layer = x\n"
        m = parse_log.parse(meta)["model"]
        self.assertAlmostEqual(m["size_gib"], 770.28 / 1024)
        self.assertIsNone(m["param_count"])
        self.assertIsNone(m["num_layers"])  # not a number
        self.assertIsNone(m["name"])

    def test_to_int(self):
        self.assertEqual(parse_log.to_int("16"), 16)
        self.assertIsNone(parse_log.to_int("16.5"))
        self.assertIsNone(parse_log.to_int(None))


class LineStarts(unittest.TestCase):
    """The whole-log patterns start with "\\n" for speed; they must still mean "a line that
    starts with ...", including the very first line, and nothing in the middle of a line."""

    def test_first_line_counts(self):
        self.assertEqual(len(parse_log.parse_stage_timings(stage(0, 0, 0, 0, 4, 10))), 1)
        log = parse_log.parse("llm_load_print_meta: n_layer          = 16\n")
        self.assertEqual(log["model"]["num_layers"], 16)

    def test_mid_line_text_does_not_count(self):
        text = "echo: stage_timing: decode=0 chunk=0\n x llm_load_print_meta: n_layer = 16\n"
        self.assertEqual(parse_log.parse_stage_timings(text), [])
        self.assertIsNone(parse_log.parse(text)["model"])

    def test_windows_line_endings(self):
        found = parse_log.parse_stage_timings(stage(0, 0, 0, 0, 4, 10).replace("\n", "\r\n") * 2)
        self.assertEqual([s["compute_us"] for s in found], [10, 10])  # "\r" is stripped by split()

    def test_meta_values_stop_at_the_line_end(self):
        log = parse_log.parse("llm_load_print_meta: arch             = llama   \n\n"
                              "llm_load_print_meta: n_layer          = 16\n")
        self.assertEqual((log["model"]["arch"], log["model"]["num_layers"]), ("llama", 16))


class Halda(unittest.TestCase):
    def test_world_from_the_allocation_when_nothing_else_says(self):
        # no ring line and no device table: count Halda's device blocks
        log = parse_log.parse(allocation((0, 20, 0), (1, 12, 0), k=2))
        self.assertEqual(log["halda"], {0: (20, 0), 1: (12, 0)})
        self.assertEqual(log["rounds"], 2)

    def test_removed_devices_and_the_final_solve(self):
        text = ("[chain-node] llama-cli rank=0/3 master=a next=b threads=2\n"
                + allocation((0, 10, 0), (1, 1, 0), (2, 1, 0))
                + "Remove device device-11 (rank 1) with only 1 layer assigned.\n"
                + allocation((0, 20, 0), (1, 12, 4)))
        log = parse_log.parse(text)
        # the second solve's devices 0 and 1 are the survivors, ranks 0 and 2
        self.assertEqual(log["halda"], {0: (20, 0), 1: (0, 0), 2: (12, 4)})
        self.assertEqual(log["world"], 3)

    def test_more_device_blocks_than_devices(self):
        text = "[chain-node] llama-cli rank=0/1 master=a next=a threads=2\n" + allocation((0, 32, 0), (1, 8, 0))
        self.assertEqual(parse_log.parse(text)["halda"], {0: (32, 0)})  # block 1 has no rank to go to


class DeviceTable(unittest.TestCase):
    def test_table_at_the_end_of_the_log(self):
        text = "| Property | Rank 0 | Rank 1\n---\n| Device Name | a | b\n| GPU Metal | 0 | 1"
        self.assertEqual(parse_log.parse_device_table(text),
                         {0: {"Device Name": "a", "GPU Metal": "0"}, 1: {"Device Name": "b", "GPU Metal": "1"}})

    def test_short_rows_fill_what_they_have(self):
        text = "| Property | Rank 0 | Rank 1\n| Device Name | a\n\n| Not | in | table\n"
        self.assertEqual(parse_log.parse_device_table(text), {0: {"Device Name": "a"}, 1: {}})


class StageSummary(unittest.TestCase):
    TWO_CHUNKS = (stage(0, 0, 0, 0, 4, 1000, send=10)
                  + stage(0, 0, 1, 0, 4, 2000, recv=1010, send=3010)
                  + stage(0, 1, 0, 0, 2, 1000, send=5000)
                  + stage(0, 1, 1, 0, 2, 2000, recv=5000, send=7000)
                  + stage(1, 0, 0, 0, 1, 9000))

    def test_without_a_token_count_the_prompt_is_the_multi_token_chunks(self):
        found = parse_log.parse_stage_timings(self.TWO_CHUNKS)
        self.assertEqual(len(stages.prompt_stages(found)), 4)
        self.assertEqual(len(stages.prompt_stages(found, prompt_tokens=4)), 2)  # first chunk only

    def test_a_parsed_log_can_be_passed_in(self):
        text = self.TWO_CHUNKS + "llama_perf_context_print: prompt eval time = 9.00 ms / 6 tokens\n"
        self.assertEqual(stages.summarize(text, parse_log.parse(text)), stages.summarize(text))

    def test_links_and_ceiling(self):
        s = stages.summarize(self.TWO_CHUNKS)
        self.assertEqual(s["chunks"], 2)  # no token count: decode 1 (one token) is left out
        self.assertEqual(s["links_ms"], {"0->1": 1.0})
        self.assertEqual(s["bottleneck"], "rank 1")
        self.assertEqual(s["ceiling"], round(7.0 / 4.0, 2))

    def test_all_zero_times_have_no_ceiling(self):
        s = stages.summarize(stage(0, 0, 0, 0, 4, 0) + stage(0, 0, 1, 0, 4, 0))
        self.assertIsNone(s["ceiling"])
        self.assertIsNone(s["ceiling_devices_only"])
        self.assertIn("best possible pipeline speedup: unknown (unknown counting devices only)", stages.render(s))


if __name__ == "__main__":
    unittest.main()
