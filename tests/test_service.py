"""Service scheduler wiring."""

import pytest

from job_hunt import service


def test_build_scheduler_defaults_include_apify_and_scan():
    scheduler = service.build_scheduler({"service": {}})
    jobs = {job.id: job for job in scheduler.get_jobs()}

    assert set(jobs) == {"apify_scan_10h", "careers_scan_3h"}
    assert jobs["apify_scan_10h"].args[0].action == "apify_scan"
    assert jobs["careers_scan_3h"].args[0].action == "scan"


def test_build_scheduler_uses_cron_tasks():
    cfg = {
        "service": {
            "timezone": "UTC",
            "schedules": [
                {"name": "apify_10h", "action": "apify_scan", "cron": "0 */10 * * *"},
                {"name": "morning_scan", "action": "scan", "cron": "30 2 * * *"},
                {"name": "midday_export", "action": "export", "cron": "0 12 * * *",
                 "args": {"min_score": 70, "days": 7}},
            ],
        }
    }

    scheduler = service.build_scheduler(cfg)
    jobs = {job.id: job for job in scheduler.get_jobs()}

    assert set(jobs) == {"apify_10h", "morning_scan", "midday_export"}
    assert jobs["apify_10h"].args[0].action == "apify_scan"
    assert jobs["midday_export"].args[0].action == "export"
    assert jobs["midday_export"].args[0].args == {"min_score": 70, "days": 7}


def test_jobspy_schedule_only_when_explicitly_configured():
    scheduler = service.build_scheduler({"service": {"schedules": [{"name": "jobspy", "action": "jobspy_scan", "cron": "0 3 * * *"}]}})
    assert scheduler.get_job("jobspy").args[0].action == "jobspy_scan"
    assert not any(job.args[0].action == "jobspy_scan" for job in service.build_scheduler({"service": {}}).get_jobs())


def test_scheduled_failed_scan_is_reported_as_error():
    with pytest.raises(RuntimeError, match="scan errors"):
        service._run_with_lock("careers", lambda: False)
    assert service._RUN_LOCK.acquire(blocking=False)
    service._RUN_LOCK.release()


@pytest.mark.parametrize(("action", "target"), [
    ("jobspy_scan", "job_hunt.jobspy_discovery.run_jobspy_scan"),
    ("public_feeds_scan", "job_hunt.public_feed_scan.run_public_feeds"),
    ("openings_scan", "job_hunt.openings_discovery.run_openings_scan"),
])
def test_opt_in_schedule_dispatches_and_reports_failure(monkeypatch, action, target):
    calls = []
    monkeypatch.setattr(service, "load_config", lambda **kwargs: {"loaded": True})
    monkeypatch.setattr(target, lambda config: calls.append(config) or False)
    task = service.ScheduledTask(name="test", action=action, cron="0 3 * * *")
    with pytest.raises(RuntimeError, match="scan errors"):
        service._execute(task)
    assert calls == [{"loaded": True}]
