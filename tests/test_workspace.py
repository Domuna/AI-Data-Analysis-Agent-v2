from contextlib import closing
from datetime import date
from fractions import Fraction
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tests.reference_weekly import reference_totals
from workspace import session
from workspace.csv_data import (
    MAX_BYTES, MAX_COLUMNS, MAX_FIELD_CHARS, MAX_PHYSICAL_LINE_CHARS, MAX_ROWS,
    CsvError, ParseConfig, identify, parse_csv,
)
from workspace.storage import StorageError, WorkspaceStore
from workspace.weekly_contract import FIELD_LABELS, validate_weekly_csv

FIXTURES = Path(__file__).parent / "fixtures"
W1 = FIXTURES / "w1_orders.csv"
W2 = FIXTURES / "w2_orders.csv"
WINDOW_1 = (date(2026, 6, 1), date(2026, 6, 8))
WINDOW_2 = (date(2026, 6, 8), date(2026, 6, 15))
MAPPING = {name: name for name in FIELD_LABELS}
CONFIG = ParseConfig()


class CsvTests(unittest.TestCase):
    def test_full_description_and_duplicate_rows(self):
        data = parse_csv(b"group,amount\nA,0\nB,20\nB,20\nA,\nC,40\n", CONFIG)
        self.assertEqual(data.frame.shape, (5, 2))
        self.assertEqual(data.duplicate_rows, 1)
        self.assertEqual(data.fields[1].missing, 1)
        stats, = data.numeric
        self.assertEqual((stats.count, stats.mean, stats.min, stats.median, stats.max), (4, 20, 0, 20, 40))
        self.assertEqual(data.frame["amount"].tolist(), ["0", "20", "20", None, "40"])

    def test_id_types_and_invalid_dates(self):
        data = parse_csv(b"order_id,reference,day,order_date,description\n"
                         b"0001,07,2026-06-02,2026-02-30,NULL\n"
                         b"0002,12,2026-06-03,2026-06-03,  \n", CONFIG)
        self.assertEqual(data.frame.iloc[0].tolist(), ["0001", "07", "2026-06-02", "2026-02-30", "NULL"])
        self.assertEqual([p.logical_type for p in data.fields], ["string_id", "string_id", "date", "text", "text"])
        self.assertEqual(data.fields[3].invalid, 1)
        self.assertEqual(data.fields[-1].missing, 0)

    def test_invalid_numbers_are_reported_without_coercing(self):
        data = parse_csv(b"amount\n12\n1e9999\nn/a\n", CONFIG)
        self.assertEqual(data.fields[0].invalid, 2)
        self.assertEqual(data.numeric, ())

    def test_quoted_csv_bom_and_alternate_separator(self):
        data = parse_csv('\ufeffgroup;note\r\nA;"x; y\r\nz"\r\n'.encode(), ParseConfig(delimiter=";"))
        self.assertEqual(data.frame.iloc[0].tolist(), ["A", "x; y\r\nz"])

    def test_identity_depends_on_bytes_and_config(self):
        payload = b"a,b\n1,2\n"
        a = identify(payload, CONFIG)
        b = identify(payload, ParseConfig(delimiter=";"))
        self.assertEqual(a.content_sha256, b.content_sha256)
        self.assertNotEqual(a.dataset_id, b.dataset_id)
        self.assertNotEqual(a, identify(payload.replace(b"\n", b"\r\n"), CONFIG))
        self.assertEqual(parse_csv(payload, CONFIG).identity, a)

    def test_malformed_csv_and_header_errors(self):
        cases = {
            b"": "empty_file", b"h1,h2\n": "no_data_rows", b"\n": "empty_header",
            b"a,a\n1,2\n": "duplicate_header", b"a, a\n1,2\n": "duplicate_header",
            b"a, \n1,2\n": "empty_column", b"a,b\n\xff,2\n": "encoding",
            b'a,b\n"1,2\n': "malformed_csv", b"a,b\n1,2,3\n": "inconsistent_columns",
            b"a,b\n1\n": "inconsistent_columns", b"a\n\x00\n": "nul_character",
        }
        for payload, expected in cases.items():
            with self.subTest(code=expected), self.assertRaises(CsvError) as error:
                parse_csv(payload, CONFIG)
            self.assertEqual(error.exception.code, expected)

    def test_budget_rejects_over_limit(self):
        headers = ",".join(f"c{i}" for i in range(MAX_COLUMNS + 1)).encode()
        for payload, expected in (
            (b"x" * (MAX_BYTES + 1), "file_too_large"),
            (b"a\n" + b"x\n" * (MAX_ROWS + 1), "too_many_rows"),
            (headers + b"\n1\n", "too_many_columns"),
            (b"a\n" + b"x" * (MAX_FIELD_CHARS + 1) + b"\n", "field_too_long"),
            (b"a\n" + b"," * (MAX_PHYSICAL_LINE_CHARS + 1), "line_too_long"),
        ):
            with self.subTest(code=expected), self.assertRaises(CsvError) as error:
                parse_csv(payload, CONFIG)
            self.assertEqual(error.exception.code, expected)

    def test_field_boundary_and_unsupported_config(self):
        self.assertEqual(len(parse_csv(b"a\n" + b"x" * MAX_FIELD_CHARS, CONFIG).frame.iloc[0, 0]), MAX_FIELD_CHARS)
        with self.assertRaises(CsvError):
            ParseConfig(encoding="latin-1")
        with self.assertRaises(CsvError):
            ParseConfig(delimiter="|")
        with self.assertRaises(CsvError):
            ParseConfig(version=1.0)


