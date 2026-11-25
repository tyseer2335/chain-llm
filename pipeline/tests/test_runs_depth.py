"""In-depth tests of runs.build, the step that decides what reaches the database.

runs.py lists every edge case tested here and why it was chosen ("Edge cases and their
tests" in its docstring). In short, three kinds:

  bugs this pipeline really had (#13, #30, #31), so they stay fixed;
  input that used to stop the whole nightly ingest or would roll back the database
  load, from the rule in runs.py that build() never raises and only accepts rows
  Postgres can store;
  real configurations from our cluster runs, which have to come out right.

Accepted rows are checked against sql/schema.sql itself (column types, NOT NULL, CHECK
and numeric ranges), so these tests need no database and follow the schema if it
changes. Runs are copies of the fixture runs with one thing changed.
"""

import csv
import json
import math
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from prima_pipeline import ingest, parse_log, runs

HERE = Path(__file__).parent
RAW = HERE / "fixtures" / "raw"
SCHEMA = HERE.parent / "sql" / "schema.sql"

GOOD = RAW / "runs" / "20261022T150000Z"  # Halda, 4 devices (hetero-4), Llama 3.1 8B (32 layers)
PIPELINED = RAW / "runs" / "20261122T042500Z"  # laptop low-memory ring, layer_window 2,2,2, pipelining on
SEQUENTIAL = RAW / "runs" / "20261122T042600Z"  # the same prompt and ring with pipelining off
LEGACY = RAW / "runs" / "20261022T150500Z"  # meta.txt from before meta.json
REAL = HERE / "fixtures" / "real" / "runs" / "20261022T041842Z"  # prod: Halda dropped ranks 1-3

PROMPT_IDS = {"synthetic-v1-512", "docs-v1-926"}
ENV = "prima-test"

# Values a hand-edited, truncated or wrongly generated meta.json can hold. JSON allows
# NaN and Infinity (Python writes them), huge integers, "\u0000" and lone surrogates.
BAD_VALUES = [
    None, True, False, 0, -1, 1.5, 10**400, float("nan"), float("inf"),
    "", " ", "x", "-4", "8 8", "\x00", "\ud800", "9" * 400,
    [], [None], ["x"], {}, {"a": 1},
]
# What a crash, a cut-off upload or a hand edit can leave where rank0.log prints a number
LOG_VALUES = ["", "0", "-1", "1.2.3", "1..5", ".5", "nan", "inf", "x", "0.000001", "99999999999", "9" * 400]


# --- what Postgres will accept ------------------------------------------------

def schema_columns(table):
    """{column: (type, not_null, check)} for `table`, read from sql/schema.sql.

    check is (operator, number) from a "CHECK (col >= n)" clause, or None.
    """
    body = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\n\);", SCHEMA.read_text(), re.S)[1]
    columns = {}
    for line in body.splitlines():
        m = re.match(r"\s+([a-z_0-9]+)\s+(double precision|numeric\(\d+, \d+\)|[a-z]+(?:\[\])?)(.*)", line)
        if not m:
            continue  # comments, PRIMARY KEY (...)
        check = re.search(rf"CHECK \({m[1]} (>=|>) (\d+)\)", m[3])
        columns[m[1]] = (m[2], "NOT NULL" in m[3] or "PRIMARY KEY" in m[3],
                         (check[1], int(check[2])) if check else None)
    return columns


