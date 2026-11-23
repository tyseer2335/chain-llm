"""Where prompt sets come from: downloads (mocked), the download cache, the streaming
JSON reader, and the choices sharegpt() and longbench() make along the way."""

import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from prima_pipeline import prompts


def chat(cid, *turns):
    """A ShareGPT conversation; turns alternate human, gpt, human, ..."""
    return {"id": cid, "conversations": [
        {"from": "human" if i % 2 == 0 else "gpt", "value": v} for i, v in enumerate(turns)]}


class FakeResponse(io.BytesIO):
    """What urllib.request.urlopen returns, enough for `with` and read()."""


class Downloads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_sharegpt_streams_a_url(self):
        body = json.dumps([chat("a", "word " * 100)]).encode()
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(body)) as urlopen:
            records, _ = prompts.sharegpt(self.root, "v1", 1, [128], source="https://example.org/chats.json")
        urlopen.assert_called_once_with("https://example.org/chats.json", timeout=60)
        self.assertEqual([r["source_id"] for r in records], ["a"])

    def test_cached_downloads_once(self):
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as z:
            z.writestr("data/qasper.jsonl", json.dumps({"_id": "1", "context": "c" * 400, "input": "Q?"}))
        url = "https://example.org/data.zip"
        with mock.patch.dict(os.environ, {"PRIMA_DATA_CACHE": str(self.root / "cache")}), \
                mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: FakeResponse(zipped.getvalue())) as urlopen:
            first = prompts.cached(url, "longbench-data.zip")
            second = prompts.cached(url, "longbench-data.zip")
            records, _ = prompts.longbench(self.root / "out", "v1", ["qasper"], 1, source=url)
        self.assertEqual(urlopen.call_count, 1)  # longbench() found the cached file too
        self.assertEqual(first, second)
        self.assertEqual(first, self.root / "cache" / "longbench-data.zip")
        self.assertFalse((self.root / "cache" / "longbench-data.part").exists())  # renamed once complete
        self.assertEqual(len(records), 1)

    def test_a_failed_download_leaves_no_cached_file(self):
        class Broken(FakeResponse):
            def read(self, n=-1):
                raise OSError("connection reset")
        with mock.patch.dict(os.environ, {"PRIMA_DATA_CACHE": str(self.root)}), \
                mock.patch("urllib.request.urlopen", return_value=Broken(b"")):
            with self.assertRaises(OSError):
                prompts.cached("https://example.org/data.zip", "lb.zip")
        self.assertFalse((self.root / "lb.zip").exists())  # the next run downloads again

    def test_cache_folder_defaults_to_home(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):  # restores os.environ after
            os.environ.pop("PRIMA_DATA_CACHE", None)
            with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"zip")):
                path = prompts.cached("https://example.org/x.zip", "x.zip")
        self.assertEqual(path, self.root / ".cache" / "prima-pipeline" / "x.zip")

    def test_local_sources_are_used_as_they_are(self):
        self.assertEqual(prompts.cached("/data/lb.zip", "lb.zip"), "/data/lb.zip")
        src = self.root / "x.json"
        src.write_bytes(b"[]")
        with prompts.open_source(src) as f:
            self.assertEqual(f.read(), b"[]")


class JsonStream(unittest.TestCase):
    def read(self, data, chunk=4):
        return list(prompts.iter_json_array(io.BytesIO(data), chunk=chunk))

    def test_every_chunk_size_gives_the_same_items(self):
        items = [{"a": [1, 2]}, "xéy", 123456, -1.5e3, True, None, []]
        data = json.dumps(items, ensure_ascii=False).encode()
        for chunk in (1, 2, 3, 5, 64, 1 << 20):
            self.assertEqual(self.read(data, chunk), items, chunk)

    def test_numbers_cut_by_a_chunk_boundary(self):
        # "12" of "123" is a whole number on its own; it must wait for the next chunk
        self.assertEqual(self.read(b"[1, 23, 456]", chunk=1), [1, 23, 456])
        self.assertEqual(self.read(b"[123]", chunk=2), [123])
        # "-1500." and "2e" decode as -1500 and 2 if taken too early
        for chunk in range(1, 12):
            self.assertEqual(self.read(b"[-1500.25,2e3]", chunk), [-1500.25, 2000.0], chunk)

    def test_whitespace_and_empty_array(self):
        self.assertEqual(self.read(b" \n\t[ ] "), [])
        self.assertEqual(self.read(b"[\r\n 1 ,\n 2 \n]"), [1, 2])

    def test_not_an_array(self):
        for data in (b'{"a": 1}', b"1", b"x["):
            with self.assertRaisesRegex(ValueError, "expected a JSON array"):
                self.read(data)

    def test_empty_stream(self):
        for data in (b"", b"  \n"):
            with self.assertRaisesRegex(ValueError, "expected a JSON array"):
                self.read(data)

    def test_cut_off_downloads(self):
        for data in (b"[", b'[{"a": 1}', b'[{"a": 1},', b'[{"a": 1}, {"b"', b"[1, 2"):
            with self.assertRaisesRegex(ValueError, "ended early"):
                self.read(data)

    def test_items_before_a_cut_are_still_yielded(self):
        stream = prompts.iter_json_array(io.BytesIO(b'[{"a": 1}, {"b": 2}, {"c"'), chunk=4)
        self.assertEqual([next(stream), next(stream)], [{"a": 1}, {"b": 2}])
        with self.assertRaises(ValueError):
            next(stream)

    def test_invalid_utf8(self):
        with self.assertRaises(UnicodeDecodeError):
            self.read(b'["\xff"]')


