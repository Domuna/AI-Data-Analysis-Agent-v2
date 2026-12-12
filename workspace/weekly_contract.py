"""Validate one-order-per-row CSVs for the demonstration weekly use case."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from jsonschema import Draft202012Validator

from workspace.csv_data import Dataset, parse_integer, parse_iso_date

CONTRACT_VERSION = 1
BUSINESS_TIMEZONE = "Asia/Shanghai"
ORDER_STATUSES = frozenset(("paid", "refunded", "cancelled"))
FIELD_LABELS = {
    "order_id": "订单 ID",
    "order_date": "订单日期",
    "status": "订单状态",
    "amount": "订单金额（CNY 分）",
    "channel": "渠道",
    "region": "地区",
}
_MAPPING_SCHEMA = Draft202012Validator({
    "type": "object",
    "properties": {field: {"type": "string", "minLength": 1} for field in FIELD_LABELS},
    "required": list(FIELD_LABELS),
    "additionalProperties": False,
})


@dataclass(frozen=True)
class OrderFields:
    order_id: str
    order_date: str
    status: str
    amount: str
    channel: str
    region: str


@dataclass(frozen=True)
class ContractIssue:
    code: str
    field: str | None = None
    count: int = 1
    examples: tuple[int, ...] = ()


@dataclass(frozen=True)
class ContractReport:
    dataset_id: str
    start: date | None
    end: date | None
    issues: tuple[ContractIssue, ...] = ()
    fields: OrderFields | None = None
    period_rows: int | None = None
    paid_rows: int | None = None
    paid_missing_amount: int | None = None
    version: int = CONTRACT_VERSION


def validate_weekly_csv(
    dataset: Dataset,
    mapping: Mapping[str, str | None],
    start: date | None,
    end: date | None,
    source_confirmed: bool,
) -> ContractReport:
    dataset_id = dataset.identity.dataset_id
    setup_issues = []
    if not _MAPPING_SCHEMA.is_valid(dict(mapping)):
        setup_issues.extend(ContractIssue("missing_mapping", key) for key in FIELD_LABELS if not mapping.get(key))
        if not setup_issues:
            setup_issues.append(ContractIssue("invalid_mapping"))
    else:
        setup_issues.extend(
            ContractIssue("missing_column", key) for key in FIELD_LABELS if mapping[key] not in dataset.frame.columns
        )
        if len(set(mapping.values())) != len(FIELD_LABELS):
            setup_issues.append(ContractIssue("duplicate_mapping"))
    if type(start) is not date or type(end) is not date or end <= start:
        setup_issues.append(ContractIssue("invalid_window"))
    if not source_confirmed:
        setup_issues.append(ContractIssue("source_unconfirmed"))
    if setup_issues:
        return ContractReport(dataset_id, start, end, tuple(setup_issues))

    fields = OrderFields(**mapping)
    names = [getattr(fields, key) for key in FIELD_LABELS]
    rows = zip(*(dataset.frame[name] for name in names), strict=True)
    seen_ids: set[str] = set()
    issues: dict[tuple[str, str], list[int]] = {}
    counts: dict[tuple[str, str], int] = {}
    period_rows = paid_rows = missing_amount = 0

    def record_issue(code: str, field: str, position: int) -> None:
        key = (code, field)
        counts[key] = counts.get(key, 0) + 1
        examples = issues.setdefault(key, [])
        if len(examples) < 5:
            examples.append(position)

    for position, (order_id, day, status, amount, channel, region) in enumerate(rows, start=1):
        if order_id is None or not order_id or order_id.strip() != order_id:
            record_issue("invalid_id", "order_id", position)
        elif order_id in seen_ids:
            record_issue("duplicate_order_id", "order_id", position)
        else:
            seen_ids.add(order_id)

        if status not in ORDER_STATUSES:
            record_issue("unknown_status", "status", position)
        if amount is not None:
            try:
                parse_integer(amount)
            except ValueError:
                record_issue("invalid_amount", "amount", position)
        for name, value in (("channel", channel), ("region", region)):
            if value is None or not value or value.strip() != value:
                record_issue("invalid_dimension", name, position)

        try:
            if day is None:
                raise ValueError("missing date")
            order_date = parse_iso_date(day)
        except ValueError:
            record_issue("invalid_date", "order_date", position)
            continue
        if start <= order_date < end:
            period_rows += 1
            if status == "paid":
                paid_rows += 1
                missing_amount += amount is None

    findings = tuple(
        ContractIssue(code, field, counts[(code, field)], tuple(examples))
        for (code, field), examples in issues.items()
    )
    if findings:
        return ContractReport(dataset_id, start, end, findings, fields)
    return ContractReport(dataset_id, start, end, (), fields, period_rows, paid_rows, missing_amount)