def postgres_reads(kind, text):
    """Would COPY read the CSV cell `text` as a value of type `kind`? (Non-finite numbers
    count as no: Postgres takes NaN for double precision, but it is never a real value.)"""
    if kind in ("integer", "bigint"):
        bound = 2**31 if kind == "integer" else 2**63
        return re.fullmatch(r"-?[0-9]+", text) is not None and -bound <= int(text) < bound
    if kind in ("real", "double precision") or kind.startswith("numeric"):
        try:
            x = float(text)
        except ValueError:
            return False
        if kind.startswith("numeric"):
            p, s = map(int, re.findall(r"\d+", kind))
            return math.isfinite(x) and abs(round(x, s)) < 10 ** (p - s)
        return math.isfinite(x) and (kind != "real" or abs(x) < 3.4e38)  # real is a 4-byte float
    if kind == "timestamptz":
        try:
            return datetime.fromisoformat(text).tzinfo is not None
        except ValueError:
            return False
    if kind == "integer[]":
        return re.fullmatch(r"\{(-?[0-9]+(,-?[0-9]+)*)?\}", text) is not None and all(
            abs(int(v)) < 2**31 for v in re.findall(r"-?[0-9]+", text))
    if kind == "jsonb":
        try:
            json.loads(text)
        except ValueError:
            return False
        return "\\u0000" not in text
    return True  # text, text[]: checked for NUL and encoding below