class WeeklyContractTests(unittest.TestCase):
    def check(self, payload, window=WINDOW_1, mapping=MAPPING, confirmed=True):
        return validate_weekly_csv(parse_csv(payload, CONFIG), mapping, *window, confirmed)

    def test_synthetic_goldens_against_independent_oracle(self):
        checks = (
            (W1, WINDOW_1, (8, 6, 5, 1, 26000), {"web": 20_000, "store": 6_000}),
            (W2, WINDOW_2, (6, 4, 3, 1, 24000), {"web": 17_000, "store": 7_000}),
        )
        for path, window, expected, channels in checks:
            with self.subTest(fixture=path.name):
                report = self.check(path.read_bytes(), window)
                ref = reference_totals(path, *window)
                self.assertEqual(report.issues, ())
                self.assertEqual((report.period_rows, report.paid_rows, report.paid_missing_amount),
                                 (expected[0], expected[1], expected[3]))
                self.assertEqual(tuple(ref[key] for key in (
                    "period_rows", "paid_rows", "valid_amounts", "missing_amounts", "total_cents"
                )), expected)
                self.assertEqual(ref["by_channel"], channels)
        a = reference_totals(W1, *WINDOW_1)["total_cents"]
        b = reference_totals(W2, *WINDOW_2)["total_cents"]
        self.assertEqual((b - a, Fraction(b - a, a)), (-2000, Fraction(-1, 13)))

    def test_zero_and_missing_amount(self):
        head = b"order_id,order_date,status,amount,channel,region\n"
        for raw, missing in ((b"0", 0), (b"", 1), (b"-25", 0)):
            with self.subTest(value=raw):
                report = self.check(head + b"0001,2026-06-01,paid," + raw + b",web,North\n")
                self.assertEqual(report.issues, ())
                self.assertEqual((report.paid_rows, report.paid_missing_amount), (1, missing))

    def test_fraction_overflow_date_and_unknown_status(self):
        body = W1.read_bytes().replace(b",10000,", b",100.01,").replace(b",6000,", b",9223372036854775808,")
        body = body.replace(b"2026-06-02", b"2026-06-99").replace(b",cancelled,", b",mystery,")
        report = self.check(body)
        self.assertEqual({(x.code, x.count, x.examples) for x in report.issues}, {
            ("invalid_amount", 2, (1, 2)), ("invalid_date", 1, (3,)), ("unknown_status", 1, (6,)),
        })
        self.assertIsNone(report.paid_rows)

    def test_duplicate_ids_checked_even_outside_window(self):
        payload = W1.read_bytes().replace(b"o9,", b"o1,")
        report = self.check(payload)
        issue, = report.issues
        self.assertEqual((issue.code, issue.examples), ("duplicate_order_id", (9,)))

    def test_alias_nullable_mapping_and_missing_columns(self):
        payload = W2.read_bytes().replace(b",amount,", b",paid_cents,")
        self.assertEqual(self.check(payload).issues[0].code, "missing_column")
        accepted = self.check(payload, WINDOW_2, MAPPING | {"amount": "paid_cents"})
        self.assertEqual(accepted.issues, ())
        self.assertEqual(accepted.fields.amount, "paid_cents")
        self.assertEqual(self.check(payload, WINDOW_2, MAPPING | {"amount": None}).issues[0].code, "missing_mapping")

    def test_confirmation_and_window_are_explicit(self):
        data = W1.read_bytes()
        bad = self.check(data, (WINDOW_1[1], WINDOW_1[0]), confirmed=False)
        self.assertEqual({x.code for x in bad.issues}, {"invalid_window", "source_unconfirmed"})
        outside = self.check(data, (date(2026, 7, 1), date(2026, 7, 8)))
        self.assertEqual((outside.period_rows, outside.paid_rows, outside.paid_missing_amount), (0, 0, 0))


