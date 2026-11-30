import json

import pytest

from job_hunt import public_feed_scan, scanner


def test_public_feed_scan_partial_failure_and_retry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "startup_jobs", "source_url": "https://startup.jobs/role", "apply_url": "https://startup.jobs/role", "url": "https://startup.jobs/role", "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "region": "Unknown", "content": "Build APIs"}
    failed = {"value": True}
    def fetch(source, **kwargs):
        if source == "himalayas" and failed["value"]:
            raise RuntimeError("blocked")
        return [job.copy()]
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", fetch)
    monkeypatch.setattr(public_feed_scan, "verify_himalayas", lambda job: True)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**j, "score": 90} for j in jobs])
    sent = []
    monkeypatch.setattr(scanner, "send_telegram", lambda token, chat, msg: sent.append(msg) or True)
    cfg = {"public_feeds": {"enabled": True, "sources": ["startup_jobs", "himalayas"]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    public_feed_scan.run_public_feeds(cfg)
    statuses = json.loads((tmp_path / "state/source_status.json").read_text())
    statuses = [item for item in statuses if item["source"] not in {"scoring", "pending"}]
    assert [item["status"] for item in statuses] == ["success", "failed"]
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 1
    assert any("startup_jobs" in message and "startup.jobs/role" in message for message in sent)
    assert not any("No new matches" in message for message in sent)
    failed["value"] = False
    public_feed_scan.run_public_feeds(cfg)
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 1
    assert all(item["status"] == "success" for item in json.loads((tmp_path / "state/source_status.json").read_text()))


def test_complete_duplicate_replaces_incomplete_feed_result(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "startup_jobs", "url": "https://startup.jobs/role", "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "content": ""}
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", lambda source, **kwargs: [job.copy(), {**job, "content": "Build APIs"}])
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**item, "score": 90} for item in jobs])
    cfg = {"public_feeds": {"enabled": True, "sources": ["startup_jobs"]}, "candidate": {"resume_path": "resume.md"}}
    assert public_feed_scan.run_public_feeds(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["content"] == "Build APIs" and history[0]["score"] == 90


def test_remote_ok_unavailable_then_retry_preserves_attribution(tmp_path, monkeypatch):
    import csv

    import requests

    from job_hunt import main
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "Remote OK", "source_url": "https://remoteok.com/remote-jobs/role", "apply_url": "https://remoteok.com/remote-jobs/role", "url": "https://remoteok.com/remote-jobs/role", "title": "Backend Engineer", "company": "Acme", "location": "Europe", "content": "Build APIs"}
    offline = {"value": True}
    def fetch(source, **kwargs):
        if offline["value"]:
            raise requests.ConnectionError("DNS unavailable")
        return [job.copy()]
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", fetch)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**item, "score": 90} for item in jobs])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, message: messages.append(message) or True)
    cfg = {"public_feeds": {"enabled": True, "sources": ["remote_ok"]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    assert not public_feed_scan.run_public_feeds(cfg)
    assert any(item["status"] == "unavailable" for item in json.loads((tmp_path / "state/source_status.json").read_text()))
    assert not any("No new matches" in message for message in messages)
    offline["value"] = False
    assert public_feed_scan.run_public_feeds(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["source"] == "Remote OK"
    assert any("Remote OK" in message and job["url"] in message for message in messages)
    main.export_jobs()
    for path in (tmp_path / "output").glob("*.csv"):
        with path.open(encoding="utf-8", newline="") as handle:
            row = next(csv.DictReader(handle))
        assert row["Source"] == "Remote OK" and row["Source URL"] == job["url"]


def test_stale_himalayas_result_does_not_claim_no_matches(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "himalayas", "source_url": "https://himalayas.app/companies/acme/jobs/role", "apply_url": "https://himalayas.app/apply/1", "url": "https://himalayas.app/companies/acme/jobs/role", "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "region": "Unknown", "expiry_date": (datetime.now(UTC) + timedelta(days=1)).timestamp(), "content": "Build APIs"}
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", lambda source, **kwargs: [job.copy()])
    def verify(item):
        item["verified_open_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        return True
    monkeypatch.setattr(public_feed_scan, "verify_himalayas", verify)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**jobs[0], "score": 90}])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, message: messages.append(message) or True)
    cfg = {"public_feeds": {"enabled": True, "sources": ["himalayas"]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    public_feed_scan.run_public_feeds(cfg)
    assert any("availability check" in message for message in messages)
    assert not any("No new matches" in message for message in messages)


def test_saved_feed_job_retries_after_it_leaves_feed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "startup_jobs", "source_url": "https://startup.jobs/role", "url": "https://startup.jobs/role", "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "content": "Build APIs"}
    gone = {"value": False}
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", lambda source, **kwargs: [] if gone["value"] else [job.copy()])
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("quota")))
    cfg = {"public_feeds": {"enabled": True, "sources": ["startup_jobs"]}, "candidate": {"resume_path": "resume.md"}}
    public_feed_scan.run_public_feeds(cfg)
    gone["value"] = True
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    public_feed_scan.run_public_feeds(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90


@pytest.mark.parametrize("new_description", ["", "Updated APIs"])
def test_feed_retry_uses_saved_description_for_thinner_result(tmp_path, monkeypatch, new_description):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "startup_jobs", "url": "https://startup.jobs/role?utm_source=old", "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "content": "Build APIs"}
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", lambda source, **kwargs: [job.copy()])
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("quota")))
    cfg = {"public_feeds": {"enabled": True, "sources": ["startup_jobs"]}, "candidate": {"resume_path": "resume.md"}}
    assert not public_feed_scan.run_public_feeds(cfg)
    job.update(url="https://startup.jobs/role?utm_source=new", content=new_description)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    assert public_feed_scan.run_public_feeds(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["content"] == (new_description or "Build APIs") and history[0]["score"] == 90


def test_feed_job_without_description_is_retained_without_no_match_notice(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"source": "startup_jobs", "url": "https://startup.jobs/role", "title": "Backend Engineer", "company": "Acme", "location": "Unknown"}
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", lambda source, **kwargs: [job.copy()])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, message: messages.append(message) or True)
    cfg = {"public_feeds": {"enabled": True, "sources": ["startup_jobs"]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    public_feed_scan.run_public_feeds(cfg)
    assert job["url"] not in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["url"] == job["url"]
    assert not any("No new matches" in message for message in messages)


def test_partial_malformed_feed_preserves_valid_job(tmp_path, monkeypatch):
    import requests
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    class Response:
        content = b'<rss><channel><item><title>Backend Engineer at Acme</title><link>https://startup.jobs/role</link><description>Build APIs</description></item><item><title>Missing link</title></item></channel></rss>'
        def raise_for_status(self): pass
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: Response())
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"public_feeds": {"enabled": True, "sources": ["startup_jobs"]}, "candidate": {"resume_path": "resume.md"}}
    assert public_feed_scan.run_public_feeds(cfg) is False
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    outcome = next(item for item in json.loads((tmp_path / "state/source_status.json").read_text()) if item["source"] == "startup_jobs")
    assert outcome["status"] == "uncertain"


def test_himalayas_cursor_advances_after_saved_page_and_resets_at_end(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from job_hunt.public_feeds import FeedPageIncomplete
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    expiry = (datetime.now(UTC) + timedelta(days=1)).timestamp()
    def job(number):
        url = f"https://himalayas.app/companies/acme/jobs/{number}"
        return {"source": "himalayas", "url": url, "source_url": url, "apply_url": url, "expiry_date": expiry, "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "content": "Build APIs"}
    cursors = []
    def fetch(source, cursor=None):
        cursors.append(cursor)
        if cursor is None:
            raise FeedPageIncomplete([job(1)], "next-page")
        return [job(2)]
    def verify(item):
        item["verified_open_at"] = datetime.now(UTC).isoformat()
        return True
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", fetch)
    monkeypatch.setattr(public_feed_scan, "verify_himalayas", verify)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**j, "score": 90} for j in jobs])
    cfg = {"public_feeds": {"enabled": True, "sources": ["himalayas"]}, "candidate": {"resume_path": "resume.md"}}
    assert public_feed_scan.run_public_feeds(cfg) is False
    assert json.loads((tmp_path / "state/feed_cursors.json").read_text())["himalayas"] == "next-page"
    assert public_feed_scan.run_public_feeds(cfg) is True
    assert cursors == [None, None, "next-page"]
    assert json.loads((tmp_path / "state/feed_cursors.json").read_text())["himalayas"] is None
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 2