class Case(unittest.TestCase):
    """A fresh copy of a fixture run per test, to change one thing at a time."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.n = 0

    def copy(self, source=GOOD, name=None, meta=None, raw_meta=None, log=None):
        """Copy `source`; meta: keys to set (... removes one); raw_meta: meta.json as text;
        log: a function of the log text, or bytes for the whole log."""
        self.n += 1
        folder = Path(self.tmp.name) / str(self.n) / (name or source.name)
        shutil.copytree(source, folder)
        if raw_meta is not None:
            (folder / "meta.json").write_text(raw_meta, encoding="utf-8")
        elif meta is not None:
            m = json.loads((folder / "meta.json").read_text())
            m.update(meta)
            (folder / "meta.json").write_text(json.dumps({k: v for k, v in m.items() if v is not ...}))
        if isinstance(log, bytes):
            (folder / "rank0.log").write_bytes(log)
        elif log is not None:  # as bytes: text mode would write "\r\n" on Windows
            path = folder / "rank0.log"
            path.write_bytes(log(path.read_bytes().decode("utf-8")).encode("utf-8"))
        return folder

    def build(self, folder):
        return runs.build(folder, ENV, PROMPT_IDS)

    def accepted(self, folder):
        """build() the run, check it was accepted and that Postgres would load its rows."""
        r = self.build(folder)
        self.assertTrue(r.ok, r.reasons)
        self.assertLoads(r)
        return r

    def rejected(self, folder, reason):
        """build() the run and check it was rejected with `reason` (a prefix of one)."""
        r = self.build(folder)
        self.assertFalse(r.ok, "accepted")
        self.assertTrue(any(x.startswith(reason) for x in r.reasons), r.reasons)
        self.assertLoads(r)
        return r

    def assertLoads(self, r):
        """Postgres would load `r`: every row fits sql/schema.sql, and the CSVs can be written."""
        tables = ([("models", [r.model]), ("runs", [r.run]), ("run_devices", r.devices)] if r.ok else
                  [("rejected_runs", [{"run_id": r.run_id, "raw_key": r.raw_key, "reasons": r.reasons}])])
        for table, rows in tables:
            schema = schema_columns(table)
            for row in rows:
                for column in ingest.COLUMNS[table]:
                    kind, not_null, check = schema[column]
                    value = ingest.cell(row.get(column))
                    if value is None:
                        self.assertFalse(not_null, f"{table}.{column} is NOT NULL")
                        continue
                    text = str(value)
                    self.assertNotIn("\x00", text, f"{table}.{column}")
                    text.encode("utf-8")  # raises for a lone surrogate
                    self.assertTrue(postgres_reads(kind, text), f"{table}.{column} ({kind}): {text[:60]!r}")
                    if check:
                        op, n = check
                        self.assertTrue(float(text) >= n if op == ">=" else float(text) > n,
                                        f"{table}.{column} CHECK {op} {n}: {text}")
            with open(Path(self.tmp.name) / f"{table}.csv", "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows([[ingest.cell(row.get(c)) for c in ingest.COLUMNS[table]] for row in rows])


def without_halda(text):
    """The log of a run with a fixed split: no device table, no allocation by Halda."""
    return re.sub(r"\| Property.*?\n(?=\n)", "", text.split("----- Allocation Strategy")[0], flags=re.S) + \
        "\nUsing window size" + text.split("Using window size", 1)[1]


# --- bugs this pipeline had -------------------------------------------------------

class DocumentedBugs(Case):
    def test_halda_drop_maps_final_allocation_to_ranks(self):
        """#13: when Halda drops a weak device it solves again for the survivors and
        numbers them 0, 1, 2 again. The parser once mixed both blocks, so a run on rank 0
        alone was stored as using four devices. Dropping a middle rank is the hard case:
        the second block's index 1 is rank 2, not rank 1."""
        second = "Remove device ip-10-42-1-11 (rank 1) with only 1 layer assigned.\n\n" \
                 "----- Allocation Strategy (by HiGHS) -----\n\nParameters:\n  - k = 1\n  - W = 32\n\n" + "".join(
                     f"ip-10-42-1-1{i}:\n  - Device Index   : {i}\n  - Assignment Set : M4\n"
                     f"  - N Layer Window : {w}\n  - N GPU Layers   : 0\n\n" for i, w in enumerate([12, 12, 8]))
        r = self.accepted(self.copy(log=lambda t: t.replace("\nUsing window size", "\n" + second + "Using window size")))
        self.assertEqual(r.run["layer_window"], [12, 0, 12, 8])
        self.assertEqual([d["layer_window"] for d in r.devices], [12, 0, 12, 8])
        self.assertEqual((r.run["world"], r.run["active_devices"]), (4, 3))
        self.assertIn("device_dropped", r.run["flags"])

    def test_pipelined_and_sequential_runs_compare(self):
        """#30: pipelined runs were stored as system prima.cpp, which left
        speedup_vs_baseline empty, and rank 0's "pipeline: on" note, which stderr mixes
        into the printed text, made identical outputs look different."""
        self.assertIn("pipeline: on", (PIPELINED / "rank0.log").read_text())
        on, off = self.accepted(self.copy(PIPELINED)), self.accepted(self.copy(SEQUENTIAL))
        self.assertEqual((on.run["system"], off.run["system"]), ("prima-batched", "prima.cpp"))
        self.assertEqual((on.run["prompt_id"], on.run["chunk_size"]), (off.run["prompt_id"], 64))
        self.assertEqual(on.run["output_sha256"], off.run["output_sha256"])
        self.assertIsNotNone(on.run["output_sha256"])

    def test_rounds_for_real_layer_splits(self):
        """#31: fixed splits got no rounds (Halda prints its own; a fixed split needs
        layers / window total, rounded up). The splits are the ones in the report and the
        laptop correctness runs, including partial last rounds."""
        for source, window, rounds in [
            (GOOD, "12,12,6,2", 1), (GOOD, "6,6,3,1", 2), (GOOD, "2,2,2,2", 4),  # 32 layers, cluster runs
            (SEQUENTIAL, "8,8", 1), (SEQUENTIAL, "5,5,6", 1), (SEQUENTIAL, "2,3,3", 2),  # 16 layers, laptop
            (SEQUENTIAL, "2,6,2", 2), (SEQUENTIAL, "2,2,2", 3),
        ]:
            with self.subTest(window=window):
                log = without_halda if source is GOOD else None
                r = self.accepted(self.copy(source, meta={"layer_window": window}, log=log))
                self.assertEqual((r.run["scheduler"], r.run["rounds"]), ("fixed", rounds))
                self.assertEqual(r.run["layer_window"], [int(w) for w in window.split(",")])

    def test_cold_cache_flag_needs_true(self):
        """#31: COLD=1 runs are flagged cold_cache. run-prompt.sh writes a JSON boolean;
        anything else, like the string "false", must not mark a warm run as cold."""
        for value, flagged in [(True, True), (False, False), ("false", False), ("true", False), (1, False), (..., False)]:
            with self.subTest(value=value):
                r = self.accepted(self.copy(meta={"cold_cache": value}))
                self.assertEqual("cold_cache" in r.run["flags"], flagged)
                self.assertNotIn("bad_meta_value", r.run["flags"])


# --- correct input ---------------------------------------------------------------

