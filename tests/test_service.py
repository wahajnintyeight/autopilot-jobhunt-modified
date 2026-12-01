"""Service scheduler wiring."""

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


def test_waiting_job_runs_when_other_scan_releases_lock():
    import threading
    ran = threading.Event()
    service._RUN_LOCK.acquire()
    worker = threading.Thread(target=service._run_with_lock, args=("jobspy", ran.set), kwargs={"wait_seconds": 1})
    try:
        worker.start()
        assert not ran.wait(0.05)
    finally:
        service._RUN_LOCK.release()
    worker.join(timeout=2)
    assert ran.is_set()


def test_jobspy_action_waits_and_reports_failures(monkeypatch):
    from job_hunt import discovery_scan
    import pytest
    monkeypatch.setattr(service, "load_config", lambda: {})
    monkeypatch.setattr(discovery_scan, "run_jobspy_scan", lambda config: {"errors": ["failed"], "sources": []})
    captured = []
    def run(name, fn, *, wait_seconds=0):
        captured.append(wait_seconds)
        fn()
    monkeypatch.setattr(service, "_run_with_lock", run)
    with pytest.raises(RuntimeError):
        service._execute(service.ScheduledTask("jobspy", "jobspy_scan", "0 1 * * *"))
    assert captured == [21600]


def test_service_records_exact_loaded_schedule(monkeypatch):
    from types import SimpleNamespace
    task = service.ScheduledTask('careers_daily', 'scan', '15 5 * * *')
    saved = []
    scheduler = SimpleNamespace(timezone='Asia/Karachi', start=lambda: None,
                                get_jobs=lambda: [SimpleNamespace(args=[task])],
                                shutdown=lambda wait: None)
    monkeypatch.setattr(service, 'load_config', lambda: {})
    monkeypatch.setattr(service, 'build_scheduler', lambda config: scheduler)
    monkeypatch.setattr(service, '_atomic_json', lambda path, data: saved.append(data))
    monkeypatch.setattr(service.time, 'sleep', lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    service.run_service()
    assert saved[0]['pid'] > 0
    assert saved[0]['timezone'] == 'Asia/Karachi'
    assert saved[0]['tasks'] == [{'name': 'careers_daily', 'action': 'scan', 'cron': '15 5 * * *'}]


def test_scheduler_reports_incomplete_careers_scan(monkeypatch):
    import pytest
    monkeypatch.setattr(service, 'load_config', lambda: {})
    monkeypatch.setattr(service, 'load_companies', lambda: [])
    monkeypatch.setattr(service, 'run_scan', lambda config, companies: False)
    with pytest.raises(RuntimeError, match='incomplete'):
        service._scan_task()


def test_interval_schedule_repeats_every_ten_hours():
    from datetime import datetime, timezone
    cfg = {'service': {'timezone': 'Asia/Karachi', 'schedules': [
        {'name': 'apify', 'action': 'apify_scan', 'interval_hours': 10}]}}
    job = service.build_scheduler(cfg).get_jobs()[0]
    first = job.trigger.get_next_fire_time(None, datetime(2026, 11, 30, tzinfo=timezone.utc))
    second = job.trigger.get_next_fire_time(first, first)
    assert (second - first).total_seconds() == 10 * 3600
