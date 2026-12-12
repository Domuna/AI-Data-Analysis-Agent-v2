"""Phase 00 T01–T16 against the local tool interface, plus boundary regressions."""

import csv
from collections import Counter, defaultdict
from datetime import date
from fractions import Fraction
from io import StringIO
import json
import unittest

from jsonschema import Draft202012Validator

from tests.reference_weekly import reference_totals
from tests.test_workspace import CONFIG, MAPPING, W1, W2, WINDOW_1, WINDOW_2
from workspace.csv_data import parse_csv
from workspace.tools.charts import build_figure
from workspace.tools.contracts import ExplicitRatio, ToolRequest
from workspace.tools.engine import MAX_EVIDENCE, ToolSession, native_tool_definitions
from workspace.weekly_contract import validate_weekly_csv


def read_reference(payload: bytes) -> list[dict]:
    return list(csv.DictReader(StringIO(payload.decode("utf-8"))))


def independent_paid(payload: bytes, window=WINDOW_1) -> list[dict]:
    start, end = window
    return [r for r in read_reference(payload) if r["status"] == "paid" and start <= date.fromisoformat(r["order_date"]) < end]


class Harness:
    def __init__(self, payload=None, window=WINDOW_1, mapping=MAPPING, confirmed=True, scope="test-a", allowed=None):
        self.payload = W1.read_bytes() if payload is None else payload
        self.data = parse_csv(self.payload, CONFIG)
        self.dataset_id = self.data.identity.dataset_id
        self.context_id = scope
        self.contract = validate_weekly_csv(self.data, mapping, *window, confirmed)
        self.engine = ToolSession(self.data, scope, allowed)

    def run(self, name, **params):
        return self.engine.execute(ToolRequest(self.dataset_id, self.context_id, name, 1, params), self.contract)

    def weekly(self, metric="paid_amount_sum", **params):
        return self.run("weekly_metric", metric=metric, **params)


class DeterministicPlanTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def test_t01_schema_and_preview(self):
        source = read_reference(self.h.payload)
        result = self.h.run("inspect_schema", preview_rows=5)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.output.counts.input_rows, len(source))
        self.assertEqual(len(result.output.table.rows), len(source[0]))
        self.assertEqual([r[0] for r in result.output.preview.rows], [r["order_id"] for r in source[:5]])
        self.assertEqual({r[0]: r[1] for r in result.output.table.rows}["order_date"], "date")
        self.assertFalse(self.h.contract.issues)

    def test_t02_window_filters_left_closed_right_open(self):
        r = self.h.run("filter_rows", date_window={"field": "order_date", "start": "2026-06-01", "end": "2026-06-08"},
                       preview_fields=["order_id"], preview_rows=10)
        expected = [r["order_id"] for r in read_reference(self.h.payload)
                    if WINDOW_1[0] <= date.fromisoformat(r["order_date"]) < WINDOW_1[1]]
        self.assertEqual((r.output.counts.selected_rows, r.output.counts.excluded_rows), (8, 1))
        self.assertEqual([row[0] for row in r.output.preview.rows], expected)

    def test_t03_paid_count_includes_missing_amount(self):
        r = self.h.weekly("paid_order_count")
        oracle = reference_totals(W1, *WINDOW_1)
        self.assertEqual(r.output.value, oracle["paid_rows"])
        self.assertEqual(r.output.counts.valid_rows, 6)
        self.assertEqual(r.output.scope.period_rows, 8)

    def test_t04_paid_sum_counts(self):
        r = self.h.weekly()
        oracle = reference_totals(W1, *WINDOW_1)
        self.assertEqual(r.output.value, oracle["total_cents"])
        self.assertEqual((r.output.counts.selected_rows, r.output.counts.valid_rows, r.output.counts.missing_rows), (6, 5, 1))
        self.assertEqual((r.output.metric.unit, r.output.metric.contract_version), ("CNY 分", 1))

    def test_t05_paid_mean_has_exact_denominator(self):
        value = self.h.weekly("paid_amount_mean").output.value
        self.assertEqual((value.numerator, value.denominator, value.decimal), (26000, 5, "5200.000000"))
        self.assertEqual(Fraction(value.numerator, value.denominator), reference_totals(W1, *WINDOW_1)["mean_cents"])

    def test_t06_grouped_paid_amount(self):
        r = self.h.weekly(group_by=["channel"])
        independent = reference_totals(W1, *WINDOW_1)
        self.assertEqual({row[0]: row[1] for row in r.output.table.rows}, independent["by_channel"])
        self.assertEqual(r.output.value, 26000)

    def test_t07_top_one_and_tie(self):
        r = self.h.weekly("paid_order_count", group_by=["region"], sort="value_desc", top_k=1)
        oracle = Counter(row["region"] for row in independent_paid(self.h.payload))
        self.assertEqual(oracle, {"North": 3, "South": 3})
        self.assertEqual(r.output.table.rows, (("North", 3, 3, 3, 0),))
        self.assertEqual((r.output.all_groups, r.output.value), (2, 6))

    def test_t08_daily_zero_and_null(self):
        observed = defaultdict(list)
        for row in independent_paid(self.h.payload):
            amounts = observed[row["order_date"]]
            if row["amount"]:
                amounts.append(int(row["amount"]))
        oracle = [(d, sum(v) if v else None) for d, v in sorted(observed.items())]
        self.assertEqual(oracle, [("2026-06-01", 16000), ("2026-06-03", 8000), ("2026-06-04", 0),
                                  ("2026-06-06", None), ("2026-06-07", 2000)])
        r = self.h.weekly(by_day=True)
        self.assertEqual([row[:2] for row in r.output.table.rows], oracle)
        plot = self.h.run("plot_result", source_ref=r.evidence_id, kind="line")
        trace = build_figure(plot.output.chart).data[0]
        self.assertFalse(trace.connectgaps)
        self.assertEqual(tuple(trace.y), (16000, 8000, 0, None, 2000))

    def test_t09_empty_period(self):
        r = Harness(window=(date(2026, 6, 15), date(2026, 6, 22))).weekly()
        self.assertEqual((r.status, r.output.counts.selected_rows, r.output.value), ("empty", 0, None))

    def test_t10_zero_vs_all_null(self):
        header, *rows = self.h.payload.splitlines()
        pending = {row.split(b",")[0]: row for row in rows}
        for identifier, expected, valid, missing in [(b"o5", 0, 1, 0), (b"o7", None, 0, 1)]:
            with self.subTest(identifier=identifier):
                r = Harness(b"\n".join([header, pending[identifier]]) + b"\n").weekly()
                counts = r.output.counts
                self.assertEqual((r.status, r.output.value, counts.valid_rows, counts.missing_rows),
                                 ("ok", expected, valid, missing))

    def test_t11_duplicate_order_quality_and_contract(self):
        source = self.h.payload.rstrip() + b"\n" + self.h.payload.splitlines()[1] + b"\n"
        h = Harness(source)
        expected = Counter(row["order_id"] for row in read_reference(source))
        detail = {row[1]: row[2] for row in h.run("data_quality", unique_field="order_id").output.table.rows}
        self.assertEqual((detail["duplicate_values"], detail["extra_duplicate_rows"], detail["records_with_duplicate_value"]),
                         (1, expected["o1"] - 1, expected["o1"]))
        self.assertEqual(h.weekly().error.code, "contract_unconfirmed")

    def test_t12_missing_required_field_stops_weekly(self):
        source = b"\n".join(b",".join(row.split(b",")[:5] + row.split(b",")[6:]) for row in W2.read_bytes().splitlines())
        h = Harness(source, WINDOW_2)
        self.assertEqual([(x.code, x.field) for x in h.contract.issues], [("missing_column", "amount")])
        self.assertIsNone(h.weekly().output)

    def test_t13_invalid_cents_rejected_without_truncation(self):
        h = Harness(W2.read_bytes().replace(b",13000,", b",130.01,"), WINDOW_2)
        self.assertEqual([(x.code, x.field, x.examples) for x in h.contract.issues], [("invalid_amount", "amount", (1,))])
        self.assertEqual(h.weekly().error.code, "contract_unconfirmed")
        r = h.run("aggregate", operation="sum", field="amount", numeric_type="integer")
        self.assertEqual((r.error.code, r.error.record_positions, r.failure_counts.invalid_rows), ("invalid_numeric_value", (1,), 1))

    def test_t14_confirmed_alias_and_extra_column(self):
        header, *rows = W2.read_bytes().splitlines()
        order = (5, 2, 6, 0, 1, 3, 4)
        def shuffle(line):
            return b",".join(line.split(b",")[i] for i in order)
        source = b"\n".join([shuffle(header).replace(b"amount", b"paid_cents") + b",batch",
                             *(shuffle(line) + b",demo" for line in rows)])
        h = Harness(source, WINDOW_2, MAPPING | {"amount": "paid_cents"})
        self.assertEqual(h.contract.issues, ())
        r = h.weekly()
        self.assertEqual((r.output.value, r.output.counts.valid_rows, r.output.counts.missing_rows), (24000, 3, 1))
        self.assertEqual(r.output.metric.field, "paid_cents")

    def test_t15_period_comparison(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tests.test_workflows import approved, prepare
        from workspace.storage import WorkspaceStore
        from workspace.workflow_report import compare
        from workspace.workflow_runtime import replay
        from workspace.workflow_storage import WorkflowStore

        with TemporaryDirectory() as directory:
            store = WorkflowStore(WorkspaceStore(Path(directory) / "t15.sqlite"))
            version, baseline, _, _ = prepare(store, "region")
            new = replay(store, version, parse_csv(W2.read_bytes(), CONFIG), approved(WINDOW_2), "w2")
            result = compare(baseline, new, "step_1")
            old_total = reference_totals(W1, *WINDOW_1)["total_cents"]
            new_total = reference_totals(W2, *WINDOW_2)["total_cents"]
            self.assertEqual((result.total.difference, result.total.relative),
                             (new_total - old_total, Fraction(new_total - old_total, old_total)))
            self.assertEqual(result.total.relative, Fraction(-1, 13))
            east = next(group for group in result.groups if group.group == ("East",))
            expected = sum(int(row["amount"]) for row in independent_paid(W2.read_bytes(), WINDOW_2)
                           if row["region"] == "East" and row["amount"])
            self.assertEqual((east.status, east.current.value, east.relative), ("新增", expected, None))
            zero = parse_csv(b"order_id,order_date,channel,region,status,amount\nz,2026-06-01,web,North,paid,0\n",
                             CONFIG)
            prior = replay(store, version, zero, approved(), "z")
            diff = compare(prior, new, "step_1").total
            self.assertEqual((diff.baseline.value, diff.difference, diff.relative), (0, new_total, None))

    def test_t16_chart_reuses_true_aggregate_evidence(self):
        group = self.h.weekly(group_by=["channel"], sort="value_desc")
        r = self.h.run("plot_result", source_ref=group.evidence_id, kind="bar")
        self.assertEqual(r.output.chart.points, ((('web',), 20000), (('store',), 6000)))
        self.assertEqual(r.parent_evidence, group.evidence_id)
        self.assertEqual(r.output.chart.source_evidence, group.evidence_id)
        self.assertEqual(tuple(build_figure(r.output.chart).data[0].y), (20000, 6000))


class ToolBoundaryTests(unittest.TestCase):
    def test_registry_exports_versions_without_mutating_internal_schema(self):
        definitions = native_tool_definitions()
        self.assertEqual(len(definitions), 7)
        for item in definitions:
            self.assertTrue(item["function"]["name"].endswith("_v1"))
            Draft202012Validator.check_schema(item["function"]["parameters"])
        definitions[0]["function"]["parameters"].clear()
        self.assertTrue(native_tool_definitions()[0]["function"]["parameters"])

    def test_unknown_invalid_fields_and_tool_permissions(self):
        h = Harness()
        self.assertEqual(h.run("unsupported_analysis").error.code, "unknown_tool")
        self.assertEqual(h.run("aggregate", operation="count", arbitrary="example").error.code, "invalid_parameters")
        self.assertEqual(h.run("aggregate", operation="count", field="unknown").error.code, "unknown_field")
        self.assertEqual(h.run("aggregate", operation="sum", field="amount").error.code, "numeric_contract_required")
        self.assertEqual(h.run("aggregate", operation="count", group_by=["region"], top_k=1.0).error.code,
                         "invalid_parameters")
        self.assertEqual(Harness(allowed=[]).weekly().error.code, "tool_denied")
        self.assertEqual(Harness(confirmed=False).weekly().error.code, "contract_unconfirmed")
        self.assertEqual(h.weekly("net_income").error.code, "invalid_parameters")

    def test_filter_chain_and_distinct_are_scope_bound(self):
        h = Harness()
        paid = h.run("filter_rows", conditions=[{"field": "status", "op": "eq", "value": "paid"}])
        subset = h.run("filter_rows", source_ref=paid.evidence_id,
                       conditions=[{"field": "amount", "op": "gte", "value": "6000", "numeric_type": "integer"}])
        distinct = h.run("aggregate", operation="count_distinct", field="channel", source_ref=subset.evidence_id)
        self.assertEqual((paid.output.counts.selected_rows, subset.output.counts.selected_rows, distinct.output.value), (7, 4, 2))
        self.assertEqual(distinct.parent_evidence, subset.evidence_id)
        self.assertEqual(distinct.output.scope.selection_digest, subset.output.scope.selection_digest)

    def test_exact_overflow_decimal_and_chart_precision(self):
        h = Harness(b"group,amount\nA,9223372036854775807\nA,9223372036854775807\n")
        result = h.run("aggregate", operation="sum", field="amount", numeric_type="integer", group_by=["group"])
        self.assertEqual(result.output.value, 2 * 9223372036854775807)
        self.assertEqual(h.run("plot_result", source_ref=result.evidence_id, kind="bar").error.code, "chart_precision")
        decimal = Harness(b"amount\n0.1\n0.2\n").run("aggregate", operation="sum", field="amount", numeric_type="decimal")
        self.assertEqual(decimal.output.value, ExplicitRatio(3, 10, "0.300000"))

    def test_min_max_and_field_count_use_explicit_value_contract(self):
        h = Harness(b"key,amount\n001,-3\n002,\n003,0\n004,12\n")
        for operation, value in (("min", -3), ("max", 12)):
            r = h.run("aggregate", operation=operation, field="amount", numeric_type="integer")
            self.assertEqual((r.output.value, r.output.counts.valid_rows, r.output.counts.missing_rows), (value, 3, 1))
        count = h.run("aggregate", operation="count", field="amount")
        self.assertEqual((count.output.value, count.output.counts.input_rows), (3, 4))

    def test_group_sort_caps_and_global_distinct(self):
        source = b"g1,g2,item\nB,Y,one\nA,Z,one\nA,Y,two\nA,Y,two\n"
        h = Harness(source)
        r = h.run("aggregate", operation="count_distinct", field="item", group_by=["g1", "g2"], sort="value_desc")
        self.assertEqual([row[:3] for row in r.output.table.rows], [("A", "Y", 1), ("A", "Z", 1), ("B", "Y", 1)])
        self.assertEqual(r.output.value, 2)
        bounded = Harness(b"group\n" + b"\n".join(f"g{i}".encode() for i in range(201)) + b"\n")
        denied = bounded.run("aggregate", operation="count", group_by=["group"], top_k=2)
        self.assertEqual((denied.error.code, denied.output), ("group_limit", None))

    def test_references_and_digests_across_contexts(self):
        a, b, c = Harness(), Harness(scope="another"), Harness(W2.read_bytes(), WINDOW_2, scope="other-data")
        result = a.weekly(group_by=["channel"])
        self.assertEqual(result.evidence_id, a.weekly(group_by=["channel"]).evidence_id)
        same = b.weekly(group_by=["channel"])
        self.assertEqual(result.result_digest, same.result_digest)
        self.assertNotEqual(result.evidence_id, same.evidence_id)
        for h in [b, c]:
            self.assertEqual(h.run("plot_result", kind="bar", source_ref=result.evidence_id).error.code, "unknown_reference")
        wrong = a.engine.execute(ToolRequest(c.dataset_id, a.context_id, "aggregate", 1, {"operation": "count"}))
        self.assertEqual(wrong.error.code, "scope_mismatch")
        shape = a.run("aggregate", operation="count", source_ref=result.evidence_id)
        self.assertEqual(shape.error.code, "wrong_reference_type")
        pa = a.run("plot_result", kind="bar", source_ref=result.evidence_id)
        pb = b.run("plot_result", kind="bar", source_ref=same.evidence_id)
        self.assertEqual(pa.result_digest, pb.result_digest)
        self.assertNotEqual(pa.evidence_id, pb.evidence_id)
        self.assertTrue(json.dumps(pa.evidence(), allow_nan=False))

    def test_chart_point_limit_does_not_recalculate_total(self):
        h = Harness()
        group = h.weekly(group_by=["channel"], sort="value_desc")
        chart = h.run("plot_result", source_ref=group.evidence_id, kind="bar", point_limit=1)
        self.assertEqual(chart.output.chart.points, ((('web',), 20000),))
        self.assertEqual((chart.output.chart.total, chart.output.chart.all_groups), (26000, 2))
        self.assertIn("1 / 2", chart.output.notes[-1])

    def test_error_records_and_ledger_limit(self):
        h = Harness()
        failed = h.run("not_registered")
        self.assertEqual((failed.status, failed.parameters_json, failed.output), ("error", None, None))
        self.assertTrue(failed.evidence_id.startswith("ev_"))
        self.assertEqual(h.run("filter_rows", conditions=[{"field": "status", "op": "eq", "value": "x" * 8193}]).error.code,
                         "parameter_limit")
        first = h.run("filter_rows", conditions=[{"field": "status", "op": "eq", "value": "first"}])
        for n in range(MAX_EVIDENCE):
            h.run("filter_rows", conditions=[{"field": "status", "op": "eq", "value": str(n)}])
        self.assertEqual(len(h.engine.records()), MAX_EVIDENCE)
        self.assertIsNone(h.engine.get(first.evidence_id))