class ShareGPTChoices(unittest.TestCase):
    def build(self, convs, **kw):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "chats.json"
            src.write_text(json.dumps(convs))
            return prompts.sharegpt(tmp, "t", source=src, **kw)

    def test_stops_after_max_scan(self):
        convs = [chat(str(i), "word " * 100) for i in range(5)]
        records, report = self.build(convs, per_bucket=10, buckets=[128], max_scan=2)
        self.assertEqual((len(records), report["scanned"]), (2, 3))  # the third is read, then stops
        self.assertEqual(report["short_buckets"], {128: 2})

    def test_stops_once_every_bucket_is_full(self):
        convs = [chat(str(i), "word " * 100) for i in range(5)]
        records, report = self.build(convs, per_bucket=1, buckets=[128])
        self.assertEqual((len(records), report["scanned"], report["short_buckets"]), (1, 2, {}))

    def test_too_long_and_other_buckets_are_skipped(self):
        convs = [
            chat("long", "word " * (prompts.CAP_TOKENS + 10)),
            chat("mid", "word " * 500),           # about 625 tokens: the 512 bucket, not asked for
            chat("blank", "   ", "reply"),        # blank turns don't count
            {"id": "none"},                       # no conversations at all
            chat("ok", "word " * 100),
        ]
        records, report = self.build(convs, per_bucket=1, buckets=[128])
        self.assertEqual([r["source_id"] for r in records], ["ok"])
        self.assertEqual((report["skipped_too_long"], report["skipped_empty"]), (1, 2))

    def test_trailing_assistant_turns_are_dropped(self):
        records, _ = self.build([chat("a", "question " * 60, "answer", "more?", "last answer")],
                                per_bucket=1, buckets=[128])
        self.assertEqual(records[0]["num_turns"], 3)


class Helpers(unittest.TestCase):
    def test_mostly_english(self):
        self.assertTrue(prompts.mostly_english(""))
        self.assertTrue(prompts.mostly_english("plain ascii"))
        self.assertTrue(prompts.mostly_english("a" * 95 + "é" * 5))   # exactly 95%
        self.assertFalse(prompts.mostly_english("a" * 94 + "é" * 6))
        self.assertFalse(prompts.mostly_english("你好"))
        self.assertTrue(prompts.mostly_english("你好", share=0))

    def test_estimate_and_buckets(self):
        self.assertEqual(prompts.estimate_tokens(""), 1)
        self.assertEqual(prompts.estimate_tokens("x" * 4000), 1000)
        self.assertEqual(prompts.bucket_of(1), 128)
        self.assertEqual(prompts.bucket_of(1000), 1024)
        self.assertEqual(prompts.bucket_of(700), 512)    # 512 and 1024 split at about 724
        self.assertEqual(prompts.bucket_of(750), 1024)
        self.assertEqual(prompts.bucket_of(10 ** 6), 16384)
        self.assertEqual(prompts.bucket_of(300, [128, 4096]), 128)

    def test_spread(self):
        rows = [{"_id": str(n), "context": "x" * (4 * n)} for n in (100, 1000, 10000)]
        self.assertEqual(prompts.spread([], 3), [])
        self.assertEqual(prompts.spread(rows, 0), [])
        self.assertEqual([r["_id"] for r in prompts.spread(rows, 1)], ["100"])
        self.assertEqual([r["_id"] for r in prompts.spread(rows, 3)], ["100", "1000", "10000"])
        # more picks asked than records: each record once
        self.assertEqual(sorted(r["_id"] for r in prompts.spread(rows, 5)), ["100", "1000", "10000"])

    def test_spread_of_empty_records(self):
        rows = [{"_id": "a"}, {"_id": "b", "context": None, "input": None}]
        self.assertEqual(len(prompts.spread(rows, 2)), 2)  # estimate_tokens never returns 0

    def test_longbench_skips_blank_lines_and_handles_no_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "data.zip"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("data/lcc.jsonl", "\n" + json.dumps({"_id": "1", "context": "code()"}) + "\n\n")
            records, report = prompts.longbench(tmp, "t", ["lcc"], 2, source=src)
            self.assertEqual([r["task_type"] for r in records], ["code"])
            text = (Path(tmp) / "longbench" / "t" / f"{records[0]['prompt_id']}.txt").read_text()
            self.assertEqual(text, "code()")


if __name__ == "__main__":
    unittest.main()