def test_himalayas_cursor_does_not_advance_if_results_cannot_be_saved(tmp_path, monkeypatch):
    from job_hunt.public_feeds import FeedPageIncomplete
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", lambda source, **kwargs: (_ for _ in ()).throw(FeedPageIncomplete([], "next-page")))
    monkeypatch.setattr(public_feed_scan, "save_results", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    cfg = {"public_feeds": {"enabled": True, "sources": ["himalayas"]}, "candidate": {"resume_path": "resume.md"}}
    import pytest
    with pytest.raises(OSError, match="disk full"):
        public_feed_scan.run_public_feeds(cfg)
    assert not (tmp_path / "state/feed_cursors.json").exists()


def test_failed_himalayas_continuation_preserves_fresh_jobs_and_cursor(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from job_hunt.public_feeds import FeedPageIncomplete
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    (tmp_path / "state").mkdir()
    cursor_file = tmp_path / "state/feed_cursors.json"
    cursor_file.write_text(json.dumps({"himalayas": "older"}))
    url = "https://himalayas.app/companies/acme/jobs/1"
    job = {"source": "himalayas", "url": url, "source_url": url, "apply_url": url, "expiry_date": (datetime.now(UTC) + timedelta(days=1)).timestamp(), "title": "Backend Engineer", "company": "Acme", "location": "Unknown", "content": "Build APIs"}
    def fetch(source, cursor=None):
        if cursor:
            raise RuntimeError("continuation unavailable")
        raise FeedPageIncomplete([job.copy()], "next")
    def verify(item):
        item["verified_open_at"] = datetime.now(UTC).isoformat()
        return True
    monkeypatch.setattr(public_feed_scan, "fetch_public_feed", fetch)
    monkeypatch.setattr(public_feed_scan, "verify_himalayas", verify)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**jobs[0], "score": 90}])
    cfg = {"public_feeds": {"enabled": True, "sources": ["himalayas"]}, "candidate": {"resume_path": "resume.md"}}
    assert public_feed_scan.run_public_feeds(cfg) is False
    assert json.loads(cursor_file.read_text())["himalayas"] == "older"
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
