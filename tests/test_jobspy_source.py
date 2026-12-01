import sys
import types

import pytest

from job_hunt.jobspy_source import search_jobspy


def test_search_preserves_unknowns_and_partial_failure(monkeypatch):
    class Frame:
        def to_dict(self, **kwargs):
            return [{"job_url": "https://example.com/job/1", "title": "Backend Engineer",
                     "company": "Example", "location": "Remote", "description": None}]

    def scrape_jobs(**kwargs):
        if kwargs["site_name"] == ["linkedin"]:
            raise RuntimeError("blocked")
        return Frame()

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape_jobs))
    result = search_jobspy("backend", "London", "UK")
    assert result["sources"][0]["status"] == "returned_results"
    assert result["sources"][1]["status"] == "failed"
    assert result["jobs"][0]["remote_eligibility"] == "unknown"
    assert result["jobs"][0]["content"] == ""


def test_search_rejects_unbounded_request():
    with pytest.raises(ValueError):
        search_jobspy("backend", "London", "UK", 1000)


def test_empty_board_is_retried_but_persistent_empty_remains_uncertain(monkeypatch):
    from job_hunt import jobspy_source
    calls = []
    class Frame:
        def __init__(self, rows): self.rows = rows
        def to_dict(self, **kwargs): return self.rows
    def scrape_jobs(**kwargs):
        site = kwargs['site_name'][0]
        calls.append(site)
        return Frame([{'job_url': 'https://example.com/jobs/1'}] if site == 'indeed' and calls.count(site) == 2 else [])
    monkeypatch.setitem(sys.modules, 'jobspy', types.SimpleNamespace(scrape_jobs=scrape_jobs))
    monkeypatch.setattr(jobspy_source.time, 'sleep', lambda _: None)
    result = search_jobspy('backend', 'London', 'UK')
    assert calls == ['indeed', 'indeed', 'linkedin', 'linkedin']
    assert [s['status'] for s in result['sources']] == ['returned_results', 'empty_or_blocked']
