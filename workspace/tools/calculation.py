"""Bounded selections and exact aggregations on a Phase 01 data frame."""

from __future__ import annotations

import hashlib
import operator
import re
from dataclasses import dataclass, field
from fractions import Fraction

import pandas as pd

from workspace.csv_data import Dataset, parse_integer, parse_iso_date
from workspace.tools.contracts import (
    Counts, DateWindow, ExplicitRatio, Metric, Number, Output, Scope, Table, ToolRejected, as_fraction,
)

MAX_GROUPS = 200
MAX_DAYS = 366
MAX_GROUP_VALUE = 256
_DECIMAL = re.compile(r"([+-]?)([0-9]{1,30})(?:\.([0-9]{1,12}))?")
_SCALE = 10**12
_COMPARE = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}


def numeric_value(value: str, kind: str) -> int:
    if kind == "integer":
        return parse_integer(value)
    match = _DECIMAL.fullmatch(value)
    if match is None:
        raise ValueError("invalid decimal")
    sign, whole, fractional = match.groups()
    scaled = int(whole) * _SCALE + int((fractional or "").ljust(12, "0"))
    return -scaled if sign == "-" else scaled


def full_selection(dataset: Dataset) -> bytes:
    return b"\x01" * len(dataset.frame)


def selection_scope(selection: bytes, windows: tuple[DateWindow, ...] = (), period_rows: int | None = None) -> Scope:
    return Scope(hashlib.sha256(selection).hexdigest(), windows, period_rows)


def _validate_window(window: DateWindow):
    try:
        start, end = parse_iso_date(window.start), parse_iso_date(window.end)
    except ValueError:
        raise ToolRejected("invalid_window", "日期范围必须使用有效的 YYYY-MM-DD。", field=window.field) from None
    if start >= end:
        raise ToolRejected("invalid_window", "结束日期必须晚于开始日期。", field=window.field)
    return start, end


def _typed_mask(dataset: Dataset, mask: pd.Series, field: str, parse, check, error_code: str) -> int:
    active = mask.to_numpy(copy=True)
    before = int(mask.sum())
    invalid = missing = 0
    positions = []
    for i, value in enumerate(dataset.frame[field]):
        if not active[i]:
            continue
        if value is None:
            missing += 1
            active[i] = False
            continue
        try:
            active[i] = check(parse(value))
        except ValueError:
            invalid += 1
            if len(positions) < 5:
                positions.append(i + 1)
    if invalid:
        raise ToolRejected(error_code, "字段含不符合声明类型的源值。", field=field,
                           positions=tuple(positions), counts=Counts(before, before, before-invalid-missing, missing,
                                                                    invalid_rows=invalid))
    mask[:] = active
    return missing


def select_rows(dataset: Dataset, initial: bytes, conditions: list[dict], window: DateWindow | None):
    mask = pd.Series([bool(value) for value in initial], index=dataset.frame.index, dtype=bool)
    missing_dates = 0
    if window is not None:
        start, end = _validate_window(window)
        missing_dates = _typed_mask(dataset, mask, window.field, parse_iso_date,
                                    lambda day: start <= day < end, "invalid_date")
    period_count = int(mask.sum())
    for condition in conditions:
        field, op = condition["field"], condition["op"]
        series = dataset.frame[field]
        if op == "is_null":
            mask &= series.isna()
        elif op == "not_null":
            mask &= series.notna()
        elif op == "in":
            mask &= series.isin(condition["values"])
        elif op == "eq":
            mask &= series.eq(condition["value"])
        elif op == "ne":
            mask &= series.notna() & series.ne(condition["value"])
        else:
            comparison = _COMPARE[op]
            kind = condition["numeric_type"]
            try:
                target = numeric_value(condition["value"], kind)
            except ValueError:
                raise ToolRejected("invalid_filter_value", "筛选阈值与声明的数值类型不匹配。", field=field) from None
            _typed_mask(dataset, mask, field, lambda value: numeric_value(value, kind),
                        lambda value: comparison(value, target), "invalid_numeric_value")
    return mask.to_numpy(copy=False).tobytes(), missing_dates, period_count


def preview_table(dataset: Dataset, selection: bytes, fields: list[str], limit: int) -> Table:
    cols = tuple(dataset.frame[name] for name in fields)
    rows = []
    if limit:
        for i, selected in enumerate(selection):
            if selected:
                row = tuple(col.iat[i] for col in cols)
                rows.append(tuple(v[:159] + "…" if v is not None and len(v) > 160 else v for v in row))
                if len(rows) == limit:
                    break
    return Table(tuple(fields), tuple(rows))