class GoodInput(Case):
    def test_good_runs_fit_the_schema(self):
        """Every kind of run we have (Halda, pipelined, sequential, legacy, real prod)
        is accepted with rows that fit the schema and no bad_meta_value flag."""
        for source in (GOOD, PIPELINED, SEQUENTIAL, LEGACY, REAL):
            with self.subTest(run=source.name):
                r = runs.build(source, ENV, PROMPT_IDS)
                self.assertTrue(r.ok, r.reasons)
                self.assertLoads(r)
                self.assertNotIn("bad_meta_value", r.run["flags"])

    def test_start_time_offsets_and_naive_times(self):
        """A started_at with a UTC offset keeps its instant; one with no zone is UTC."""
        for value in ("2026-11-22T00:25:00-04:00", "2026-11-22T04:25:00", "2026-11-22T04:25:00Z"):
            with self.subTest(value=value):
                r = self.accepted(self.copy(meta={"started_at": value}))
                self.assertEqual(datetime.fromisoformat(r.run["started_at"]),
                                 datetime(2026, 11, 22, 4, 25, tzinfo=timezone.utc))

    def test_cluster_shorter_than_the_ring(self):
        """The log shows 4 ranks but meta lists 3 nodes (a profile edited mid-run): every
        rank still gets a device row, with the missing node's fields null."""
        nodes = json.loads((GOOD / "meta.json").read_text())["cluster"][:3]
        r = self.accepted(self.copy(meta={"cluster": nodes, "profile": ...}))
        self.assertEqual((r.run["world"], len(r.devices)), (4, 4))
        self.assertEqual(r.run["cluster"], "desktop+laptop1+laptop2")
        self.assertEqual((r.devices[3]["node_name"], r.devices[3]["ram_limit_gb"]), (None, None))
        self.assertEqual(r.devices[3]["cpu_gflops_q4k"], 40.7)  # Halda's measurement is still there

    def test_layer_window_forms_prima_accepts(self):
        """LAYER_WINDOW= is typed by hand and recorded as text; prima.cpp skips spaces
        and a trailing comma, and up to 32 entries."""
        for value in ("2,2,2", " 2, 2 ,2 ", "2,2,2,", [2, 2, 2], ["2", "2", "2"]):
            with self.subTest(value=value):
                r = self.accepted(self.copy(SEQUENTIAL, meta={"layer_window": value}))
                self.assertEqual((r.run["layer_window"], r.run["rounds"]), ([2, 2, 2], 3))
        r = self.accepted(self.copy(SEQUENTIAL, meta={"layer_window": ",".join(["1"] * 32)}))
        self.assertEqual(len(r.run["layer_window"]), 32)


# --- bad input: rejected with a reason, never an exception ---------------------------

