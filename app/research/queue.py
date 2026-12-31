"""The durable queue of research jobs: every state is in the research database, none in memory.

A job holds one row per company with the stage it is at. All changes run through the one connection of the store, and
the result of a stage is saved in the transaction that moves the company on. Stopping the process at any moment
therefore loses at most the stages in progress.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median, quantiles

from app.core.errors import ConflictError, NotFoundError
from app.db.base import utc_now
from app.research.store import ResearchStore, iso

STAGES = ("plan", "fetch", "search", "extract", "resolve", "score")
DONE_STAGE = "done"

QUEUED, RUNNING, PAUSING, PAUSED, CANCELLED, FINISHED = "queued", "running", "pausing", "paused", "cancelled", "finished"
SEARCHING = "searching"  # the companies of a city are still being looked for, so the job has none yet
ACTIVE = (SEARCHING, QUEUED, RUNNING, PAUSING, PAUSED)

WAITING, WORKING, DONE, FAILED, BLOCKED = "waiting", "working", "done", "failed", "blocked"  # and CANCELLED
_OPEN = (WAITING, WORKING, BLOCKED)

RETRY_SECONDS = (30, 120, 600)  # after the first, second and third failure of a stage; the fourth one is final
RESTARTED = "application restarted"
ENOUGH_TIMES = 5  # measured companies per stage before a time is estimated
_RECENT_TIMES = 200


@dataclass(frozen=True)
class Claim:
    """One company at one stage, given to one worker."""

    job_id: int
    company_id: int
    stage: str
    attempt: int
    last_attempt: bool
    options: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class StageOutcome:
    """What a stage leaves behind. `save` runs in the transaction that finishes the stage, so both happen or neither."""

    result: Mapping[str, object] = field(default_factory=dict)
    save: Callable[[sqlite3.Connection], None] | None = None


def _marks(values: Sequence[object]) -> str:
    return ",".join("?" * len(values))


class JobQueue:
    def __init__(self, store: ResearchStore, *, retry_seconds: Sequence[float] = RETRY_SECONDS, now: Callable[[], datetime] = utc_now) -> None:
        self._store = store
        self._retry_seconds = tuple(retry_seconds)
        self._now = now

    # --------------------------------------------------------------------- jobs
    def active(self) -> sqlite3.Row | None:
        rows = self._store.query(f"SELECT * FROM jobs WHERE state IN ({_marks(ACTIVE)})", ACTIVE)
        return rows[0] if rows else None

    def state(self, job_id: int) -> str | None:
        rows = self._store.query("SELECT state FROM jobs WHERE id = ?", (job_id,))
        return rows[0]["state"] if rows else None

    def create(
        self, companies: Sequence[tuple[int, str, str | None]], first_stage: str, options: Mapping[str, object] | None = None, *, state: str = QUEUED,
    ) -> int:
        """A new job over (id, name, website), worked on in this order. Only one job may be active. With the state
        SEARCHING it gets its companies later, from `fill`."""
        moment = iso(self._now())
        with self._store.transaction() as db:
            self.refuse_second()
            job_id = db.execute(
                "INSERT INTO jobs (state, created_at, options, requested) VALUES (?, ?, ?, ?)",
                (state, moment, json.dumps(dict(options or {})), len(companies)),
            ).lastrowid
            self._add(db, job_id, companies, first_stage, moment)
        return job_id

    def refuse_second(self) -> None:
        if (other := self.active()) is not None:
            raise ConflictError(f"Research job {other['id']} is {other['state']}. Finish or cancel it first", details={"job_id": other["id"]})

    @staticmethod
    def _add(db: sqlite3.Connection, job_id: int, companies: Sequence[tuple[int, str, str | None]], first_stage: str, moment: str) -> None:
        # Only the names for display. A known copy stays: the first stage compares it with the current record.
        db.executemany("INSERT OR IGNORE INTO research_companies VALUES (?, ?, ?, ?)", [(*c, moment) for c in companies])
        db.executemany(
            "INSERT INTO job_companies (job_id, company_id, stage, state, priority) VALUES (?, ?, ?, ?, ?)",
            [(job_id, c[0], first_stage, WAITING, len(companies) - n) for n, c in enumerate(companies)],
        )

    def fill(self, job_id: int, companies: Sequence[tuple[int, str, str | None]], first_stage: str, note: str | None = None) -> bool:
        """Give a searching job its companies. Without any it is finished. False if it is no longer searching."""
        with self._store.transaction() as db:
            if self._job(job_id)["state"] != SEARCHING:
                return False
            moment = iso(self._now())
            self._add(db, job_id, companies, first_stage, moment)
            if note:
                self.set_options(job_id, note=note)
            db.execute("UPDATE jobs SET state = ?, requested = ?, finished_at = ? WHERE id = ?",
                       (QUEUED if companies else FINISHED, len(companies), None if companies else moment, job_id))
        return True

    def options(self, job_id: int) -> dict[str, object]:
        return json.loads(self._job(job_id)["options"])

    def set_options(self, job_id: int, **options: object) -> None:
        with self._store.transaction() as db:
            db.execute("UPDATE jobs SET options = ? WHERE id = ?", (json.dumps(self.options(job_id) | options), job_id))

    def researched(self) -> set[int]:
        """Companies whose pages were read for facts, and those that failed: a person decides whether to try them again."""
        return {r["company_id"] for r in self._store.query(
            "SELECT company_id FROM job_stages WHERE stage = 'extract' AND completed > 0 UNION SELECT company_id FROM job_companies WHERE state = ?", (FAILED,))}

    def last_of(self, company_id: int) -> dict[str, object] | None:
        """The latest job of a company, with the state of the job and of the company in it."""
        rows = self._store.query(
            "SELECT c.job_id, c.stage, c.state, c.last_error, j.state AS job_state, j.finished_at FROM job_companies c JOIN jobs j ON j.id = c.job_id"
            " WHERE c.company_id = ? ORDER BY c.job_id DESC LIMIT 1", (company_id,))
        return dict(rows[0]) if rows else None

    def _job(self, job_id: int) -> sqlite3.Row:
        rows = self._store.query("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not rows:
            raise NotFoundError(f"Research job {job_id} does not exist")
        return rows[0]

    def _active_job(self, job_id: int) -> sqlite3.Row:
        job = self._job(job_id)
        if job["state"] not in ACTIVE:
            raise ConflictError(f"Research job {job_id} is already {job['state']}")
        return job

    def pause(self, job_id: int) -> str:
        with self._store.transaction() as db:
            state = self._active_job(job_id)["state"]
            if state == SEARCHING:
                raise ConflictError(f"Research job {job_id} is still searching for companies. It can be paused once they are known")
            if state in (QUEUED, RUNNING):
                db.execute("UPDATE jobs SET state = ?, reason = NULL WHERE id = ?", (PAUSING, job_id))
                self._settle(db, job_id)
            return self._job(job_id)["state"]

    def resume(self, job_id: int) -> str:
        with self._store.transaction() as db:
            if self._active_job(job_id)["state"] in (PAUSING, PAUSED):
                db.execute(
                    "UPDATE jobs SET state = CASE WHEN requested = 0 THEN ? WHEN started_at IS NULL THEN ? ELSE ? END, reason = NULL WHERE id = ?",
                    (SEARCHING, QUEUED, RUNNING, job_id))
                # The AI runtime may have come back during the pause. If not, its next check blocks them again.
                db.execute("UPDATE job_companies SET state = ?, last_error = NULL WHERE job_id = ? AND state = ?", (WAITING, job_id, BLOCKED))
            return self._job(job_id)["state"]

    def cancel(self, job_id: int) -> str:
        """Ends the job at once. Whatever a worker still delivers for it is dropped; stored results stay."""
        with self._store.transaction() as db:
            if self._job(job_id)["state"] != CANCELLED:
                self._active_job(job_id)
                db.execute(
                    f"UPDATE job_companies SET state = ?, not_before = NULL WHERE job_id = ? AND state IN ({_marks(_OPEN)})", (CANCELLED, job_id, *_OPEN))
                db.execute("UPDATE jobs SET state = ?, finished_at = ?, reason = NULL WHERE id = ?", (CANCELLED, iso(self._now()), job_id))
            return CANCELLED

    def retry(self, job_id: int, company_id: int) -> None:
        """A failed company starts again at the stage that failed, with all its attempts."""
        with self._store.transaction() as db:
            self._active_job(job_id)
            row = db.execute("SELECT state FROM job_companies WHERE job_id = ? AND company_id = ?", (job_id, company_id)).fetchone()
            if row is None:
                raise NotFoundError(f"Company {company_id} is not part of research job {job_id}")
            if row["state"] != FAILED:
                raise ConflictError(f"Company {company_id} is {row['state']}, not failed")
            db.execute(
                "UPDATE job_companies SET state = ?, attempts = 0, not_before = NULL, last_error = NULL WHERE job_id = ? AND company_id = ?",
                (WAITING, job_id, company_id))

    def recover(self) -> int:
        """After a start: nobody is working any more, and nothing continues without the user. Returns the paused jobs."""
        with self._store.transaction() as db:
            db.execute("UPDATE job_companies SET state = ? WHERE state = ?", (WAITING, WORKING))
            stopped = [row["id"] for row in db.execute(
                "SELECT id FROM jobs WHERE state IN (?, ?, ?, ?)", (SEARCHING, QUEUED, RUNNING, PAUSING)).fetchall()]
            for job_id in stopped:
                db.execute("UPDATE jobs SET state = ?, reason = ? WHERE id = ?", (PAUSED, RESTARTED, job_id))
        return len(stopped)

    # --------------------------------------------------------------------- work
    def claim(self, stages: Sequence[str]) -> Claim | None:
        """The next company for one of these stages. Later stages come first, so that companies get finished."""
        with self._store.transaction() as db:
            job = db.execute("SELECT id, options, state FROM jobs WHERE state IN (?, ?)", (QUEUED, RUNNING)).fetchone()
            if job is None:
                return None
            now = self._now()
            # A retry further away than the longest delay means that the clock was set back: it is due.
            limits = iso(now), iso(now + timedelta(seconds=max(self._retry_seconds, default=0) + 1))
            for stage in sorted(stages, key=STAGES.index, reverse=True):
                row = db.execute(
                    "SELECT company_id, attempts FROM job_companies WHERE job_id = ? AND state = ? AND stage = ?"
                    " AND (not_before IS NULL OR not_before <= ? OR not_before > ?) ORDER BY priority DESC, company_id LIMIT 1",
                    (job["id"], WAITING, stage, *limits),
                ).fetchone()
                if row is not None:
                    break
            else:
                return None
            if job["state"] == QUEUED:
                db.execute("UPDATE jobs SET state = ?, started_at = ? WHERE id = ?", (RUNNING, iso(now), job["id"]))
            db.execute("UPDATE job_companies SET state = ?, not_before = NULL WHERE job_id = ? AND company_id = ?", (WORKING, job["id"], row["company_id"]))
            db.execute(
                "INSERT INTO job_stages (job_id, company_id, stage, started) VALUES (?, ?, ?, 1)"
                " ON CONFLICT (job_id, company_id, stage) DO UPDATE SET started = started + 1", (job["id"], row["company_id"], stage))
            return Claim(
                job["id"], row["company_id"], stage, row["attempts"] + 1, row["attempts"] >= len(self._retry_seconds), json.loads(job["options"]))

    def finish(self, claim: Claim, next_stage: str | None, seconds: float, outcome: StageOutcome) -> bool:
        """Save the result and move the company on. False if the job was cancelled meanwhile: then nothing is saved."""
        with self._store.transaction() as db:
            if not self._holds(db, claim):
                return False
            if outcome.save is not None:
                outcome.save(db)
            db.execute(
                "UPDATE job_stages SET completed = completed + 1, seconds = ?, finished_at = ?, result = ? WHERE job_id = ? AND company_id = ? AND stage = ?",
                (round(seconds, 3), iso(self._now()), json.dumps(dict(outcome.result), ensure_ascii=False), claim.job_id, claim.company_id, claim.stage))
            self._put(db, claim, WAITING if next_stage else DONE, seconds, stage=next_stage or DONE_STAGE)
        return True

    def fail(self, claim: Claim, error: str, seconds: float, *, retry: bool = True) -> None:
        with self._store.transaction() as db:
            if not self._holds(db, claim):
                return
            again = retry and not claim.last_attempt
            not_before = iso(self._now() + timedelta(seconds=self._retry_seconds[claim.attempt - 1])) if again else None
            self._put(db, claim, WAITING if again else FAILED, seconds, attempts=claim.attempt, not_before=not_before, error=error)

    def release(self, claim: Claim, seconds: float = 0, *, blocked: str | None = None) -> None:
        """Give an unfinished company back. This does not count as a failed attempt."""
        with self._store.transaction() as db:
            if self._holds(db, claim):
                self._put(db, claim, BLOCKED if blocked else WAITING, seconds, attempts=claim.attempt - 1, error=blocked)

    @staticmethod
    def _holds(db: sqlite3.Connection, claim: Claim) -> bool:
        return db.execute(
            "SELECT 1 FROM job_companies WHERE job_id = ? AND company_id = ? AND stage = ? AND state = ?",
            (claim.job_id, claim.company_id, claim.stage, WORKING)).fetchone() is not None

    def _put(
        self, db: sqlite3.Connection, claim: Claim, state: str, seconds: float, *, stage: str | None = None, attempts: int = 0,
        not_before: str | None = None, error: str | None = None,
    ) -> None:
        db.execute(
            "UPDATE job_companies SET state = ?, stage = ?, attempts = ?, not_before = ?, last_error = ?, seconds = seconds + ?"
            " WHERE job_id = ? AND company_id = ?",
            (state, stage or claim.stage, attempts, not_before, error[:500] if error else None, seconds, claim.job_id, claim.company_id))
        self._settle(db, claim.job_id)

    def _settle(self, db: sqlite3.Connection, job_id: int) -> None:
        """A job without open companies is finished, and one that is pausing is paused once nobody works on it."""
        def any_in(*states: str) -> bool:
            return any(db.execute("SELECT 1 FROM job_companies WHERE job_id = ? AND state = ? LIMIT 1", (job_id, s)).fetchone() for s in states)

        if not any_in(*_OPEN):
            db.execute(f"UPDATE jobs SET state = ?, finished_at = ?, reason = NULL WHERE id = ? AND state IN ({_marks(ACTIVE)})",
                       (FINISHED, iso(self._now()), job_id, *ACTIVE))
        elif not any_in(WORKING):
            db.execute("UPDATE jobs SET state = ? WHERE id = ? AND state = ?", (PAUSED, job_id, PAUSING))

    # ------------------------------------------------------------ the AI runtime
    def has_work(self, stages: Sequence[str]) -> bool:
        """Whether a company of the running job waits or is blocked at one of these stages."""
        return bool(stages) and bool(self._store.query(
            f"SELECT 1 FROM job_companies c JOIN jobs j ON j.id = c.job_id WHERE j.state IN (?, ?) AND c.state IN (?, ?)"
            f" AND c.stage IN ({_marks(stages)}) LIMIT 1", (QUEUED, RUNNING, WAITING, BLOCKED, *stages)))

    def block(self, stages: Sequence[str], reason: str) -> None:
        self._switch(stages, WAITING, BLOCKED, reason)

    def unblock(self, stages: Sequence[str]) -> None:
        self._switch(stages, BLOCKED, WAITING, None)

    def _switch(self, stages: Sequence[str], old: str, new: str, reason: str | None) -> None:
        with self._store.transaction() as db:
            db.execute(
                f"UPDATE job_companies SET state = ?, last_error = ? WHERE state = ? AND stage IN ({_marks(stages)})"
                f" AND job_id IN (SELECT id FROM jobs WHERE state IN (?, ?))", (new, reason, old, *stages, QUEUED, RUNNING))

    # ----------------------------------------------------------------- progress
    def jobs(self, limit: int = 20) -> list[dict[str, object]]:
        rows = self._store.query("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))
        return [self._summary(row) for row in rows]

    def _summary(self, job: sqlite3.Row) -> dict[str, object]:
        counts = {s: 0 for s in (*_OPEN, DONE, FAILED, CANCELLED)}
        counts |= {r["state"]: r["n"] for r in self._store.query(
            "SELECT state, count(*) AS n FROM job_companies WHERE job_id = ? GROUP BY state", (job["id"],))}
        return {k: job[k] for k in ("id", "state", "reason", "created_at", "started_at", "finished_at", "requested")} | {"options": json.loads(job["options"]), "counts": counts}

    def job(self, job_id: int) -> dict[str, object]:
        """One job with its companies in the order of the request, and the results of their finished stages."""
        summary = self._summary(self._job(job_id))
        stages: dict[str, dict[str, int]] = {}
        for r in self._store.query("SELECT stage, state, count(*) AS n FROM job_companies WHERE job_id = ? GROUP BY stage, state", (job_id,)):
            stages.setdefault(r["stage"], {})[r["state"]] = r["n"]
        results: dict[int, dict[str, object]] = {}
        for r in self._store.query("SELECT company_id, stage, result FROM job_stages WHERE job_id = ? AND completed > 0", (job_id,)):
            results.setdefault(r["company_id"], {})[r["stage"]] = json.loads(r["result"])
        companies = [
            {**dict(r), "seconds": round(r["seconds"], 1), "results": results.get(r["company_id"], {})}
            for r in self._store.query(
                "SELECT c.company_id, n.name, c.stage, c.state, c.attempts, c.not_before AS next_attempt_at, c.last_error, c.seconds"
                " FROM job_companies c LEFT JOIN research_companies n USING (company_id) WHERE c.job_id = ? ORDER BY c.priority DESC", (job_id,))
        ]
        return summary | {"stages": stages, "companies": companies, "failures": [c for c in companies if c["state"] == FAILED]}

    def remaining_seconds(self, job_id: int, lanes: Mapping[str, int]) -> dict[str, int] | None:
        """The time for what is open in a job, or None while a stage was measured too rarely."""
        ahead: dict[str, int] = {}
        for r in self._store.query(
                "SELECT stage, count(*) AS n FROM job_companies WHERE job_id = ? AND state IN (?, ?, ?) GROUP BY stage", (job_id, *_OPEN)):
            for stage in lanes:
                if r["stage"] in STAGES and STAGES.index(stage) >= STAGES.index(r["stage"]):
                    ahead[stage] = ahead.get(stage, 0) + r["n"]
        return self.estimate(ahead, lanes)

    def estimate(self, ahead: Mapping[str, int], lanes: Mapping[str, int]) -> dict[str, int] | None:
        """A range from measured times for so many companies per stage, or None while one was measured too rarely. `lanes`
        says for every stage how many are worked on side by side. Different kinds of work overlap, so the slower one decides."""
        low: dict[int, float] = {}
        high: dict[int, float] = {}
        for stage, companies in ahead.items():
            times = [r["seconds"] for r in self._store.query(
                "SELECT seconds FROM job_stages WHERE stage = ? AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT ?", (stage, _RECENT_TIMES))]
            if len(times) < ENOUGH_TIMES:
                return None
            width = lanes[stage]
            low[width] = low.get(width, 0) + median(times) * companies / width
            high[width] = high.get(width, 0) + quantiles(times, n=10, method="inclusive")[-1] * companies / width
        return {"low": round(max(low.values(), default=0)), "high": round(max(high.values(), default=0))}