class SessionTests(unittest.TestCase):
    def test_reruns_reuse_success_and_last_failure_then_switch_atomically(self):
        workspace = session.WorkspaceSession()
        payload = W1.read_bytes()
        bad = b"a,a\n1,2\n"
        with patch.object(session, "parse_csv", wraps=parse_csv) as parse:
            workspace.import_csv("report.csv", payload, CONFIG)
            a = workspace.active
            workspace.import_csv("renamed.csv", payload, CONFIG)
            self.assertIs(workspace.active, a)
            self.assertIsNotNone(workspace.import_csv("report.csv", bad, CONFIG).error)
            workspace.import_csv("report.csv", bad, CONFIG)
            self.assertIs(workspace.active, a)
            self.assertEqual(parse.call_count, 2)
            workspace.import_csv("report.csv", W2.read_bytes(), CONFIG)
            self.assertNotEqual(workspace.active.data.identity, a.data.identity)
            self.assertNotEqual(workspace.active.context_id, a.context_id)
            self.assertEqual(parse.call_count, 3)

    def test_context_clear_and_remove_do_not_rebind_reports(self):
        workspace = session.WorkspaceSession()
        workspace.import_csv("report.csv", W1.read_bytes(), CONFIG)
        ctx = workspace.active
        report = validate_weekly_csv(ctx.data, MAPPING, *WINDOW_1, True)
        self.assertTrue(workspace.set_contract_report(ctx.context_id, report))
        workspace.clear_context()
        self.assertIs(workspace.active.data, ctx.data)
        self.assertIsNone(workspace.active.contract_report)
        self.assertFalse(workspace.set_contract_report(ctx.context_id, report))
        workspace.import_csv("report.csv", W2.read_bytes(), CONFIG)
        self.assertFalse(workspace.set_contract_report(workspace.active.context_id, report))
        workspace.remove_dataset()
        self.assertIsNone(workspace.active)
        self.assertIsNone(workspace.last_attempt)
        self.assertEqual(workspace.uploader_generation, 1)

    def test_no_shared_parse_results_or_state(self):
        first = session.WorkspaceSession()
        second = session.WorkspaceSession()
        for workspace in (first, second):
            workspace.import_csv("report.csv", W1.read_bytes(), CONFIG)
        self.assertEqual(first.active.data.identity, second.active.data.identity)
        self.assertIsNot(first.active.data, second.active.data)
        self.assertNotEqual(first.active.context_id, second.active.context_id)


class RetentionTests(unittest.TestCase):
    def test_explicit_local_retention_version_restore_and_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "workspace.sqlite3"
            store = WorkspaceStore(path)
            payload = W1.read_bytes()
            dataset = parse_csv(payload, CONFIG)
            key = dataset.identity.dataset_id
            self.assertEqual(store.list_retained(), [])
            self.assertFalse(path.exists())
            with self.assertRaises(StorageError):
                store.retain(dataset, "report.csv", W2.read_bytes())
            self.assertFalse(path.exists())
            store.retain(dataset, "report.csv", payload)
            store.retain(dataset, "report.csv", payload)
            self.assertEqual(len(store.list_retained()), 1)
            with closing(sqlite3.connect(path)) as conn:
                from workspace.storage import SCHEMA_VERSION
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            record = store.load(key)
            self.assertEqual((record.filename, record.payload, record.config), ("report.csv", payload, CONFIG))
            store.delete(key)
            self.assertEqual(store.list_retained(), [])
            with self.assertRaises(StorageError):
                store.load(key)

    def test_retained_fingerprint_checked_before_use(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "workspace.sqlite3"
            store = WorkspaceStore(path)
            dataset = parse_csv(b"a\n1\n", CONFIG)
            store.retain(dataset, "report.csv", b"a\n1\n")
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("UPDATE retained_datasets SET payload=?", (b"a\n2\n",))
            with self.assertRaises(StorageError):
                store.load(dataset.identity.dataset_id)
