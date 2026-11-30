from datetime import UTC, datetime, timedelta

import pytest
import requests

from job_hunt.public_feeds import fetch_public_feed, himalayas_jobs, remote_ok_jobs, startup_jobs


def test_himalayas_normalizes_attribution_apply_and_evidence():
    expiry = (datetime.now(UTC) + timedelta(days=1)).timestamp()
    item = {"guid": "https://himalayas.app/companies/acme/jobs/role", "applicationLink": "https://himalayas.app/apply/1", "title": "Backend Engineer", "companyName": "Acme", "locationRestrictions": ["Germany"], "expiryDate": expiry}
    job = himalayas_jobs({"jobs": [item]})[0]
    assert job["source_url"] == item["guid"] and job["apply_url"] == item["applicationLink"]
    assert job["location_evidence"] == ["Germany"] and job["region"] == "Unknown"
    assert himalayas_jobs({"jobs": [{**item, "expiryDate": 1}]}) == []
    with pytest.raises(RuntimeError):
        himalayas_jobs({"jobs": [{**item, "applicationLink": ""}]})


def test_himalayas_malformed_eligibility_is_unknown_and_uncertain():
    from job_hunt.scanner_filters import DiscoveryError
    expiry = (datetime.now(UTC) + timedelta(days=1)).timestamp()
    item = {"guid": "https://himalayas.app/companies/acme/jobs/role", "applicationLink": "https://himalayas.app/apply/1", "title": "Engineer", "expiryDate": expiry, "locationRestrictions": "Germany", "timezoneRestrictions": [None]}
    with pytest.raises(DiscoveryError) as caught:
        himalayas_jobs({"jobs": [item]})
    job = caught.value.jobs[0]
    assert job["location_evidence"] == [] and job["timezone_evidence"] == []
    assert job["location"] == "Not specified" and job["region"] == "Unknown"


def test_himalayas_numeric_timezones_remain_evidence():
    expiry = (datetime.now(UTC) + timedelta(days=1)).timestamp()
    item = {"guid": "https://himalayas.app/companies/acme/jobs/role", "applicationLink": "https://himalayas.app/apply/1", "title": "Engineer", "expiryDate": expiry, "timezoneRestrictions": [-8, 5.5, 14]}
    job = himalayas_jobs({"jobs": [item]})[0]
    assert job["timezone_evidence"] == ["UTC offset -8 hours", "UTC offset +5.5 hours", "UTC offset +14 hours"]


def test_startup_rss_normalization_and_invalid_feed():
    xml = b'<rss><channel><item><title>Backend Engineer at Acme</title><link>https://startup.jobs/role</link><description>Build APIs</description></item></channel></rss>'
    job = startup_jobs(xml)[0]
    assert job["company"] == "Acme" and job["source_url"] == "https://startup.jobs/role"
    assert job["region"] == "Unknown"
    with pytest.raises(ValueError):
        startup_jobs(b'<html><body>Access denied</body></html>')


def test_remote_ok_normalization_attribution_and_partial_failure():
    from job_hunt.scanner_filters import DiscoveryError
    item = {"url": "https://remoteok.com/remote-jobs/example", "position": "Backend Engineer", "company": "Acme", "location": "Europe", "description": "<p>Build &amp; run APIs</p>"}
    jobs = remote_ok_jobs([{"legal": "Credit Remote OK"}, item])
    assert jobs[0]["source"] == "Remote OK" and jobs[0]["source_url"] == item["url"]
    assert jobs[0]["apply_url"] == item["url"] and jobs[0]["region"] == "Unknown"
    assert "Build & run APIs" in jobs[0]["content"]
    with pytest.raises(DiscoveryError) as caught:
        remote_ok_jobs([{"legal": "Credit Remote OK"}, item, {"url": "https://evil.example/job", "position": "Engineer"}])
    assert len(caught.value.jobs) == 1
    with pytest.raises(ValueError):
        remote_ok_jobs({"error": "blocked"})


def test_feed_http_failure_is_not_empty(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: (_ for _ in ()).throw(requests.Timeout("blocked")))
    with pytest.raises(requests.Timeout):
        fetch_public_feed("himalayas")


