"""Trusted execution scope and the explicitly allowed model-facing data."""

from __future__ import annotations

from dataclasses import dataclass

from workspace.csv_data import Dataset, ParseConfig
from workspace.tools.registry import REGISTRY
from workspace.weekly_contract import ContractReport


PILOT_QUESTIONS = {
    "E01": "按已确认的周报期间，已支付订单金额合计是多少？请给出计算依据。",
    "E02": "按已确认的周报期间，画各渠道已支付金额柱状图，保留全量合计。",
    "E06": "请给出本期从访客到订单的转化率。",
}
_SYNTHETIC = {
    "865c2934f6e0893c82b0cae69cedc37369b87efebf9e13ce7334ab62bf6f687e": ("2026-06-01", "2026-06-08"),
    "c4bb52529d843cd560d0797b3e50b541e7d9db1f59f4a0fa816f3cdb7424315a": ("2026-06-01", "2026-06-08"),
    "00cbdc036fc4df93a78a7e03161ab03a87c92063159f2bc52f326aa48c347a9e": ("2026-06-08", "2026-06-15"),
    "707fe21727f8290ad0c3f959c551768af9552176a2e6ea9e5f6c60e684d686d2": ("2026-06-08", "2026-06-15"),
}
_CATEGORIES = {
    "status": frozenset({"paid", "refunded", "cancelled"}),
    "channel": frozenset({"web", "store"}),
    "region": frozenset({"North", "South", "East"}),
}
_PUBLIC_FIELDS = frozenset({"order_date", "amount", "quantity", "region", "channel", "status"})


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class DataPolicy:
    dataset: Dataset
    contract: ContractReport | None
    external: bool = False
    approved: bool = False

    @property
    def synthetic(self) -> bool:
        identity = self.dataset.identity
        return identity.content_sha256 in _SYNTHETIC and identity.config == ParseConfig()

    @property
    def approved_window(self) -> tuple[str, str] | None:
        return _SYNTHETIC.get(self.dataset.identity.content_sha256)

    def permits_external_question(self, question: str) -> bool:
        return question in PILOT_QUESTIONS.values()

    @property
    def weekly(self) -> ContractReport | None:
        report = self.contract
        if report is None or report.issues or report.fields is None or report.start is None or report.end is None:
            return None
        if report.dataset_id != self.dataset.identity.dataset_id:
            return None
        if self.external and (report.start.isoformat(), report.end.isoformat()) != self.approved_window:
            return None
        return report

    @property
    def fields(self) -> dict[str, str]:
        fields = {}
        for index, profile in enumerate(self.dataset.fields, start=1):
            if self.synthetic and profile.name not in _PUBLIC_FIELDS:
                continue
            if not self.synthetic and profile.logical_type == "string_id":
                continue
            alias = profile.name if self.synthetic else f"f{index}"
            fields[alias] = profile.name
        return fields

    def question(self, question: str, history: tuple[str, ...]) -> dict:
        if self.external and (not self.approved or not self.synthetic or not self.permits_external_question(question)):
            raise PolicyError("external_not_approved")
        if not question.strip() or len(question) > 1000:
            raise PolicyError("invalid_question")
        by_name = {profile.name: profile.logical_type for profile in self.dataset.fields}
        return {
            "question": question, "prior_local_questions": [] if self.external else [x[:500] for x in history[-2:]],
            "fields": [{"alias": alias, "type": by_name[name]} for alias, name in self.fields.items()],
            "row_count": len(self.dataset.frame), "weekly_confirmed": self.weekly is not None,
            "window": [self.weekly.start.isoformat(), self.weekly.end.isoformat()] if self.weekly else None,
        }

    def translate(self, name: str, args: dict, references: dict[str, str], question: str) -> tuple[dict, dict]:
        """Translate recognized aliases, retaining an independent safe protocol echo."""
        safe = dict(args)
        local = dict(args)
        aliases = self.fields

        def resolve(value: str) -> str:
            if value not in aliases:
                raise PolicyError("unknown_field_alias")
            return aliases[value]

        for key in ("field", "date_field", "unique_field"):
            if key in local:
                local[key] = resolve(local[key])
        for key in ("fields", "group_by"):
            if key in local and not (name == "weekly_metric" and key == "group_by"):
                local[key] = [resolve(value) for value in local[key]]
        if "date_window" in local:
            window = dict(local["date_window"])
            window["field"] = resolve(window["field"])
            confirmed = self.weekly
            confirmed_window = confirmed is not None and (
                window["field"], window["start"], window["end"]
            ) == (confirmed.fields.order_date, confirmed.start.isoformat(), confirmed.end.isoformat())
            if not confirmed_window and (self.external or not all(window[key] in question for key in ("start", "end"))):
                raise PolicyError("unconfirmed_window")
            local["date_window"] = window
        if "conditions" in local:
            conditions = []
            for condition in local["conditions"]:
                item = dict(condition)
                alias = item["field"]
                item["field"] = resolve(alias)
                if item["op"] in ("eq", "ne", "in"):
                    values = item.get("values", [item.get("value")])
                    if not self.synthetic or not all(v in _CATEGORIES.get(alias, ()) for v in values):
                        raise PolicyError("unapproved_category")
                conditions.append(item)
            local["conditions"] = conditions
        if "source_ref" in local:
            if local["source_ref"] not in references:
                raise PolicyError("unknown_reference")
            local["source_ref"] = references[local["source_ref"]]
        return local, safe

    def display_group(self, labels: tuple, index: int) -> list:
        if self.synthetic and all(isinstance(label, str) and any(label in values for values in _CATEGORIES.values())
                                  for label in labels):
            return list(labels)
        return [f"group_{index + 1}"]


def tool_permissions() -> frozenset[tuple[str, int]]:
    return frozenset(REGISTRY)


def restricted_definitions(definitions: list[dict]) -> list[dict]:
    """Shrink the exported schemas at the release boundary; the dispatcher still uses the originals."""
    for definition in definitions:
        properties = definition["function"]["parameters"]["properties"]
        for name in ("preview_rows", "preview_fields"):
            properties.pop(name, None)
    return definitions