class Rejected(Case):
    def test_meta_json_that_is_not_an_object(self):
        """null, [], "x" and 3 are valid JSON, so json.loads accepts them; build() used to
        crash on meta.get() and stop the whole ingest."""
        for raw in ("null", "[1, 2]", '"x"', "3", "true"):
            with self.subTest(meta=raw):
                self.rejected(self.copy(raw_meta=raw), "unreadable meta: meta.json is not a JSON object")

    def test_deeply_nested_meta_json(self):
        """json.loads raises RecursionError, not ValueError, past Python's recursion limit."""
        raw = '{"cluster": ' + "[" * 100_000 + "]" * 100_000 + "}"
        self.rejected(self.copy(raw_meta=raw), "unreadable meta: ")

    def test_identity_fields_must_be_text(self):
        """model, system and prompt_id say what the run is: guessing one would put the run
        under the wrong model, or count a pipelined run as the baseline."""
        for key, value, reason in [
            ("model", 123, "no model in meta"),
            ("model", ["/models/a.gguf"], "no model in meta"),
            ("model", "/models/a\x00.gguf", "no model in meta"),
            ("system", 1, "system in meta is not text"),
            ("system", ["prima-batched"], "system in meta is not text"),
            ("prompt_id", ["synthetic-v1-512"], "prompt_id in meta is not text"),  # used to be unhashable
            ("prompt_id", {"id": 1}, "prompt_id in meta is not text"),
            ("prompt_id", 42, "prompt_id in meta is not text"),
        ]:
            with self.subTest(key=key, value=value):
                self.rejected(self.copy(meta={key: value}), reason)

    def test_layer_window_prima_would_refuse(self):
        """A fixed split prima.cpp's own --layer-window parser refuses (common/arg.cpp),
        or "8 8 8", which prima.cpp reads as [8] so it isn't the split meta describes."""
        reason = "layer_window in meta is not a list of positive layer counts"
        for value in ("2 2 2", "2,x,2", "2;2;2", "0,2,2", "-4,2,2", "2.5,2,2", " , ",
                      ",".join(["1"] * 33), [2, None, 2], [True, 2, 2], [2.5, 2, 2], 5, {"a": 1}):
            with self.subTest(value=value):
                self.rejected(self.copy(SEQUENTIAL, meta={"layer_window": value}), reason)
        # when Halda chose the split, meta's layer_window isn't used, so it can't hurt
        self.accepted(self.copy(GOOD, meta={"layer_window": "2,x,2"}))

    def test_cluster_that_is_not_a_list_of_nodes(self):
        """A missing cluster is an older node and only flagged; a malformed one means a
        corrupt file, and every device row would come from it."""
        for value in ("hetero-4", {"nodes": []}, ["desktop", "phone"], [{"name": "a"}, 7], 5):
            with self.subTest(value=value):
                self.rejected(self.copy(meta={"cluster": value}), "cluster in meta is not a list of nodes")
        for value in (None, [], ...):
            with self.subTest(value=value):
                self.assertIn("no_cluster_config", self.accepted(self.copy(meta={"cluster": value})).run["flags"])

    def test_impossible_run_id_date(self):
        """A run id shaped like a UTC stamp but with no such date used to raise in strptime."""
        for name in ("20261399T000000Z", "20260230T120000Z", "20261122T250000Z"):
            with self.subTest(run_id=name):
                self.rejected(self.copy(name=name, meta={"started_at": ...}),
                              "no start time (meta.json started_at or a <UTC stamp> run id)")
                self.accepted(self.copy(name=name))  # meta's started_at is enough


# --- bad input: kept, with what can't be stored as null ------------------------------

