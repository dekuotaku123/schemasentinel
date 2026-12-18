"""Bounded background execution with persisted job state.

* a fixed worker pool (`job_workers`) and a bounded number of queued/running jobs (`job_queue_max`)
* at most one active job per analysis
* job state lives in the `jobs` table; jobs left QUEUED/RUNNING by a previous process are marked FAILED at startup
* a job past `job_timeout_seconds` is reported as `overdue`; hard limits come from the components themselves (sandbox statement
  watchdog, LLM timeout, git timeout) because Python threads cannot be killed safely
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.errors import ApiError, conflict
from app.core.settings import Settings
from app.models import Analysis, Job
from app.models.base import utcnow

log = logging.getLogger("schemasentinel.jobs")
ACTIVE = ("QUEUED", "RUNNING")
JobFn = Callable[[Session, Analysis, Job], dict]


class JobManager:
    def __init__(self, settings: Settings, session_factory):
        self.settings = settings
        self.sf = session_factory
        self.pool = ThreadPoolExecutor(max_workers=settings.job_workers, thread_name_prefix="ss-job")

    def reap_orphans(self) -> int:
        with self.sf() as db:
            n = db.execute(update(Job).where(Job.status.in_(ACTIVE)).values(status="FAILED", finished_at=utcnow(),
                                                                          error="interrupted by a server restart")).rowcount
            db.commit()
            return n or 0

    def submit(self, db: Session, analysis: Analysis, kind: str, params: dict, fn: JobFn) -> Job:
        total = db.scalar(select(func.count()).select_from(Job).where(Job.status.in_(ACTIVE))) or 0
        if total >= self.settings.job_queue_max:
            raise ApiError(429, "queue_full", "too many analysis jobs are queued or running; try again shortly")
        busy = db.scalar(select(Job).where(Job.analysis_id == analysis.id, Job.status.in_(ACTIVE)))
        if busy is not None:
            raise conflict(f"a {busy.kind} job is already {busy.status.lower()} for this analysis", "job_in_progress")
        job = Job(analysis_id=analysis.id, kind=kind, status="QUEUED", params=params)
        db.add(job)
        db.commit()
        self.pool.submit(self._work, job.id, fn)
        return job

    def _work(self, job_id: uuid.UUID, fn: JobFn) -> None:
        with self.sf() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "QUEUED":
                return
            job.status, job.started_at = "RUNNING", utcnow()
            db.commit()
            try:
                analysis = db.get(Analysis, job.analysis_id)
                if analysis is None:
                    raise ApiError(404, "not_found", "analysis was deleted")
                result = fn(db, analysis, job)
                db.refresh(job)
                job.status, job.result = "SUCCEEDED", result
            except ApiError as ex:
                db.rollback()
                job = db.get(Job, job_id)
                job.status, job.error = "FAILED", ex.message[:1000]
            except Exception:
                db.rollback()
                log.exception("job %s failed", job_id)
                job = db.get(Job, job_id)
                job.status, job.error = "FAILED", "the analysis failed because of an internal error (see server log)"
            job.finished_at = utcnow()
            if job.status == "FAILED":
                analysis = db.get(Analysis, job.analysis_id)
                if analysis is not None:
                    analysis.error = job.error
            db.commit()

    def overdue(self, job: Job) -> bool:
        return job.status in ACTIVE and (job.started_at or job.created_at) + timedelta(seconds=self.settings.job_timeout_seconds) < utcnow()

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
