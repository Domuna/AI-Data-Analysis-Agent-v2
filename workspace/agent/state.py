"""An idempotent, session-owned task slot and a bounded conversation history."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from threading import Event, Thread

from workspace.agent.policy import DataPolicy
from workspace.agent.provider import Provider
from workspace.agent.runner import Budget, Outcome, analyze


@dataclass
class Job:
    submit_id: str
    dataset_id: str
    context_id: str
    question: str
    cancel: Event = field(default_factory=Event)
    future: Future = field(default_factory=Future)


@dataclass
class AssistantState:
    turns: list[tuple[str, Outcome]] = field(default_factory=list)
    job: Job | None = None
    last_submit_id: str | None = None

    def start(self, submit_id: str, policy: DataPolicy, context_id: str, question: str,
              make_provider: Callable[[], Provider], budget: Budget) -> bool:
        if self.job is not None or submit_id == self.last_submit_id:
            return False
        history = tuple(question for question, _ in self.turns[-2:])
        previous = self.turns[-1] if self.turns else None
        retry_of = (previous[1].task_id if previous and previous[0] == question
                    and previous[1].dataset_id == policy.dataset.identity.dataset_id
                    and previous[1].context_id == context_id and previous[1].answer is None
                    and previous[1].error in ("model_timeout", "network_error", "rate_limit", "provider_unavailable")
                    else None)
        policy.question(question, history)
        job = Job(submit_id, policy.dataset.identity.dataset_id, context_id, question)
        self.job = job
        self.last_submit_id = submit_id

        def worker() -> None:
            try:
                result = asyncio.run(analyze(make_provider(), policy, context_id, question,
                                               history=history, budget=budget, cancelled=job.cancel.is_set))
            except Exception as error:
                job.future.set_exception(error)
            else:
                job.future.set_result(replace(result, retry_of=retry_of) if retry_of else result)

        Thread(target=worker, name="local-analysis-task", daemon=True).start()
        return True

    def cancel(self) -> None:
        if self.job is not None:
            self.job.cancel.set()

    def collect(self, dataset_id: str, context_id: str) -> bool:
        job = self.job
        if job is None or not job.future.done():
            return False
        self.job = None
        if job.dataset_id != dataset_id or job.context_id != context_id:
            return False
        result = job.future.result()
        if (result.dataset_id, result.context_id) != (dataset_id, context_id):
            return False
        self.turns.append((job.question, result))
        self.turns[:] = self.turns[-6:]
        return True
