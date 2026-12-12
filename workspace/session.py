"""Per-session import cache and atomic activation of validated datasets."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

from workspace.agent.state import AssistantState
from workspace.csv_data import CsvError, Dataset, ParseConfig, identify, parse_csv
from workspace.tools.engine import ToolSession
from workspace.weekly_contract import ContractReport


@dataclass(frozen=True)
class ImportAttempt:
    filename: str
    dataset_id: str | None = None
    error: str | None = None


@dataclass
class DatasetContext:
    data: Dataset
    filename: str
    context_id: str = field(default_factory=lambda: uuid4().hex)
    contract_report: ContractReport | None = None
    tools: ToolSession = field(init=False, repr=False)
    latest_tool_evidence: str | None = None
    latest_chart_evidence: str | None = None
    assistant: AssistantState = field(default_factory=AssistantState, repr=False)

    def __post_init__(self) -> None:
        self.tools = ToolSession(self.data, self.context_id)


def display_filename(filename: str) -> str:
    leaf = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(char for char in leaf if char.isprintable())[:160] or "dataset.csv"


@dataclass
class WorkspaceSession:
    active: DatasetContext | None = None
    last_attempt: ImportAttempt | None = None
    uploader_generation: int = 0

    def import_csv(self, filename: str, payload: bytes, config: ParseConfig) -> ImportAttempt:
        filename = display_filename(filename)
        try:
            identity = identify(payload, config)
        except CsvError as error:
            return self.reject_upload(filename, str(error))

        if self.active is not None and self.active.data.identity == identity:
            self.active.filename = filename
        elif (self.last_attempt is not None and self.last_attempt.dataset_id == identity.dataset_id
              and self.last_attempt.error is not None):
            return self.reject_upload(filename, self.last_attempt.error, identity.dataset_id)
        else:
            try:
                dataset = parse_csv(payload, config)
            except CsvError as error:
                return self.reject_upload(filename, str(error), identity.dataset_id)
            if self.active is not None:
                self.active.assistant.cancel()
            self.active = DatasetContext(dataset, filename)

        self.last_attempt = ImportAttempt(filename, identity.dataset_id)
        return self.last_attempt

    def reject_upload(self, filename: str, error: str, dataset_id: str | None = None) -> ImportAttempt:
        self.last_attempt = ImportAttempt(display_filename(filename), dataset_id, error)
        return self.last_attempt

    def clear_context(self) -> None:
        if self.active is not None:
            self.active.assistant.cancel()
            self.active = DatasetContext(self.active.data, self.active.filename)

    def set_contract_report(self, context_id: str, report: ContractReport) -> bool:
        if (self.active is None or context_id != self.active.context_id
                or report.dataset_id != self.active.data.identity.dataset_id):
            return False
        self.active.contract_report = report
        return True

    def discard_upload_widget(self) -> None:
        self.uploader_generation += 1

    def remove_dataset(self) -> None:
        if self.active is not None:
            self.active.assistant.cancel()
        self.active = None
        self.last_attempt = None
        self.discard_upload_widget()
