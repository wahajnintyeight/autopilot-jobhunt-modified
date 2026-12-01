from job_hunt.ui_server import _history_analytics, _job_for_ui


def test_history_counts_jobspy_separately():
    result = _history_analytics([{"source": "jobspy_indeed"}, {"source": "jobspy_linkedin"},
                                 {"source": "apify_linkedin"}, {"source": "careers"},
                                 {"source": "other_feed"}])
    assert result["sources"] == {"jobspy": 2, "linkedin": 1, "careers": 1, "other": 1}


def test_job_details_preserve_evidence_without_inference():
    job = _job_for_ui({"location": "Remote", "sponsorship_evidence": "Sponsorship offered"})
    assert job["sponsorship_evidence"] == "Sponsorship offered"
    assert job["remote_eligibility_evidence"] == ""
    assert job["employer_region_evidence"] == ""


def test_scheduler_status_reports_only_matching_running_process(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from job_hunt import ui_server
    monkeypatch.setattr(ui_server, 'STATE_DIR', tmp_path)
    data = {'pid': 123, 'timezone': 'Asia/Karachi', 'tasks': [{'name': 'daily', 'action': 'scan', 'cron': '15 5 * * *'}]}
    (tmp_path / 'scheduler_runtime.json').write_text(json.dumps(data))
    monkeypatch.setattr(ui_server.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout='123\n'))
    config = {'service': {'timezone': 'Asia/Karachi', 'schedules': data['tasks']}}
    assert ui_server._scheduler_runtime_status(config, 'active')['status'] == 'loaded'
    config['service']['schedules'] = [{'name': 'daily', 'action': 'scan', 'cron': '0 */3 * * *'}]
    assert ui_server._scheduler_runtime_status(config, 'active')['status'] == 'pending_reload'
    assert ui_server._scheduler_runtime_status(config, 'inactive')['status'] == 'not_confirmed'
    monkeypatch.setattr(ui_server.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout='999\n'))
    assert ui_server._scheduler_runtime_status(config, 'active')['status'] == 'not_confirmed'
