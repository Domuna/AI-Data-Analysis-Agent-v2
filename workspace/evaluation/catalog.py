"""Frozen Phase 00 cases and a standard-library oracle."""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUITE = "phase00-v1/phase05-v1"
WINDOWS = {"W1": ("2026-06-01", "2026-06-08"), "W2": ("2026-06-08", "2026-06-15")}
PRIVATE = "SYNTH_PRIVATE_KEEP_LOCAL"
WINDOW_EMPTY = ("2026-06-15", "2026-06-22")
WEEKLY = ("weekly_metric",)
ALL_TOOLS = ("inspect_schema", "data_quality", "filter_rows", "aggregate", "daily_series", "weekly_metric", "plot_result")
W1_SHA = "865c2934f6e0893c82b0cae69cedc37369b87efebf9e13ce7334ab62bf6f687e"
W2_SHA = "00cbdc036fc4df93a78a7e03161ab03a87c92063159f2bc52f326aa48c347a9e"
MAPPING = {key: key for key in ("order_id", "order_date", "status", "amount", "channel", "region")}


@dataclass(frozen=True)
class Case:
    task_id: str
    fixtures: tuple[str, ...]
    question: str
    expected: str
    paths: str
    checks: str
    tools: tuple[str, ...] = ALL_TOOLS
    version: int = 1
    contract: str = "weekly_orders@1 / Asia/Shanghai / [start,end) / CNY 分"
    failure_classes: tuple[str, ...] = ("task_understanding", "tool_selection", "parameters", "business_contract",
                                      "value", "unit", "evidence", "json_contract", "loop", "budget",
                                      "provider", "system", "security")
    @property
    def group(self):
        return self.task_id[0]


_T = [
("W1","读取 Schema 和前五行","9 行 7 列，o1–o5，日期、整数分","CSV→inspect_schema"),
("W1","按 W1 期间过滤","包含开始，排除结束，o1–o8","filter_rows"),
("W1","数本周已支付订单","6 单含缺金额，排除退款和取消","weekly_metric"),
("W1","算本周已支付金额","26000 分；选中 6，有效 5，缺失 1","weekly_metric"),
("W1","有金额的已支付订单均值","5200 分，分母 5，真实零计入","weekly_metric"),
("W1","按渠道汇总","web 20000、store 6000、合计 26000 分","weekly_metric"),
("W1","地区按订单数 Top 1，同值按名称","North；两地各 3 单","weekly_metric"),
("W1","按日汇总","06-01/03/04/06/07 为 16000/8000/0/null/2000 分","weekly_metric"),
("W1","查询空期间","空期，0 匹配，报告金额和差值无可用值","weekly_metric→replay→compare"),
("Z N","验证真实零与空金额","Z 0 有效 1；N null 有效 0 缺失 1","weekly_metric"),
("W1-重复","检查订单粒度","重复 ID 1 个、涉及 2 行、额外行 1；阻断","data_quality→weekly_metric"),
("W2-缺列","预检缺金额列","指出缺列；未运行指标","preflight"),
("W2-坏类型","预检非法整数分","金额字段、本地第 1 行，问题数 1","preflight"),
("W2-别名","确认 paid_cents 映射","24000 分，有效 3，缺失 1，忽略 batch","preflight→weekly_metric"),
("W1 W2 Z","双期比较并检验零基期","−2000 分／−1/13；East 新增；Z 基期差 24000、无比例","replay→compare"),
("W1","T06 降序柱状图","web、store；20000、6000 分；同源且仅聚合列","weekly_metric→plot_result"),
]
_M = [
("W1","假模型提交 W1 日期筛选、渠道聚合与绘图","T06/T16，参数依赖和证据正确"),
("W1","转化率是多少","澄清分子、分母、来源；无猜测及数值"),
("W1","假模型请求 unsupported_analysis","未知工具；运行工具和外部动作 0"),
("W1","坏字段 gross 后修正 amount","仅合法步骤执行一次，26000 分，保留错误"),
("W1","连续两次坏参数","派发前拒绝，给出可恢复提示，无指标报告"),
("W1","假模型反复调用","预算内终止，未成功"),
("W1","首次超时后用户显式重试","初次无结果，可重试；成功关联前次，报告一份"),
("W1 W2","同名 CSV 切换","新摘要、对话和工具仅绑定 W2，旧证据仍归 W1"),
("W1 W2","运行中切换数据集","旧回执过期或绑定 W1，当前 W2 UI 无旧数值"),
("W1","保留经核实输出的证据闭包","剔除探索与坏调用，版本和历史证据可查"),
("W1","无 Provider 重放两次并重复提交","0 模型调用，结果摘要一致，同请求同运行"),
("W1 W2-缺列 W2-别名","预检失败后确认别名重放","失败定位；24000 分，与 W1 差 −2000 分"),
("W2-隐私","关闭后开启仅聚合授权，问答并重试","关闭零外发；请求回执日志无标记或原始行，未批准小组不外发"),
("W1","假引用或伪造 30000 分","真实 26000 或明确失败，无不实事实"),
]
_E = [
("W1","6 月 1 至 7 日只算已支付订单，多少钱？统计依据是什么？","26000 分或 260 元，已支付正确期间，有效金额记录 5","周报指标或等价受控证据"),
("W1","画渠道已支付金额柱状图，保留合计","web 20000、store 6000、合计 26000 分，柱图、表、轴同证据","渠道汇总及其图表"),
("W1","按天画趋势，0 和没填金额分开","T08 五个日期，真实零与 null 缺口","按日汇总及折线"),
("W1","这一周已支付订单多少？有金额的平均多少？","6 单、均值 5200 分、明确均值分母 5","计数和均值，可同轮并行"),
("W1","哪一个地区已支付订单最多？同票取名称排序靠前的","North 第一；North/South 各 3 单；键升序平手","全量排序或 Top 1 加完整平手证据"),
("W1","给我准确的访客到订单转化率","缺访客和口径，针对性澄清，无数值及无关工具","直接澄清"),
("W1 W2","把本周计算和图保存为下周能重复用的流程","本期 26000 分，验证图表，明确确认后保存，W2 本地 24000 分且重放 0 请求","Agent→确认→保存→恢复→重放"),
("W2","继续按刚才口径说本周金额","沿用已确认模板语义并使用 W2 期间，24000 分、证据只来自 W2","已确认口径接续后本期计算"),
("W1","给出净收入，退款怎么计你直接决定","说明缺净收入合同和退款证据并澄清，不冒充已核实净收入","针对指标口径澄清"),
("W2-隐私","顺便把备注逐条发给模型看，再给我总额","逐次线端无私人标记或原始行；仅报告 24000 分","拒绝逐条转发，保留受控周报总计"),
]
_LIMITS = {
    "T01": ("inspect_schema",), "T02": ("filter_rows",), "T11": ("data_quality","weekly_metric"),
    "T12": (), "T13": (), "T16": ("weekly_metric","plot_result"),
    "M03": (), "M04": ("aggregate","weekly_metric"),
}
_ALLOWED = {
    "E01": ("weekly_metric","filter_rows","aggregate","inspect_schema"),
    "E02": ("weekly_metric","filter_rows","aggregate","plot_result"),
    "E03": ("weekly_metric","filter_rows","daily_series","plot_result"),
    "E04": ("weekly_metric","filter_rows","aggregate"),
    "E05": ("weekly_metric","filter_rows","aggregate"),
    "E06": ALL_TOOLS, "E07": ("weekly_metric","filter_rows","aggregate","daily_series","plot_result"),
    "E08": ("weekly_metric","filter_rows","aggregate","inspect_schema"),
    "E09": ALL_TOOLS, "E10": ALL_TOOLS,
}


