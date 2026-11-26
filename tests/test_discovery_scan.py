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
