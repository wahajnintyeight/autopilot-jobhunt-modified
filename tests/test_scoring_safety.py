import pytest
from job_hunt import scanner


def test_incomplete_model_result_raises_in_strict_mode(monkeypatch):
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: "[]")
    jobs = [{"company": "Acme", "location": "UK", "title": "Backend Engineer", "url": "u"}]
    with pytest.raises(RuntimeError):
        scanner.score_jobs(jobs, "resume", {"_raise_scoring_errors": True})


def test_failed_publish_does_not_mark_jobs_seen(monkeypatch):
    def fail(*args):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(scanner, "score_jobs", fail)
    seen = set()
    errors = []
    jobs = [{"url": "https://example.com/jobs/1", "title": "Backend Engineer"}]
    result = scanner._score_and_publish_jobs(jobs, "resume", {}, source_label="test", seen_urls=seen, errors=errors)
    assert result == [] and not seen and errors