class Nulled(Case):
    def test_bad_descriptive_values_become_null(self):
        """Values that describe a run but don't identify it: the run is worth keeping, so
        an unusable value becomes null and the run is flagged bad_meta_value. Before,
        "abc" or "two" went to the CSV and rolled back the whole database load."""
        nodes = json.loads((GOOD / "meta.json").read_text())["cluster"]
        nodes[0] |= {"cpus": "two", "ram_limit": "1.2.3g"}
        nodes[1] |= {"disk_mbps": 2.5, "name": 7}
        nodes[2] |= {"net_delay_ms": -3}
        nodes[3] |= {"net_mbit": 10**12}
        r = self.accepted(self.copy(meta={"chunk_size": "abc", "image": 5, "env": ["x"], "profile": {},
                                          "cluster": nodes}))
        self.assertIn("bad_meta_value", r.run["flags"])
        self.assertEqual((r.run["chunk_size"], r.run["image"], r.run["env"]), (None, None, ENV))
        self.assertEqual(r.run["cluster"], "desktop+?+laptop2+phone")  # label from node names
        d = r.devices
        self.assertEqual((d[0]["cpu_limit"], d[0]["ram_limit_gb"]), (None, None))
        self.assertEqual((d[1]["disk_limit_mbps"], d[1]["node_name"]), (None, None))
        self.assertEqual((d[2]["net_delay_ms"], d[3]["net_limit_mbit"]), (None, None))
        self.assertEqual((d[0]["disk_limit_mbps"], d[3]["ram_limit_gb"]), (400, 1.0))  # the rest is kept

    def test_numbers_written_as_text_are_kept(self):
        """A hand-written meta.json may quote its numbers; they are fine, so no flag."""
        nodes = json.loads((GOOD / "meta.json").read_text())["cluster"]
        nodes[0] |= {"cpus": "2", "disk_mbps": " 400 ", "net_delay_ms": "2.5"}
        r = self.accepted(self.copy(meta={"chunk_size": "128", "cluster": nodes}))
        self.assertEqual(r.run["chunk_size"], 128)
        self.assertEqual((r.devices[0]["cpu_limit"], r.devices[0]["disk_limit_mbps"], r.devices[0]["net_delay_ms"]),
                         (2.0, 400, 2.5))
        self.assertNotIn("bad_meta_value", r.run["flags"])

    def test_cut_off_stage_line_is_skipped(self):
        """A stage timing line cut short between two keys parses fine but lacks the keys
        the stage summary reads, which raised KeyError inside build()."""
        def cut(text):
            first = text.index("\nstage_timing:") + 1
            return text[:first] + "stage_timing: decode=0 chunk=0 rank=1" + text[text.index("\n", first):]
        folder = self.copy(PIPELINED, log=cut)
        r = self.accepted(folder)
        self.assertEqual(len(parse_log.parse_stage_timings((folder / "rank0.log").read_text())), 149)
        self.assertTrue(all(d["prefill_compute_ms"] is not None for d in r.devices))

    def test_log_with_nul_and_invalid_utf8(self):
        """Postgres text and jsonb refuse NUL; a crashing process can leave NULs and
        broken UTF-8 in its output. The log's fingerprint still covers its exact bytes."""
        raw = re.sub(rb"(\| Device Name\s+\| ip-10-)", b"\\1\x00", (GOOD / "rank0.log").read_bytes(), count=1)
        self.assertIn(b"ip-10-\x0042-1", raw)
        raw += b"\n\xff\xfe\x00 trailing garbage\n"
        r = self.accepted(self.copy(log=raw))
        self.assertEqual(r.devices[0]["device_name"], "ip-10-42-1")
        self.assertNotEqual(r.log_sha256, runs.build(GOOD, ENV, PROMPT_IDS).log_sha256)


# --- bad numbers in rank0.log ----------------------------------------------------------

def sub(pattern, value):
    """A log edit: put `value` in place of the first match of `pattern`'s one group."""
    def edit(text):
        m = re.search(pattern, text)
        assert m, pattern  # the fixture must have the field, or the test proves nothing
        return text[:m.start(1)] + value + text[m.end(1):]
    return edit