def test_himalayas_verification_and_expiry_gate(monkeypatch):
    from job_hunt.public_feeds import displayable, verify_himalayas
    job = {"source": "himalayas", "source_url": "https://himalayas.app/companies/acme/jobs/role", "expiry_date": (datetime.now(UTC) + timedelta(days=1)).timestamp()}
    class Response:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"job": {"title": "Role"}}
    monkeypatch.setattr(requests, "get", lambda url, timeout: Response())
    assert not displayable(job)
    assert verify_himalayas(job) and displayable(job)
    job["verified_open_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert not displayable(job)
    job["source_url"] = "https://evil.example/companies/acme/jobs/role"
    with pytest.raises(ValueError):
        verify_himalayas(job)


def test_expired_himalayas_purged_without_changing_other_jobs_or_csv(tmp_path, monkeypatch):
    import json

    from job_hunt import scanner
    from job_hunt.scanner_storage import purge_himalayas
    monkeypatch.chdir(tmp_path)
    scanner.LAST_SCAN_FILE.parent.mkdir()
    expired = {"url": "https://himalayas.app/companies/acme/jobs/old", "source": "himalayas", "expiry_date": 1}
    other = {"url": "https://example.com/jobs/1", "source": "careers", "company": "Acme"}
    for path in (scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE):
        path.write_text(json.dumps([expired, other]))
    candidate_file = scanner.LAST_SCAN_FILE.parent / "company_candidates.json"
    candidate_file.write_text(json.dumps({"acme": {"name": "Acme", "listings": [{"url": expired["url"], "source": "himalayas"}, {"url": other["url"], "source": "careers"}]}}))
    old_export = tmp_path / "old.csv"
    old_export.write_text("user export")
    purge_himalayas(scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE)
    assert json.loads(scanner.LAST_SCAN_FILE.read_text()) == [other]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text()) == [other]
    assert json.loads(candidate_file.read_text())["acme"]["listings"] == [{"url": other["url"], "source": "careers"}]
    assert old_export.read_text() == "user export"


def test_new_csv_does_not_persist_himalayas_listing(tmp_path, monkeypatch):
    from job_hunt import scanner
    monkeypatch.chdir(tmp_path)
    job = {"source": "himalayas", "url": "https://himalayas.app/jobs/1", "title": "Role", "company": "Acme", "expiry_date": (datetime.now(UTC) + timedelta(days=1)).timestamp(), "verified_open_at": datetime.now(UTC).isoformat()}
    path = scanner._export_to_csv([job], "test")
    assert "Acme" not in path.read_text()


def test_purge_validates_all_files_before_updating(tmp_path):
    import json

    from job_hunt.scanner_storage import purge_himalayas
    last = tmp_path / "last_scan.json"
    history = tmp_path / "job_history.json"
    old = [{"url": "https://himalayas.app/jobs/old", "source": "himalayas", "expiry_date": 1}]
    last.write_text(json.dumps(old))
    history.write_text("{invalid")
    with pytest.raises(ValueError):
        purge_himalayas(last, history)
    assert json.loads(last.read_text()) == old


def test_expired_himalayas_result_is_not_reintroduced_during_save(tmp_path):
    import json

    from job_hunt.scanner_storage import save_results
    expired = {"url": "https://himalayas.app/jobs/1", "source": "himalayas", "expiry_date": 1}
    other = {"url": "https://example.com/jobs/1", "source": "careers"}
    last, history = tmp_path / "last.json", tmp_path / "history.json"
    saved = save_results(last, history, [expired, other], False)
    assert saved == [other]
    assert json.loads(history.read_text()) == [other]


def test_himalayas_additional_pages_are_reported_as_uncertain(monkeypatch):
    from job_hunt.scanner_filters import DiscoveryError
    expiry = (datetime.now(UTC) + timedelta(days=1)).timestamp()
    item = {"guid": "https://himalayas.app/companies/acme/jobs/role", "applicationLink": "https://himalayas.app/apply/1", "title": "Backend Engineer", "companyName": "Acme", "expiryDate": expiry}
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"jobs": [item], "nextCursor": "more"}
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: Response())
    with pytest.raises(DiscoveryError, match="Additional") as exc:
        fetch_public_feed("himalayas")
    assert len(exc.value.jobs) == 1


def test_himalayas_honors_short_retry_after(monkeypatch):
    from job_hunt.public_feeds import verify_himalayas
    class Response:
        def __init__(self, status):
            self.status_code = status
            self.headers = {"Retry-After": "2"}
        def raise_for_status(self): pass
        def json(self): return {"job": {"title": "Role"}}
    responses = iter([Response(429), Response(200)])
    delays = []
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr("job_hunt.public_feeds.time.sleep", lambda seconds: delays.append(seconds))
    job = {"source_url": "https://himalayas.app/companies/acme/jobs/role"}
    assert verify_himalayas(job) and delays == [2]