@dataclass
class Accumulator:
    operation: str
    valid: int = 0
    missing: int = 0
    total: int = 0
    extreme: int | None = None
    distinct: set[str] = field(default_factory=set)

    def add(self, value: str | int | None) -> None:
        if value is None:
            self.missing += 1
            return
        self.valid += 1
        if self.operation == "count_distinct":
            self.distinct.add(value)
        elif self.operation in ("sum", "mean"):
            self.total += value
        elif self.operation == "min":
            self.extreme = value if self.extreme is None else min(self.extreme, value)
        elif self.operation == "max":
            self.extreme = value if self.extreme is None else max(self.extreme, value)

    def result(self, kind: str | None) -> Number:
        if self.operation == "count":
            return self.valid
        if self.operation == "count_distinct":
            return len(self.distinct)
        if not self.valid:
            return None
        scale = _SCALE if kind == "decimal" else 1
        if self.operation == "mean":
            return ExplicitRatio.make(self.total, self.valid * scale)
        value = self.total if self.operation == "sum" else self.extreme
        if value % scale == 0:
            return value // scale
        fraction = Fraction(value, scale)
        return ExplicitRatio.make(fraction.numerator, fraction.denominator)


def _key_order(key: tuple[str | None, ...]):
    return tuple((value is None, value or "") for value in key)


def aggregate_rows(dataset: Dataset, selection: bytes, scope: Scope, input_rows: int, metric: Metric,
                   *, dimensions: tuple[str, ...] = (), daily: str | None = None,
                   sort: str = "key_asc", top_k: int | None = None, missing_dates: int = 0) -> Output:
    date_values = dataset.frame[daily].array if daily else None
    value_column = dataset.frame[metric.field].array if metric.field is not None else None
    keys = tuple(dataset.frame[name].array for name in dimensions)
    total = Accumulator(metric.operation)
    groups = {}
    input_selected = selection.count(1)
    limit = MAX_DAYS if daily else MAX_GROUPS
    invalid = 0
    invalid_positions = []
    # A day tied to a missing date is excluded, whereas a null dimension is a group.
    used = bytearray(selection) if daily else None
    for i, selected in enumerate(selection):
        if not selected:
            continue
        key = tuple(col[i] for col in keys)
        if daily:
            day = date_values[i]
            if day is None:
                used[i] = 0
                missing_dates += 1
                continue
            try:
                parse_iso_date(day)
            except ValueError:
                invalid += 1
                if len(invalid_positions) < 5:
                    invalid_positions.append((i + 1, daily, "invalid_date"))
                continue
            key = (day,)
        value = 1 if value_column is None else value_column[i]
        if metric.numeric_type and value is not None:
            try:
                value = numeric_value(value, metric.numeric_type)
            except ValueError:
                invalid += 1
                if len(invalid_positions) < 5:
                    invalid_positions.append((i + 1, metric.field, "invalid_numeric_value"))
                continue
        if key and key not in groups:
            counts = Counts(input_rows, input_selected, missing_date_rows=missing_dates)
            if any(item is not None and len(item) > MAX_GROUP_VALUE for item in key):
                raise ToolRejected("group_value_limit", "分组值超过 256 字符，请改用较短的分类字段。",
                                   counts=counts, scope=scope, metric=metric)
            if len(groups) == limit:
                raise ToolRejected("group_limit", f"分组超过 {limit} 个，请缩小范围或减少维度。",
                                   counts=counts, scope=scope, metric=metric)
            groups[key] = Accumulator(metric.operation)
        total.add(value)
        if key:
            groups[key].add(value)

    selected_rows = total.valid + total.missing + invalid
    counts = Counts(input_rows, selected_rows, total.valid, total.missing, missing_dates, invalid)
    if used is not None:
        scope = selection_scope(bytes(used), scope.date_windows, scope.period_rows)
    if invalid:
        _, failure_field, failure_code = invalid_positions[0]
        positions = tuple(i for i, field, code in invalid_positions if field == failure_field and code == failure_code)
        raise ToolRejected(failure_code,
                           "源值与声明的类型不匹配，未发布部分结果。", field=failure_field,
                           positions=positions, counts=counts, scope=scope, metric=metric)
    suffix = ("value", "selected_rows", "valid_rows", "missing_rows")
    overall = total.result(metric.numeric_type)
    if not (daily or dimensions):
        table = Table(suffix, ((overall, selected_rows, total.valid, total.missing),))
        return Output(scope, counts, table, metric=metric, value=overall, shape="scalar")

    rows = [(key, acc.result(metric.numeric_type), acc) for key, acc in groups.items()]
    direction = -1 if sort == "value_desc" else 1
    if sort == "key_asc":
        rows.sort(key=lambda row: _key_order(row[0]))
    else:
        rows.sort(key=lambda row: (row[1] is None, direction * as_fraction(row[1]) if row[1] is not None else 0,
                                   _key_order(row[0])))
    columns = (daily,) if daily else dimensions
    table = Table(tuple(f"group_{i + 1}" for i in range(len(columns))) + suffix, tuple(
        (*key, value, acc.valid + acc.missing, acc.valid, acc.missing) for key, value, acc in rows[:top_k]
    ))
    return Output(scope, counts, table, metric=metric, value=overall, shape="daily" if daily else "groups",
                  group_fields=columns, all_groups=len(rows))
