"""Bounded CSV ingestion and descriptive statistics over the accepted rows."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import date

import pandas as pd
from jsonschema import Draft202012Validator

MAX_BYTES = 25 * 1024**2
MAX_ROWS = 100_000
MAX_COLUMNS = 50
MAX_FIELD_CHARS = 8192
MAX_PHYSICAL_LINE_CHARS = MAX_COLUMNS * (2 * MAX_FIELD_CHARS + 3) + 2
PARSER_VERSION = 1

_INTEGER = re.compile(r"[+-]?[0-9]+")
_LEADING_ZERO = re.compile(r"[+-]?0[0-9]+")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_ID_NAME = re.compile(r"(?:^|[ _-])id$|编号$|订单号$")
_DATE_NAME = re.compile(r"(?:^|[ _-])date$|日期$")
_MEASURE_NAME = re.compile(
    r"(?:^|[ _-])(?:amount|price|quantity|qty|units|count|revenue|cents)$|金额$|数量$"
)
_PARSER_SETTINGS = Draft202012Validator({
    "type": "object",
    "properties": {"version": {"const": 1}, "encoding": {"const": "utf-8-sig"},
                   "delimiter": {"enum": [",", ";", "\t"]}},
    "required": ["version", "encoding", "delimiter"],
    "additionalProperties": False,
})


class CsvError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ParseConfig:
    delimiter: str = ","
    encoding: str = "utf-8-sig"
    version: int = PARSER_VERSION

    def __post_init__(self) -> None:
        if type(self.version) is not int or not _PARSER_SETTINGS.is_valid(asdict(self)):
            raise CsvError("parser_config", "CSV 解析配置不受支持，请选择可用的分隔符。")

    def canonical_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class DatasetIdentity:
    dataset_id: str
    content_sha256: str
    size_bytes: int
    config: ParseConfig


@dataclass(frozen=True)
class FieldProfile:
    name: str
    logical_type: str
    role: str
    missing: int
    invalid: int
    issue: str | None = None


@dataclass(frozen=True)
class NumericSummary:
    field: str
    count: int
    mean: float | None
    std: float | None
    min: float | None
    q25: float | None
    median: float | None
    q75: float | None
    max: float | None
    incomplete: bool


@dataclass(frozen=True)
class Dataset:
    identity: DatasetIdentity
    frame: pd.DataFrame
    fields: tuple[FieldProfile, ...]
    numeric: tuple[NumericSummary, ...]
    duplicate_rows: int


def identify(payload: bytes, config: ParseConfig) -> DatasetIdentity:
    check_size(len(payload))
    digest = hashlib.sha256(payload).hexdigest()
    dataset_id = hashlib.sha256(
        b"ai-data-analysis/csv\0" + bytes.fromhex(digest) + config.canonical_json().encode("ascii")
    ).hexdigest()
    return DatasetIdentity(dataset_id, digest, len(payload), config)


def check_size(size: int) -> None:
    if size > MAX_BYTES:
        raise CsvError("file_too_large", "CSV 超过 25 MiB。请缩小数据范围后重新上传。")
    if size == 0:
        raise CsvError("empty_file", "CSV 文件为空，请上传包含表头和数据记录的文件。")


def parse_csv(payload: bytes, config: ParseConfig) -> Dataset:
    identity = identify(payload, config)
    frame = _read_frame(payload, config)
    profiles = []
    statistics = []
    for name in frame.columns:
        profile, summary = _profile(name, frame[name])
        profiles.append(profile)
        if summary is not None:
            statistics.append(summary)
    duplicate_rows = int(frame.duplicated(keep="first").sum())
    return Dataset(identity, frame, tuple(profiles), tuple(statistics), duplicate_rows)


def _read_frame(payload: bytes, config: ParseConfig) -> pd.DataFrame:
    try:
        with io.TextIOWrapper(io.BytesIO(payload), encoding=config.encoding, newline="") as stream:
            records = csv.reader(_bounded_lines(stream), delimiter=config.delimiter, strict=True)
            headers = next(records, None)
            if not headers:
                raise CsvError("empty_header", "CSV 没有有效表头，请检查文件内容。")
            if len(headers) > MAX_COLUMNS:
                raise CsvError("too_many_columns", "CSV 超过 50 列，请减少源文件列数。")
            _check_fields(headers, 1)
            stripped = [name.strip() for name in headers]
            if any(not name for name in stripped):
                raise CsvError("empty_column", "CSV 表头含空字段名，请在源文件中补全。")
            if len(set(stripped)) != len(headers):
                raise CsvError("duplicate_header", "CSV 含重复表头，包括去除首尾空白后同名的字段。")

            columns: list[list[str | None]] = [[] for _ in headers]
            for count, row in enumerate(records, start=1):
                if count > MAX_ROWS:
                    raise CsvError("too_many_rows", "CSV 超过 100,000 条记录，请缩小数据范围。")
                if len(row) != len(headers):
                    raise CsvError("inconsistent_columns", f"第 {count} 条数据记录列数与表头不符，请检查分隔符或引号。")
                _check_fields(row, count + 1)
                for column, value in zip(columns, row, strict=True):
                    column.append(value if value != "" else None)
    except UnicodeDecodeError:
        raise CsvError("encoding", "无法按 UTF-8 读取 CSV，请另存为 UTF-8 后重试。") from None
    except csv.Error:
        raise CsvError("malformed_csv", "CSV 引号、转义或字段长度不符合解析限制，请检查源文件。") from None

    if not columns[0]:
        raise CsvError("no_data_rows", "CSV 只有表头，请上传至少一条数据记录。")
    return pd.DataFrame(dict(zip(headers, columns, strict=True)), dtype=object)


def _bounded_lines(stream: io.TextIOWrapper):
    while line := stream.readline(MAX_PHYSICAL_LINE_CHARS + 1):
        if len(line) > MAX_PHYSICAL_LINE_CHARS:
            raise CsvError("line_too_long", "CSV 中单行超出可解析的长度，请拆分过宽的记录。")
        yield line


def _check_fields(row: list[str], record: int) -> None:
    if any(len(value) > MAX_FIELD_CHARS for value in row):
        raise CsvError("field_too_long", f"第 {record} 条 CSV 记录有字段超过 8,192 个字符（含表头计数）。")
    if any("\x00" in value for value in row):
        raise CsvError("nul_character", f"第 {record} 条 CSV 记录含不支持的空字节（含表头计数）。")


def parse_iso_date(value: str) -> date:
    if not _DATE.fullmatch(value):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(value)


def parse_integer(value: str) -> int:
    if not _INTEGER.fullmatch(value) or len(value.lstrip("+-")) > 19:
        raise ValueError("expected a signed 64-bit integer")
    number = int(value)
    if not -(2**63) <= number < 2**63:
        raise ValueError("expected a signed 64-bit integer")
    return number


def _valid_date(value: str) -> bool:
    try:
        parse_iso_date(value)
    except ValueError:
        return False
    return True


def _is_number(value: str) -> bool:
    return bool(_NUMBER.fullmatch(value)) and math.isfinite(float(value))


def _profile(name: str, series: pd.Series) -> tuple[FieldProfile, NumericSummary | None]:
    values = [value for value in series if value is not None]
    missing = len(series) - len(values)
    label = name.strip().lower()
    measure_hint = bool(_MEASURE_NAME.search(label))
    if _ID_NAME.search(label) or (not measure_hint and any(_LEADING_ZERO.fullmatch(v) for v in values)):
        return FieldProfile(name, "string_id", "标识符（原文）", missing, 0), None
    if _DATE_NAME.search(label) or any(_DATE.fullmatch(v) for v in values):
        invalid = sum(not _valid_date(v) for v in values)
        issue = "含无效日历日期，源值保持不变。" if invalid else None
        return FieldProfile(name, "date" if not invalid else "text", "日期", missing, invalid, issue), None
    if not values:
        return FieldProfile(name, "unknown", "未判定", missing, 0), None
    if all(v.lower() in ("true", "false") for v in values):
        return FieldProfile(name, "boolean", "标记", missing, 0), None

    numbers = sum(_is_number(v) for v in values)
    if numbers == len(values):
        kind = "integer" if all(_INTEGER.fullmatch(v) for v in values) else "decimal"
        converted = pd.Series((float(value) for value in values), dtype="float64")
        description = converted.describe()
        stats = [float(description[key]) for key in ("mean", "std", "min", "25%", "50%", "75%", "max")]
        incomplete = any(not math.isfinite(v) for v in (stats if numbers > 1 else stats[:1] + stats[2:]))
        summary = NumericSummary(
            name, numbers, *(v if math.isfinite(v) else None for v in stats), incomplete
        )
        return FieldProfile(name, kind, "度量", missing, 0), summary
    if measure_hint or numbers > len(values) / 2:
        invalid = len(values) - numbers
        return FieldProfile(name, "text", "度量候选", missing, invalid, "含无效数值，未计算该列描述统计。"), None
    return FieldProfile(name, "text", "维度", missing, 0), None
