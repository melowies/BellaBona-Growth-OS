"""The workers of research jobs: up to four companies are fetched side by side, and one at a time uses the model.

The workers keep no state of their own. Whether to go on is read from the queue, so pause, resume and cancel need no
signal besides the change in the database.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol

from app.ai import AIDisabledError, AIInterrupted, AIModelMissingError, AIUnavailableError, HealthStatus, ProviderHealth
from app.core.logging import get_logger
from app.discovery.http import DiscoveryInterrupted
from app.research.queue import RUNNING, STAGES, Claim, JobQueue, StageOutcome

logger = get_logger("app.research.jobs")

FETCHERS = 4
RUNTIME_CHECK_SECONDS = 60.0
_POLL_SECONDS = 1.0  # for retries that become due; everything else wakes the workers
_ERROR_PAUSE_SECONDS = 5.0
_RUNTIME_ERRORS = (AIUnavailableError, AIModelMissingError, AIDisabledError)


class TemporaryFailure(Exception):
    """The stage may succeed later. It is repeated a limited number of times."""


class PermanentFailure(Exception):
    """Repeating the stage cannot help."""


@dataclass(frozen=True)
class StageContext:
    job_id: int
    company_id: int
    attempt: int = 1
    last_attempt: bool = False  # a failure now is final
    options: Mapping[str, object] = field(default_factory=dict)
    # To be asked before every step that takes long, and handed to the HTTP client and the AI provider.
    should_stop: Callable[[], bool] = lambda: False


class Stage(Protocol):
    """One step for one company. It may run again after an interruption, so it must cope with its own earlier traces.

    What belongs to the finished stage goes into `StageOutcome.save`. To stop when asked, raise DiscoveryInterrupted or
    AIInterrupted. If the AI runtime is down, let its AIError pass: the company then waits until the runtime is back.
    """

    name: str
    uses_model: bool

    def run(self, context: StageContext) -> StageOutcome: ...


def _always_ready() -> ProviderHealth:
    return ProviderHealth(HealthStatus.OK)


class JobRunner:
    def __init__(
        self, queue: JobQueue, stages: Sequence[Stage], *, health: Callable[[], ProviderHealth] = _always_ready,
        fetchers: int = FETCHERS, runtime_check_seconds: float = RUNTIME_CHECK_SECONDS,
    ) -> None:
        self.queue = queue
        self._stages = {s.name: s for s in sorted(stages, key=lambda s: STAGES.index(s.name))}
        self._order = list(self._stages)
        self._model_stages = [s.name for s in self._stages.values() if s.uses_model]
        self._other_stages = [s.name for s in self._stages.values() if not s.uses_model]
        self._health, self._check_seconds, self._fetchers = health, runtime_check_seconds, fetchers
        self._runtime_ok = False  # only touched by the model thread
        self._next_check = 0.0
        self._blocked_because = ""
        self._closing = threading.Event()
        self._news = threading.Condition()
        self._generation = 0
        self._threads: list[threading.Thread] = []

    @property
    def first_stage(self) -> str:
        return self._order[0]

    @property
    def lanes(self) -> dict[str, int]:
        """For every stage, how many companies are worked on side by side."""
        return {name: 1 if stage.uses_model else self._fetchers for name, stage in self._stages.items()}

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._threads or self._closing.is_set():
            return
        lanes = [(self._other_stages, False)] * self._fetchers + ([(self._model_stages, True)] if self._model_stages else [])
        for number, (stages, model) in enumerate(lanes):
            thread = threading.Thread(
                target=self._work, args=(stages, model), name="research-model" if model else f"research-fetch-{number}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def close(self, timeout: float = 10.0) -> bool:
        """Ask every worker to stop. False if one is still busy, for example with a long answer of the model."""
        self._closing.set()
        self.wake()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        return not any(t.is_alive() for t in self._threads)

    def wake(self) -> None:
        with self._news:
            self._generation += 1
            self._news.notify_all()

    # ------------------------------------------------------------------- workers
    def _work(self, stages: Sequence[str], model: bool) -> None:
        while not self._closing.is_set():
            seen = self._generation
            try:
                busy = self._step(stages, model)
            except Exception:  # a worker must outlive any problem, or the job would stand still without a word
                if self._closing.is_set():
                    return
                logger.exception("Research worker failed outside a stage")
                self._closing.wait(_ERROR_PAUSE_SECONDS)
                continue
            if not busy:
                with self._news:
                    if self._generation == seen and not self._closing.is_set():
                        self._news.wait(_POLL_SECONDS)

    def _step(self, stages: Sequence[str], model: bool) -> bool:
        if model and not self._runtime_is_ready():
            return False
        claim = self.queue.claim(stages)
        if claim is None:
            return False
        self._run(claim)
        return True

    def _should_stop(self, claim: Claim) -> bool:
        return self._closing.is_set() or self.queue.state(claim.job_id) != RUNNING

    def _run(self, claim: Claim) -> None:
        stage = self._stages[claim.stage]
        following = self._order[self._order.index(claim.stage) + 1:]
        context = StageContext(
            claim.job_id, claim.company_id, claim.attempt, claim.last_attempt, claim.options, lambda: self._should_stop(claim))
        started = time.monotonic()

        def seconds() -> float:
            return time.monotonic() - started

        try:
            outcome = stage.run(context)
            self.queue.finish(claim, following[0] if following else None, seconds(), outcome)
        except (DiscoveryInterrupted, AIInterrupted):
            self._give_back(lambda: self.queue.release(claim, seconds()))
        except PermanentFailure as exc:
            self._give_back(lambda: self.queue.fail(claim, str(exc), seconds(), retry=False))
        except Exception as exc:
            if stage.uses_model and isinstance(exc, _RUNTIME_ERRORS) and not (health := self._ask_runtime()).ok:
                self._runtime_ok, self._next_check = False, time.monotonic() + self._check_seconds
                self._give_back(lambda: self.queue.release(claim, seconds(), blocked=health.detail))
            else:
                if not isinstance(exc, TemporaryFailure) and not self._closing.is_set():
                    logger.exception("Stage %s failed for company %s", claim.stage, claim.company_id)
                error = str(exc) if isinstance(exc, TemporaryFailure) else f"{type(exc).__name__}: {exc}"
                self._give_back(lambda: self.queue.fail(claim, error, seconds()))
        finally:
            self.wake()

    def _give_back(self, action: Callable[[], None]) -> None:
        """Until this succeeds the company counts as being worked on, and the job could neither pause nor end."""
        while True:
            try:
                return action()
            except sqlite3.Error:
                if self._closing.is_set():
                    return  # the next start returns it
                logger.exception("Could not update the research queue; trying again")
                self._closing.wait(_ERROR_PAUSE_SECONDS)

    def _ask_runtime(self) -> ProviderHealth:
        """Always with a reason if it is not ready, and never an exception: the company would stay "working"."""
        try:
            health = self._health()
        except Exception as exc:
            return ProviderHealth(HealthStatus.UNAVAILABLE, detail=f"{type(exc).__name__}: {exc}")
        return health if health.ok or health.detail else replace(health, detail="AI runtime unavailable")

    def _runtime_is_ready(self) -> bool:
        """Companies wait as "blocked" while the AI runtime is away. It is asked again every minute, and only if needed."""
        if self._runtime_ok:
            return True
        if not self.queue.has_work(self._model_stages):
            return False
        if time.monotonic() >= self._next_check:
            health = self._ask_runtime()
            if health.ok:
                self.queue.unblock(self._model_stages)
                self._runtime_ok = True
                return True
            self._next_check = time.monotonic() + self._check_seconds
            self._blocked_because = health.detail
        self.queue.block(self._model_stages, self._blocked_because)
        return False