class LogInput(Case):
    """rank0.log comes from our C++ code, but a crash, a cut-off upload or a hand edit can
    leave anything in it. Each of these used to raise or roll back the load."""

    def test_malformed_log_numbers(self):
        """"[\\d.]+" matched "1.2.3", and float() then raised. A malformed number now
        reads as missing, with the usual consequence for that field."""
        r = self.rejected(self.copy(log=sub(r"prompt eval time =\s*([\d.]+)", "1.2.3")),
                          "no prefill timing in log")
        r = self.accepted(self.copy(log=sub(r"load time =\s*([\d.]+)", "1..5")))
        self.assertIsNone(r.run["load_ms"])
        r = self.accepted(self.copy(log=sub(r"temp = ([\d.]+)", "0.8.1")))
        self.assertIsNone(r.run["temperature"])
        self.assertIn("sampled_output", r.run["flags"])  # unknown temperature: outputs can't be compared
        r = self.accepted(self.copy(log=sub(r"model params\s+= ([\d.]+)", "9" * 400)))  # inf; round(inf) raised
        self.assertIsNone(r.model["param_count"])

    def test_log_numbers_too_big_for_their_columns(self):
        """Values that parse but don't fit their column would have rolled back the load."""
        for pattern, value, column in [
            (r"ms /\s*(\d+) tokens", "999999999999", "prompt_tokens"),
            (r"n_layer\s+= (\d+)", "99999999999", "num_layers"),
            (r"temp = ([\d.]+)", "1" + "0" * 50, "temperature"),  # too big for a 4-byte real
            (r"total time =\s*([\d.]+)", "9" * 400, "total_ms"),  # inf
            (r"N Layer Window : (\d+)", "99999999999", "layer_window"),
        ]:
            with self.subTest(column=column):
                r = self.rejected(self.copy(log=sub(pattern, value)), "number out of range in rank0.log: ")
                self.assertIn(column, r.reasons[0])

    def test_more_devices_than_prima_supports(self):
        """prima.cpp holds one layer window per device in a 32-entry array, so a log
        claiming more is corrupt. A world of 99999 also built 99999 device rows."""
        r = self.accepted(self.copy(log=sub(r"rank=0/(\d+)", "32")))  # the most prima.cpp can run
        self.assertEqual(len(r.devices), 32)
        self.rejected(self.copy(log=sub(r"rank=0/(\d+)", "1000")), "1000 devices: more than prima.cpp can run")
        self.rejected(self.copy(log=sub(r"rank=0/(\d+)", "99999999999")), "number out of range in rank0.log: world")

    def test_device_table_oddities_become_null(self):
        """Halda's table is a measurement, so a bad cell nulls that cell, not the run.
        C's printf writes "nan" and "inf"; a header cut to "Rank" raised IndexError."""
        log = sub(r"\| (Rank 1)", "Rank")
        for pattern, value in [(r"GFLOPS\)\s*\| (\S+)", "nan"), (r"Number of CPU cores\s+\| (\S+)", "99999999999"),
                               (r"Disk Read Seq Speed \(GB/s\)\s+\| (\S+)", "inf")]:
            log = (lambda edit, inner: lambda text: edit(inner(text)))(sub(pattern, value), log)
        r = self.accepted(self.copy(log=log))
        d = r.devices
        self.assertEqual((d[0]["cpu_gflops_f32"], d[0]["cpu_cores"], d[0]["disk_read_seq_gbps"]), (None, None, None))
        self.assertIsNone(d[1]["device_name"])  # its column has no rank, so it is skipped
        self.assertEqual(d[3]["cpu_gflops_q4k"], 40.7)  # the other columns keep their places


# --- every key, every bad value ------------------------------------------------------

class NoInputBreaksIt(Case):
    """The promise in runs.py, checked exhaustively instead of case by case: for every
    meta.json key, node field and number in rank0.log, and every bad value, build()
    returns, and what it returns loads."""

    def test_no_meta_value_breaks_build_or_load(self):
        for source in (GOOD, PIPELINED):  # Halda's split, and a fixed split with stage timing
            keys = set(json.loads((source / "meta.json").read_text())) | {"chunk_size", "cold_cache", "layer_window"}
            for key in sorted(keys):
                for value in BAD_VALUES:
                    with self.subTest(run=source.name, key=key, value=repr(value)[:20]):
                        r = self.build(self.copy(source, meta={key: value}))
                        self.assertTrue(r.ok or r.reasons)
                        self.assertLoads(r)

    def test_no_node_value_breaks_build_or_load(self):
        """Node fields are descriptive, so a bad one never rejects the run; whatever is
        nulled is flagged."""
        columns = {"name": "node_name", "instance": "instance_type", "ram_limit": "ram_limit_gb",
                   "cpus": "cpu_limit", "disk_mbps": "disk_limit_mbps", "net_delay_ms": "net_delay_ms",
                   "net_mbit": "net_limit_mbit"}
        nodes = json.loads((GOOD / "meta.json").read_text())["cluster"]
        for field, column in columns.items():
            for value in BAD_VALUES:
                with self.subTest(field=field, value=repr(value)[:20]):
                    edited = [dict(n) for n in nodes]
                    edited[1][field] = value
                    r = self.accepted(self.copy(meta={"cluster": edited}))
                    if r.devices[1][column] is None and value not in (None, ""):
                        self.assertIn("bad_meta_value", r.run["flags"])

    def test_no_log_number_breaks_build_or_load(self):
        """The same for rank0.log: every number the parser reads, replaced by each of
        LOG_VALUES. Each pattern's group is the number as the fixture prints it."""
        fields = {GOOD: [
            r"load time =\s*([\d.]+)", r"prompt eval time =\s*([\d.]+)", r"ms /\s*(\d+) tokens",
            r":\s+eval time =\s*([\d.]+)", r"ms /\s*(\d+) runs", r"total time =\s*([\d.]+)",
            r"temp = ([\d.]+)", r"sampler seed: (\d+)", r"n_ctx = (\d+)", r"n_batch = (\d+)",
            r"n_predict = (-?\d+)", r"rank=0/(\d+)", r"n_layer\s+= (\d+)", r"n_embd\s+= (\d+)",
            r"model params\s+= ([\d.]+)", r"model size\s+= ([\d.]+)", r"- k = (\d+)",
            r"Device Index\s+: (\d+)", r"N Layer Window : (\d+)", r"N GPU Layers\s+: (\d+)",
            r"\| Rank (\d+)", r"Number of CPU cores\s+\| (\S+)", r"GFLOPS\)\s*\| (\S+)",
        ], PIPELINED: [r"compute_us=(\d+)", r"n_tokens=(\d+)", r"chunk=(\d+)", r"rank=(\d+) sub"]}
        for source, patterns in fields.items():
            for pattern in patterns:
                for value in LOG_VALUES:
                    with self.subTest(field=pattern, value=value[:12]):
                        r = self.build(self.copy(source, log=sub(pattern, value)))
                        self.assertTrue(r.ok or r.reasons)
                        self.assertLoads(r)


