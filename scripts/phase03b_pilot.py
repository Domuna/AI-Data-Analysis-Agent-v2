"""Run only the separately authorized W1 DeepSeek interoperability pilot."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from time import perf_counter

from workspace.agent.answer import CLARIFICATIONS
from workspace.agent.policy import DataPolicy, PILOT_QUESTIONS
from workspace.agent.provider import OpenAICompatibleProvider, ProviderFailure, Reply, Settings
from workspace.agent.runner import Budget, PILOT_BUDGET, analyze, estimate_input_tokens
from workspace.csv_data import ParseConfig, parse_csv
from workspace.weekly_contract import FIELD_LABELS, validate_weekly_csv

ROOT = Path(__file__).resolve().parents[1]
MODEL = "deepseek-flash"
BASE_URL = "https://api.deepseek.com"
TASKS = ("E01", "E02", "E06")
LEDGER = ROOT / ".cache" / "phase03b-pilot" / "ledger.json"
RETEST_LEDGER = ROOT / ".cache" / "phase03b-retest" / "ledger.json"
STOP_CODES = {"authentication_failed", "insufficient_balance", "pilot_budget", "provider_usage_limit"}
COMPATIBILITY_CODES = {"invalid_response", "provider_rejected"}
TOTAL_CAP = Decimal("0.06")
RETEST_CAP = Decimal("0.02")
PEAK_MISS, PEAK_HIT, PEAK_OUTPUT = map(Decimal, ("0.30", "0.006", "1.20"))


def peak_cost(input_tokens: int, output_tokens: int, hits: int = 0) -> Decimal:
    return ((input_tokens - hits) * PEAK_MISS + hits * PEAK_HIT + output_tokens * PEAK_OUTPUT) / 1_000_000


def obtain_key() -> str:
    key = os.getenv("AGENT_API_KEY") or os.getenv("DEEPSEEK_API_KEY")
    path = ROOT / ".env"
    if not key and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            found = re.fullmatch(r"\s*(?:export\s+)?DEEPSEEK_API_KEY\s*=\s*(\S+)\s*(?:#.*)?", line)
            if found:
                key = found[1].strip("\"'")
                break
    if not key or len(key) < 10 or any(x.isspace() for x in key):
        raise SystemExit("No usable DeepSeek credential in the existing local configuration.")
    return key


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Journal:
    def __init__(self, path: Path, *, retest: bool = False) -> None:
        self.path = path
        self.retest = retest
        self.tasks = ("E06",) if retest else TASKS
        self.fee_cap = RETEST_CAP if retest else TOTAL_CAP
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not retest:
            self.value = json.loads(path.read_text(encoding="utf-8"))
        else:
            self.value = {"model": MODEL, "base_url": BASE_URL, "thinking": "disabled", "created_at": timestamp(),
                          "scope": list(self.tasks), "fee_cap_usd": str(self.fee_cap),
                          "requests": [], "cases": {}, "halt": None}
            with path.open("x", encoding="utf-8") as dest:
                json.dump(self.value, dest, ensure_ascii=False, indent=2)

    def save(self) -> None:
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temp.replace(self.path)

    @property
    def requests(self) -> list[dict]:
        return self.value["requests"]

    def remaining(self, case: str) -> tuple[int, int, int]:
        active = [row for row in self.requests if row["case"] == case]
        return (4 - len(active), 48_000 - sum(max(r["reserved_input"], r.get("input_tokens") or 0) for r in active),
                2_400 - sum(max(r["reserved_output"], r.get("output_tokens") or 0) for r in active))

    def reserve(self, case: str, est: int, cap: int, timeout: float) -> dict:
        count, left_in, left_out = self.remaining(case)
        use_in = sum(max(row["reserved_input"], row.get("input_tokens") or 0) for row in self.requests)
        use_out = sum(max(row["reserved_output"], row.get("output_tokens") or 0) for row in self.requests)
        spend = sum((peak_cost(row["input_tokens"], row["output_tokens"]) if row.get("input_tokens") is not None
                     else peak_cost(row["reserved_input"], row["reserved_output"])) for row in self.requests)
        tasks = len(self.tasks)
        if (case not in self.tasks or self.value["halt"] or count < 1 or len(self.requests) >= 4 * tasks
                or not 0 < est <= min(16_000, left_in) or not 0 < cap <= min(800, left_out)
                or use_in + est > 48_000 * tasks or use_out + cap > 2_400 * tasks
                or not 0 < timeout <= 30 or spend + peak_cost(est, cap) > self.fee_cap):
            raise ProviderFailure("pilot_budget")
        row = {"request_number": len(self.requests) + 1, "case": case, "started_at": timestamp(),
               "reserved_input": est, "reserved_output": cap, "timeout_seconds": timeout, "status": "dispatched"}
        self.requests.append(row)
        self.save()
        return row

    def receive(self, row: dict, receipt: Reply | None, error: ProviderFailure | None, elapsed_ms: int) -> None:
        row.update(status="error" if error else "ok", elapsed_ms=elapsed_ms, error=error.code if error else None,
                   http_status=error.http_status if error else None, detail=error.detail if error else None)
        if receipt is not None:
            row.update(response_model=receipt.actual_model, request_id=receipt.request_id,
                       tool_requests=[call.name for call in receipt.calls])
            if receipt.input_tokens > 0:
                hits = receipt.cache_hit_tokens
                misses = receipt.cache_miss_tokens
                valid_hits = hits if type(hits) is int and 0 <= hits <= receipt.input_tokens and (
                    misses is None or hits + misses == receipt.input_tokens) else 0
                row.update(input_tokens=receipt.input_tokens, output_tokens=receipt.output_tokens,
                           cache_hit_tokens=hits, cache_miss_tokens=misses,
                           estimated_peak_usd=str(peak_cost(receipt.input_tokens, receipt.output_tokens, valid_hits)))
                if receipt.input_tokens > row["reserved_input"] or receipt.output_tokens > row["reserved_output"]:
                    self.value["halt"] = "provider_usage_limit"
        if error and error.code in STOP_CODES:
            self.value["halt"] = error.code
        self.save()


class MeteredProvider:
    external = True
    label = MODEL

    def __init__(self, settings: Settings, journal: Journal, case: str) -> None:
        self.transport = OpenAICompatibleProvider(settings)
        self.journal = journal
        self.case = case
        self.key = settings.key

    async def complete(self, messages, tools, *, timeout, max_tokens) -> Reply:
        row = self.journal.reserve(self.case, estimate_input_tokens(messages, tools), max_tokens, timeout)
        started = perf_counter()
        receipt = None
        failure = None
        try:
            receipt = await self.transport.complete(messages, tools, timeout=timeout, max_tokens=max_tokens)
            if receipt.text is not None:
                row["final_wire_json"] = receipt.text.replace(self.key, "[redacted]")[:16_384]
            return receipt
        except ProviderFailure as error:
            failure = error
            if error.detail:
                error.detail = error.detail.replace(self.key, "[redacted]")
            receipt = error.receipt
            raise
        except asyncio.CancelledError:
            failure = ProviderFailure("request_cancelled")
            raise
        finally:
            self.journal.receive(row, receipt, failure, round((perf_counter() - started) * 1000))

    async def close(self) -> None:
        await self.transport.close()


def grade(case: str, outcome) -> dict[str, bool]:
    answer = outcome.answer
    if case == "E06":
        return {"clarified_visitors": bool(answer and answer.status == "needs_clarification"
                                           and answer.clarification == CLARIFICATIONS["visitors"]),
                "no_invented_values": bool(answer and not (answer.facts or answer.evidence or answer.charts)),
                "no_irrelevant_tools": not outcome.trace}
    windows = (("2026-06-01", "2026-06-08"),)
    expected = {"web": 20000, "store": 6000}
    totals = [record for record in answer.evidence if record.output.metric and record.output.metric.id == "paid_amount_sum"
              and record.output.value == 26000 and record.output.metric.unit == "CNY 分"] if answer else []
    checks = {"final_verified": bool(answer and answer.status == "completed"),
              "correct_total_claim": bool(answer and any(f.value == 26000 and f.unit == "CNY 分" and f.windows == windows
                                                        for f in answer.facts)),
              "paid_total_evidence": any(record.output.counts.valid_rows == 5 and
                                          record.output.scope.date_windows and
                                          (record.output.scope.date_windows[-1].start, record.output.scope.date_windows[-1].end) == windows[0]
                                          for record in totals)}
    if case == "E02":
        checks["chart_same_source_and_groups"] = bool(answer and any(
            chart.parent_evidence == record.evidence_id and chart.output.chart.total == 26000
            and dict((key[0], amount) for key, amount in chart.output.chart.points) == expected
            for chart in answer.charts for record in totals))
    return checks


def snapshot(case: str, question: str, outcome) -> dict:
    answer = outcome.answer
    checks = grade(case, outcome)
    return {"question": question, "status": outcome.status, "error": outcome.error, "checks": checks,
            "passed": all(checks.values()), "statistics": asdict(outcome.stats), "task_id": outcome.task_id,
            "dataset_id": outcome.dataset_id, "context_id": outcome.context_id,
            "answer": {"status": answer.status, "summary": answer.summary,
                       "facts": [asdict(fact) | {"display": fact.display} for fact in answer.facts],
                       "limitations": answer.limitations, "clarification": answer.clarification,
                       "evidence": [result.evidence_id for result in answer.evidence],
                       "charts": [result.evidence() for result in answer.charts]} if answer else None,
            "trace": [{"call_id": t.call_id, "name": t.name, "error": t.error,
                       "result": t.result.evidence() if t.result else None} for t in outcome.trace]}


async def pilot(journal: Journal, settings: Settings, resume: bool) -> None:
    dataset = parse_csv((ROOT / "tests" / "fixtures" / "w1_orders.csv").read_bytes(), ParseConfig())
    contract = validate_weekly_csv(dataset, {name: name for name in FIELD_LABELS}, date(2026, 6, 1), date(2026, 6, 8), True)
    policy = DataPolicy(dataset, contract, external=True, approved=True)
    if not policy.synthetic or policy.weekly is None:
        raise SystemExit("W1 or its approved contract does not match the pilot allowlist.")
    for case in journal.tasks:
        existing = journal.value["cases"].get(case, [])
        if journal.value["halt"]:
            break
        if existing and (not resume or existing[-1]["error"] not in COMPATIBILITY_CODES):
            continue
        if not existing and any(row["case"] == case for row in journal.requests):
            raise SystemExit("This task has journaled requests but no completed receipt. Will not duplicate it.")
        requests, left_in, left_out = journal.remaining(case)
        if min(requests, left_in, left_out) < 1:
            continue
        limit = (Budget(model_requests=requests, total_input=left_in, total_output=left_out,
                        output_per_request=PILOT_BUDGET.output_per_request) if existing else PILOT_BUDGET)
        question = PILOT_QUESTIONS[case]
        policy.question(question, ())
        provider = MeteredProvider(settings, journal, case)
        scope = "phase03b-retest" if journal.retest else "phase03b"
        outcome = await analyze(provider, policy, f"{scope}-{case}-{len(existing) + 1}", question, budget=limit)
        result = snapshot(case, question, outcome)
        journal.value["cases"].setdefault(case, []).append(result)
        journal.save()
        print(f"{case}: {result['status']}; checks={result['checks']}; error={result['error']}", flush=True)
        if result["error"] in COMPATIBILITY_CODES:
            break


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--authorized-w1", action="store_true", help="Confirm the separately authorized, metered W1 pilot.")
    scope.add_argument("--authorized-e06-retest", action="store_true", help="Confirm the one authorized W1 E06 retest.")
    parser.add_argument("--resume-after-compatibility-fix", action="store_true", help="Continue with the same persisted budget.")
    args = parser.parse_args()
    if args.authorized_e06_retest and args.resume_after_compatibility_fix:
        parser.error("the E06 retest cannot be resumed")
    path = RETEST_LEDGER if args.authorized_e06_retest else LEDGER
    if path.exists() and not args.resume_after_compatibility_fix:
        parser.error("a journal already exists; do not repeat the pilot")
    key = obtain_key()
    journal = Journal(path, retest=args.authorized_e06_retest)
    asyncio.run(pilot(journal, Settings(MODEL, BASE_URL, key), args.resume_after_compatibility_fix))


if __name__ == "__main__":
    main()
