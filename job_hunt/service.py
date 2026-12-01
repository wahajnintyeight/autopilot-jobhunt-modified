"""Long-running scheduler service for autopilot-jobhunt."""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from job_hunt.log import get_logger
from job_hunt.main import export_jobs, load_companies, load_config
from job_hunt.scanner import _atomic_json, run_apify_scan, run_scan

logger = get_logger("autopilot.service")

_RUN_LOCK = threading.Lock()


@dataclass(frozen=True)
class ScheduledTask:
    name: str
    action: str
    cron: str
    args: dict[str, int] | None = None
    interval_hours: int | None = None


def _default_tasks() -> list[ScheduledTask]:
    return [
        ScheduledTask(name="apify_scan_10h", action="apify_scan", cron="0 */10 * * *"),
        ScheduledTask(name="careers_scan_3h", action="scan", cron="0 */3 * * *"),
    ]


def _load_tasks(config: dict) -> list[ScheduledTask]:
    service_cfg = config.get("service", {})
    raw_tasks = service_cfg.get("schedules") or service_cfg.get("tasks") or []
    tasks: list[ScheduledTask] = []
    for idx, raw in enumerate(raw_tasks, 1):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or f"task_{idx}")
        action = str(raw.get("action") or "scan").lower()
        cron = str(raw.get("cron") or "").strip()
        interval_hours = raw.get("interval_hours")
        if interval_hours is not None and (isinstance(interval_hours, bool) or not isinstance(interval_hours, int) or interval_hours <= 0):
            raise ValueError(f"Invalid interval_hours for {name}")
        if not cron and interval_hours is None:
            continue
        if cron and interval_hours is not None:
            raise ValueError(f"Specify cron or interval_hours for {name}, not both")
        args = raw.get("args") if isinstance(raw.get("args"), dict) else None
        tasks.append(ScheduledTask(name=name, action=action, cron=cron, args=args, interval_hours=interval_hours))
    return tasks or _default_tasks()


def _run_with_lock(name: str, fn: Callable[[], None], *, wait_seconds: float = 0) -> None:
    if wait_seconds:
        logger.info("%s waiting up to %.0f seconds for any active scan", name, wait_seconds)
    acquired = _RUN_LOCK.acquire(timeout=wait_seconds) if wait_seconds else _RUN_LOCK.acquire(blocking=False)
    if not acquired:
        logger.warning("Skip %s: another job is still running", name)
        return
    try:
        logger.info("Starting %s", name)
        fn()
        logger.info("Finished %s", name)
    finally:
        _RUN_LOCK.release()


def _scan_task() -> None:
    config = load_config()
    companies = load_companies()
    if run_scan(config, companies) is False:
        raise RuntimeError("Careers scan incomplete; check scan status and provider limits")


def _apify_scan_task() -> None:
    config = load_config()
    if run_apify_scan(config) is False:
        raise RuntimeError("Apify scan incomplete; check source status")


def _export_task(min_score: int = 0, days: int = 0) -> None:
    export_jobs(min_score=min_score, days=days)


def _execute(task: ScheduledTask) -> None:
    if task.action == "scan":
        _run_with_lock(task.name, _scan_task)
        return
    if task.action == "jobspy_scan":
        from job_hunt.discovery_scan import run_jobspy_scan
        def jobspy_task() -> None:
            result = run_jobspy_scan(load_config())
            if result["errors"] or any(source.get("status") != "returned_results" for source in result["sources"]):
                raise RuntimeError("JobSpy scan had failures or uncertain board responses; inspect discovery source status")
        # One daily discovery run may wait for a slow careers scan rather than
        # being silently skipped. APScheduler's max_instances prevents a queue.
        _run_with_lock(task.name, jobspy_task, wait_seconds=6 * 60 * 60)
        return
    if task.action == "apify_scan":
        _run_with_lock(task.name, _apify_scan_task)
        return
    if task.action == "export":
        args = task.args or {}
        min_score = int(args.get("min_score", 0))
        days = int(args.get("days", 0))
        _run_with_lock(task.name, lambda: _export_task(min_score=min_score, days=days))
        return
    logger.warning("Skip %s: unsupported action %r", task.name, task.action)


def _log_scheduler_event(event) -> None:
    if event.code == EVENT_JOB_EXECUTED:
        logger.info("Job %s completed", event.job_id)
    elif event.code == EVENT_JOB_ERROR:
        logger.error("Job %s failed", event.job_id)
    elif event.code == EVENT_JOB_MISSED:
        logger.warning("Job %s missed its schedule", event.job_id)


def build_scheduler(config: dict | None = None) -> BackgroundScheduler:
    config = config or load_config()
    service_cfg = config.get("service", {})
    timezone_name = service_cfg.get("timezone")
    tz = ZoneInfo(timezone_name) if timezone_name else None
    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_listener(_log_scheduler_event, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED)

    tasks = _load_tasks(config)
    for task in tasks:
        trigger = (IntervalTrigger(hours=task.interval_hours, start_date=datetime(2026, 1, 1, tzinfo=timezone.utc), timezone=tz)
                   if task.interval_hours else CronTrigger.from_crontab(task.cron, timezone=tz))
        scheduler.add_job(
            _execute,
            trigger=trigger,
            args=[task],
            id=task.name,
            name=task.name,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )
        logger.info("Scheduled %s -> %s at %s", task.name, task.action,
                    f"every {task.interval_hours} hours" if task.interval_hours else task.cron)

    return scheduler


def run_service() -> None:
    config = load_config()
    scheduler = build_scheduler(config)
    scheduler.start()
    try:
        _atomic_json(Path("state/scheduler_runtime.json"), {
            "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).isoformat(),
            "timezone": str(scheduler.timezone),
            "tasks": [{"name": job.args[0].name, "action": job.args[0].action,
                       **({"interval_hours": job.args[0].interval_hours} if job.args[0].interval_hours
                          else {"cron": job.args[0].cron})} for job in scheduler.get_jobs()],
        })
    except OSError as exc:
        logger.error("Could not record scheduler runtime status: %s", type(exc).__name__)
    logger.info("Service started with %d job(s)", len(scheduler.get_jobs()))

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Service stopping")
    finally:
        scheduler.shutdown(wait=False)
        logger.info("Service stopped")