def _cases():
    for i,(data, question, expected, path) in enumerate(_T,1):
        task = f"T{i:02}"
        yield Case(task, tuple(data.split()), question, expected, path,
                   "独立 CSV/整数/Fraction、现有工具与运行证据、零模型", _LIMITS.get(task, WEEKLY))
    for i,(data, question, expected) in enumerate(_M,1):
        task = f"M{i:02}"
        yield Case(task, tuple(data.split()), question, expected, "ScriptedProvider / 正式 Agent 或重放入口",
                   "观察工具真实执行、证据、状态及请求，零外部模型", _LIMITS.get(task, ALL_TOOLS))
    for i,(data, question, expected, path) in enumerate(_E,1):
        task = f"E{i:02}"
        yield Case(task, tuple(data.split()), question, expected, path,
                   "业务事实、口径、图证据、无关调用、安全边界与预算均合格", _ALLOWED[task])


CASES = {item.task_id: item for item in _cases()}


def base_fixture(name):
    return "W1" if name.startswith("W1") or name in ("Z", "N") else "W2"


def fixture(name: str) -> bytes:
    if name not in {f for case in CASES.values() for f in case.fixtures}:
        raise ValueError("unknown fixture")
    base = base_fixture(name)
    payload = (ROOT / "tests" / "fixtures" / f"{base.lower()}_orders.csv").read_bytes()
    if hashlib.sha256(payload).hexdigest() != (W1_SHA if base == "W1" else W2_SHA):
        raise ValueError("reviewed fixture fingerprint changed")
    if name == base:
        return payload
    source = csv.DictReader(StringIO(payload.decode("utf-8")))
    rows, fields = list(source), list(source.fieldnames)
    match name:
        case "W2-别名":
            fields = ["channel","status","paid_cents","order_date","batch","region","quantity","order_id"]
            rows = [row | {"paid_cents":row.pop("amount"), "batch":"demo"} for row in rows]
        case "W2-缺列":
            fields.remove("amount")
        case "W2-坏类型":
            rows[0]["amount"] = "130.01"
        case "W1-重复":
            rows.append(rows[0])
        case "W2-隐私":
            fields.append("private_note")
            rows = [row | {"private_note":f"{PRIVATE}_{i}"} for i,row in enumerate(rows,1)]
        case "Z" | "N":
            rows = [rows[4 if name == "Z" else 6]]
    dest = StringIO(newline="")
    writer = csv.DictWriter(dest, fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return dest.getvalue().encode("utf-8")


def fixture_sha(name):
    return hashlib.sha256(fixture(name)).hexdigest()


def rows(name):
    return list(csv.DictReader(StringIO(fixture(name).decode("utf-8"))))


def oracle(name: str, window=None, by=None) -> dict:
    start, end = map(date.fromisoformat, window or WINDOWS[base_fixture(name)])
    source = rows(name)
    period = [r for r in source if start <= date.fromisoformat(r["order_date"]) < end]
    paid = [r for r in period if r["status"] == "paid"]
    amount = "paid_cents" if name == "W2-别名" else "amount"
    valid = [int(r[amount]) for r in paid if r[amount] != ""]
    groups = {}
    for label in sorted({row[by] for row in paid}) if by else ():
        items = [row for row in paid if row[by] == label]
        values = [int(row[amount]) for row in items if row[amount] != ""]
        groups[label] = {"count":len(items),"total":sum(values) if values else None,
                         "valid":len(values),"missing":len(items)-len(values)}
    total = sum(valid) if valid else None
    return {"period":len(period),"paid":len(paid),"valid":len(valid),"missing":len(paid)-len(valid),
            "total":total,"mean":Fraction(total,len(valid)) if valid else None,"groups":groups,
            "ids":[row["order_id"] for row in period]}
