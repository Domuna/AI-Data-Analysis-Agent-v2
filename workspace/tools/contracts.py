"""Data-only contracts shared by the dispatcher, local tools, and UI."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from typing import Literal


@dataclass(frozen=True)
class ExplicitRatio:
    numerator: int
    denominator: int
    decimal: str

    @classmethod
    def make(cls, numerator: int, denominator: int) -> ExplicitRatio:
        with localcontext() as context:
            context.prec = 80
            value = (Decimal(numerator) / denominator).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
        return cls(numerator, denominator, format(abs(value) if not value else value, "f"))


type Number = int | ExplicitRatio | None
type Cell = str | Number


def as_fraction(value: int | ExplicitRatio) -> Fraction:
    if isinstance(value, ExplicitRatio):
        return Fraction(value.numerator, value.denominator)
    return Fraction(value)


@dataclass(frozen=True)
class Counts:
    input_rows: int
    selected_rows: int
    valid_rows: int | None = None
    missing_rows: int | None = None
    missing_date_rows: int = 0
    invalid_rows: int = 0

    @property
    def excluded_rows(self) -> int:
        return self.input_rows - self.selected_rows


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: tuple[tuple[Cell, ...], ...]


@dataclass(frozen=True)
class DateWindow:
    field: str
    start: str
    end: str
    boundary: str = "[start,end)"
    timezone: str = "Asia/Shanghai"


@dataclass(frozen=True)
class Scope:
    selection_digest: str
    date_windows: tuple[DateWindow, ...] = ()
    period_rows: int | None = None


@dataclass(frozen=True)
class Metric:
    id: str
    version: int
    operation: str
    field: str | None = None
    numeric_type: str | None = None
    contract: str | None = None
    contract_version: int | None = None
    unit: str | None = None
    field_bindings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ChartSpec:
    kind: str
    x_kind: str
    unit: str | None
    points: tuple[tuple[tuple[str | None, ...], Number], ...]
    all_groups: int
    source_rows: int
    total: Number
    source_evidence: str = ""


@dataclass(frozen=True)
class ToolError:
    code: str
    message: str
    field: str | None = None
    record_positions: tuple[int, ...] = ()


class ToolRejected(ValueError):
    def __init__(self, code: str, message: str, *, field: str | None = None,
                 positions: tuple[int, ...] = (), counts: Counts | None = None,
                 scope: Scope | None = None, metric: Metric | None = None) -> None:
        super().__init__(message)
        self.error = ToolError(code, message, field, positions)
        self.counts = counts
        self.scope = scope
        self.metric = metric


@dataclass(frozen=True)
class Output:
    scope: Scope
    counts: Counts
    table: Table | None = None
    preview: Table | None = None
    metric: Metric | None = None
    value: Number = None
    shape: Literal["metadata", "selection", "scalar", "groups", "daily", "chart"] = "metadata"
    group_fields: tuple[str, ...] = ()
    all_groups: int | None = None
    chart: ChartSpec | None = None
    selection: bytes | None = field(default=None, repr=False)
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolRequest:
    dataset_id: str
    context_id: str
    name: str
    version: int
    parameters: dict


@dataclass(frozen=True)
class ToolResult:
    evidence_id: str
    result_digest: str
    dataset_id: str
    context_id: str
    name: str
    version: int | None
    status: Literal["ok", "empty", "error"]
    parameters_json: str | None
    parent_evidence: str | None
    output: Output | None
    error: ToolError | None
    failure_counts: Counts | None = None
    failure_scope: Scope | None = None
    failure_metric: Metric | None = None

    def evidence(self) -> dict:
        body = asdict(self)
        body["schema_version"] = 1
        body["parameters"] = json.loads(body.pop("parameters_json")) if self.parameters_json is not None else None
        if self.output is not None:
            body["output"].pop("selection")
            body["output"]["counts"]["excluded_rows"] = self.output.counts.excluded_rows
        if self.failure_counts is not None:
            body["failure_counts"]["excluded_rows"] = self.failure_counts.excluded_rows
        return body


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()
