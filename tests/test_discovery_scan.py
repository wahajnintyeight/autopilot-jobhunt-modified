import json

from job_hunt import discovery_scan


def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    (tmp_path / "companies.json").write_text("[]")
    cfg = {"candidate": {"resume_path": "resume.md"}, "jobspy": {"queries": [{"query": "backend", "location": "London", "country": "UK"}]}}
    job = {"url": "https://example.org/jobs/1", "title": "Backend Engineer", "company": "Example", "location": "London"}
    monkeypatch.setattr(discovery_scan, "search_jobspy", lambda *args: {"jobs": [job], "sources": [{"source": "indeed", "status": "returned_results", "count": 1}]})
    return cfg, job


def test_scoring_failure_keeps_lead_and_prior_history(tmp_path, monkeypatch):
    cfg, job = setup(tmp_path, monkeypatch)
    state = tmp_path / "state"
    state.mkdir()
    (state / "job_history.json").write_text(json.dumps([{"url": "old"}]))
    def fail(*args):
        raise RuntimeError("provider failed")
    monkeypatch.setattr(discovery_scan, "score_jobs", fail)
    result = discovery_scan.run_jobspy_scan(cfg)
    assert result["errors"]
    assert json.loads((state / "job_history.json").read_text()) == [{"url": "old"}]
    assert json.loads((state / "discovery.json").read_text())["jobs"][0]["url"] == job["url"]


def test_success_saves_once(tmp_path, monkeypatch):
    cfg, job = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(discovery_scan, "score_jobs", lambda jobs, resume, config: [dict(jobs[0], score=90)])
    assert discovery_scan.run_jobspy_scan(cfg)["matches_saved"] == 1
    assert discovery_scan.run_jobspy_scan(cfg)["matches_saved"] == 0
    assert len(json.loads((tmp_path / "state/job_history.json").read_text())) == 1


def test_saved_lead_retried_when_next_search_is_blocked(tmp_path, monkeypatch):
    cfg, job = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(discovery_scan, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    assert discovery_scan.run_jobspy_scan(cfg)["errors"]
    monkeypatch.setattr(discovery_scan, "search_jobspy", lambda *args: {"jobs": [], "sources": [{"source": "indeed", "status": "empty_or_blocked", "count": 0}]})
    monkeypatch.setattr(discovery_scan, "score_jobs", lambda jobs, resume, config: [dict(jobs[0], score=88)])
    result = discovery_scan.run_jobspy_scan(cfg)
    assert result["matches_saved"] == 1
    assert result["errors"] and result["sources"][0]["status"] == "empty_or_blocked"
    assert json.loads((tmp_path / "state/job_history.json").read_text())[0]["url"] == job["url"]


def test_rejected_leads_not_rescored(tmp_path, monkeypatch):
    cfg, _ = setup(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(discovery_scan, "score_jobs", lambda *args: calls.append(1) or [])
    discovery_scan.run_jobspy_scan(cfg)
    discovery_scan.run_jobspy_scan(cfg)
    assert len(calls) == 1


def test_query_failure_is_recorded_and_does_not_hide_other_success(tmp_path, monkeypatch):
    cfg, _ = setup(tmp_path, monkeypatch)
    cfg["jobspy"]["queries"].append({"query": "php", "location": "UK", "country": "UK"})
    def search(query, *args):
        if query == "php":
            raise RuntimeError("blocked")
        return {"jobs": [], "sources": [{"source": "indeed", "status": "returned_results", "count": 2}]}
    monkeypatch.setattr(discovery_scan, "search_jobspy", search)
    result = discovery_scan.run_jobspy_scan(cfg)
    assert [source["status"] for source in result["sources"]] == ["returned_results", "failed"]
    assert result["errors"]


def test_failed_notification_is_retried(tmp_path, monkeypatch):
    cfg, job = setup(tmp_path, monkeypatch)
    cfg["discord"] = {"webhook_url": "configured"}
    monkeypatch.setattr(discovery_scan, "score_jobs", lambda jobs, resume, config: [dict(jobs[0], score=90)])
    attempts = []
    monkeypatch.setattr(discovery_scan, "send_discord", lambda *args: (attempts.append(1), len(attempts) > 1)[1])
    assert discovery_scan.run_jobspy_scan(cfg)["errors"]
    assert json.loads((tmp_path / "state/discovery.json").read_text())["pending_discord_urls"] == [job["url"]]
    assert not discovery_scan.run_jobspy_scan(cfg)["errors"]
    assert json.loads((tmp_path / "state/discovery.json").read_text())["pending_discord_urls"] == []
    assert len(attempts) == 2