# --- one bad run among many ----------------------------------------------------------

class IngestIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raw = Path(self.tmp.name) / "raw"
        shutil.copytree(RAW / "prompts", self.raw / "prompts")
        shutil.copytree(GOOD, self.raw / "runs" / GOOD.name)

    def add(self, name, meta, n):
        """A copy of SEQUENTIAL with `meta` changed, and a log made unique so it isn't a duplicate."""
        folder = self.raw / "runs" / name
        shutil.copytree(SEQUENTIAL, folder)
        (folder / "meta.json").write_text(json.dumps(json.loads((folder / "meta.json").read_text()) | meta))
        with (folder / "rank0.log").open("a") as f:
            f.write(f"\n# copy {n}\n")

    def test_one_broken_run_does_not_stop_ingest(self):
        """Any of these used to raise out of ingest(), so the nightly run on prod wrote
        no CSVs and loaded nothing at all, good runs included."""
        self.add("20261123T000001Z", {"layer_window": "8 8 8"}, 1)
        self.add("20261123T000002Z", {"cluster": "hetero-4"}, 2)
        self.add("20261123T000003Z", {"prompt_id": ["docs-v1-926"]}, 3)
        summary = ingest.ingest(self.raw, Path(self.tmp.name) / "out", ENV)
        self.assertEqual((summary["runs_seen"], summary["runs_loaded"], summary["runs_rejected"]), (4, 1, 3))
        self.assertEqual(sorted(summary["rejected"]), ["20261123T000001Z", "20261123T000002Z", "20261123T000003Z"])
        with open(Path(self.tmp.name) / "out" / "runs.csv", newline="", encoding="utf-8") as f:
            self.assertEqual([row["run_id"] for row in csv.DictReader(f)], [GOOD.name])

    def test_ingest_survives_an_exception_in_build(self):
        """If a future bug makes build() raise, ingest loses that run, with the error as
        its reason, not every run. The message holds a lone surrogate, which a CSV can't."""
        self.add("20261123T000001Z", {}, 1)
        real_build = runs.build

        def build(folder, env, prompts):
            if folder.name == "20261123T000001Z":
                raise RuntimeError("boom \ud800")
            return real_build(folder, env, prompts)

        with mock.patch.object(runs, "build", side_effect=build):
            summary = ingest.ingest(self.raw, Path(self.tmp.name) / "out", ENV)
        self.assertEqual(summary["runs_loaded"], 1)
        self.assertEqual(summary["rejected"], {"20261123T000001Z": ["pipeline error: RuntimeError('boom \\ud800')"]})


if __name__ == "__main__":
    unittest.main()
