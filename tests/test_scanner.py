"""Scanner pipeline — TinyFish + LLM mocked, filesystem in tmp_path."""
import json
import types
from datetime import UTC, datetime, timedelta

import pytest

from job_hunt import scanner


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(scanner.time, "sleep", lambda *_: None)


# --- pure helpers --------------------------------------------------------------

def test_is_job_url():
    assert scanner.is_job_url("https://x.co/jobs/ml-engineer-123")
    assert scanner.is_job_url("https://boards.greenhouse.io/acme/jobs/456789")
    assert not scanner.is_job_url("https://x.co/about")


def test_is_ats_listing():
    assert scanner.is_ats_listing("https://jobs.lever.co/acme")
    assert not scanner.is_ats_listing("https://x.co/careers")


def test_build_candidate_profile():
    cfg = {"candidate": {"name": "Ada", "profile": "ML eng", "seeking": "remote",
                         "not_suitable": "junior",
                         "included_titles": ["backend engineer", "php developer"],
                         "excluded_titles": ["senior", "ml", "java", "kotlin"],
                         "excluded_locations": ["Pakistan", "India"]}}
    out = scanner._build_candidate_profile(cfg)
    assert "- Ada" in out and "Seeking: remote" in out and "NOT suitable: junior" in out
    assert "Included titles: backend engineer, php developer" in out
    assert "Excluded titles: senior, ml, java, kotlin" in out
    assert "Excluded locations: Pakistan, India" in out


def test_build_search_query_uses_included_titles():
    cfg = {"candidate": {"included_titles": ["backend engineer", "full stack developer"]}}
    out = scanner._build_search_query("example.com", cfg)
    assert out == 'site:example.com ("backend engineer" OR "full stack developer")'


def test_candidate_filters_apply_to_relevant_fields():
    job = {"title": "Senior Backend Engineer", "location": "Remote, UK",
           "content": "Works with Java teams in India and Pakistan."}
    assert scanner._job_matches_candidate_filters(job, {})
    assert not scanner._job_matches_candidate_filters({**job, "title": "Java Engineer"}, {})
    assert not scanner._job_matches_candidate_filters({**job, "location": "India"}, {})
    assert not scanner._job_matches_candidate_filters(job, {"candidate": {"excluded_titles": ["senior"]}})


def test_score_jobs_keeps_unknown_language(monkeypatch):
    job = {"company": "Acme", "location": "Remote", "title": "Backend Engineer", "url": "u"}
    response = [{"job_number": 1, "score": 90, "title": "Backend Engineer",
                 "english_working_language": None, "other_language_required": None,
                 "worth_applying": True}]
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: json.dumps(response))
    result = scanner.score_jobs([job], "resume", {})
    assert len(result) == 1
    assert result[0]["english_working_language"] is None


def test_company_careers_urls_combines_primary_and_extra():
    company = {
        "careers_url": "https://example.com/careers",
        "careers_urls": ["https://example.com/jobs", "https://example.com/careers", " "],
    }
    assert scanner._company_careers_urls(company) == [
        "https://example.com/careers",
        "https://example.com/jobs",
    ]


def test_format_telegram_message():
    jobs = [{"company": "Acme", "title": "T", "extracted_title": "ML Eng", "location": "NY",
             "location_remote": "Remote", "stack": "Python", "reason": "fits", "url": "u"}]
    msg = scanner.format_telegram_message(jobs, "01 Jan 2026")
    assert "ML Eng" in msg and "Apply" in msg and "1 matches" in msg


def test_unwrap_redirect_url():
    redirect = "/url?opi=89978449&q=https://remote.com/jobs/acme/backend-engineer&sa=U"
    assert scanner._unwrap_redirect_url(redirect) == "https://remote.com/jobs/acme/backend-engineer"


def test_format_discord_message_uses_direct_application_url():
    jobs = [{
        "company": "Acme",
        "title": "T",
        "location": "Remote",
        "url": "/url?opi=1&q=https://remote.com/jobs/acme/backend-engineer&sa=U",
        "apply_url": "https://apply.acme.example/backend-engineer",
    }]
    msg = scanner.format_discord_message(jobs, "01 Jan 2026")
    assert "[Apply](https://apply.acme.example/backend-engineer)" in msg
    assert "/url?" not in msg


# --- state ---------------------------------------------------------------------

def test_state_roundtrip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert scanner.load_state() == {"seen_urls": [], "seen_apify_job_ids": []}
    scanner.save_state({"seen_urls": ["a", "b"], "seen_apify_job_ids": ["1"]})
    assert scanner.load_state()["seen_urls"] == ["a", "b"]
    assert scanner.load_state()["seen_apify_job_ids"] == ["1"]


# --- score_jobs ----------------------------------------------------------------

def test_score_jobs_empty():
    assert scanner.score_jobs([], "resume", {}) == []


def test_score_jobs_parses_and_filters(monkeypatch):
    jobs = [{"company": "Acme", "location": "Remote", "title": "Backend Engineer", "url": "u1"},
            {"company": "Beta", "location": "NY", "title": "SWE", "url": "u2"}]
    raw = json.dumps([
        {"job_number": 1, "score": 90, "title": "Backend Engineer", "english_working_language": True,
         "other_language_required": False, "worth_applying": True,
         "stack": "Python", "reason": "great"},
            ])
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: "noise " + raw + " tail")
    out = scanner.score_jobs(jobs, "resume", {"candidate": {"min_score": 55}})
    assert len(out) == 1 and out[0]["score"] == 90 and out[0]["extracted_title"] == "Backend Engineer"


def test_score_jobs_rejects_non_english_or_required_additional_language(monkeypatch):
    jobs = [
        {"company": "German Co", "location": "Berlin", "title": "Backend Engineer", "url": "u1",
         "content": "German is required for this role."},
        {"company": "French Co", "location": "Paris", "title": "Backend Engineer", "url": "u2",
         "content": "The team works in French."},
        {"company": "English Co", "location": "Remote", "title": "Backend Engineer", "url": "u3",
         "content": "English is the working language. German is nice to have."},
    ]
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: json.dumps([
        {"job_number": 1, "score": 90, "title": "Backend Engineer",
         "english_working_language": True, "other_language_required": True,
         "worth_applying": True, "reason": "fit"},
        {"job_number": 2, "score": 90, "title": "Backend Engineer",
         "english_working_language": False, "other_language_required": True,
         "worth_applying": True, "reason": "fit"},
        {"job_number": 3, "score": 90, "title": "Backend Engineer",
         "english_working_language": True, "other_language_required": False,
         "worth_applying": True, "reason": "fit"},
    ]))

    out = scanner.score_jobs(jobs, "resume", {"candidate": {"included_titles": ["backend engineer"]}})

    assert {job["url"] for job in out} == {"u1", "u2", "u3"}
    assert [job["url"] for job in out if job["worth_applying"]] == ["u3"]


def test_score_jobs_filters_senior_ml_java_kotlin_and_locations_before_llm(monkeypatch):
    jobs = [
        {"company": "Acme", "location": "Remote", "title": "Senior Backend Engineer", "url": "u1",
         "content": "Build APIs"},
        {"company": "Beta", "location": "Remote", "title": "ML Engineer", "url": "u2",
         "content": "Train models"},
        {"company": "Gamma", "location": "Remote", "title": "Java Engineer", "url": "u3",
         "content": "Spring APIs"},
        {"company": "Delta", "location": "Remote", "title": "Kotlin Developer", "url": "u4",
         "content": "Android"},
        {"company": "Epsilon", "location": "Karachi, Pakistan", "title": "Backend Engineer", "url": "u5",
         "content": "Build APIs"},
        {"company": "Zeta", "location": "Bengaluru, India", "title": "Backend Engineer", "url": "u6",
         "content": "Build APIs"},
        {"company": "Eta", "location": "Remote", "title": "Backend Engineer", "url": "u7",
         "content": "Build APIs"},
    ]
    seen_prompt = {}

    def fake_llm(*args, **kwargs):
        seen_prompt["text"] = kwargs["messages"][0]["content"]
        return json.dumps([
            {"job_number": 1, "score": 92, "title": "Backend Engineer", "english_working_language": True,
             "other_language_required": False, "worth_applying": True,
             "stack": "PHP", "reason": "fit"},
        ])

    monkeypatch.setattr(scanner, "chat_with_llm", fake_llm)
    out = scanner.score_jobs(jobs, "resume", {"candidate": {"included_titles": ["backend engineer"],
                                                            "excluded_titles": ["senior", "ml", "java", "kotlin"],
                                                            "excluded_locations": ["Pakistan", "India"]}})

    assert len(out) == 1
    assert out[0]["url"] == "u7"
    assert "Senior Backend Engineer" not in seen_prompt["text"]
    assert "ML Engineer" not in seen_prompt["text"]
    assert "Java Engineer" not in seen_prompt["text"]
    assert "Kotlin Developer" not in seen_prompt["text"]
    assert "Karachi, Pakistan" not in seen_prompt["text"]
    assert "Bengaluru, India" not in seen_prompt["text"]
    assert "Backend Engineer" in seen_prompt["text"]


def test_score_jobs_no_json(monkeypatch):
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: "sorry no json")
    with pytest.raises(ValueError, match="Scoring error"):
        scanner.score_jobs([{"company": "A", "location": "L", "title": "Backend Engineer", "url": "u"}], "r", {})


def test_score_jobs_llm_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("llm down")

    monkeypatch.setattr(scanner, "chat_with_llm", boom)
    with pytest.raises(ValueError, match="Scoring error"):
        scanner.score_jobs([{"company": "A", "location": "L", "title": "Backend Engineer", "url": "u"}], "r", {})


# --- discover / fetch (fake TinyFish) -----------------------------------------

def _fake_tf(links=None, search_urls=None, contents=None):
    links = links or []
    search_urls = search_urls or []
    contents = contents or {}

    def get_contents(urls, **kwargs):
        results = []
        for u in urls:
            results.append(types.SimpleNamespace(
                url=u, links=links, text=contents.get(u, "JD text"), title="Fetched Title"))
        return types.SimpleNamespace(results=results, errors=[])

    def query(q, **kwargs):
        return types.SimpleNamespace(results=[types.SimpleNamespace(url=u) for u in search_urls])

    return types.SimpleNamespace(
        fetch=types.SimpleNamespace(get_contents=get_contents),
        search=types.SimpleNamespace(query=query),
    )


def test_discover_job_urls(monkeypatch):
    tf = _fake_tf(links=["https://x.co/jobs/ml-engineer-abcd"],
                  search_urls=["https://x.co/jobs/staff-ai-wxyz"])
    company = {"name": "Acme", "careers_url": "https://x.co/careers",
               "search_domain": "x.co", "location": "Remote", "region": "EU"}
    out = scanner.discover_job_urls(tf, company, set(), {"candidate": {"included_titles": ["backend engineer"]}})
    urls = {j["url"] for j in out}
    assert "https://x.co/jobs/ml-engineer-abcd" in urls
    assert "https://x.co/jobs/staff-ai-wxyz" in urls


def test_discover_job_urls_unwraps_search_redirects(monkeypatch):
    tf = _fake_tf(search_urls=[
        "/url?opi=1&q=https://remote.com/jobs/acme/backend-engineer&sa=U",
    ])
    company = {"name": "Acme", "careers_url": "https://x.co/careers", "search_domain": "x.co",
               "location": "Remote", "region": "Remote"}
    out = scanner.discover_job_urls(tf, company, set(), {"candidate": {"included_titles": ["backend engineer"]}})
    assert [job["url"] for job in out] == ["https://remote.com/jobs/acme/backend-engineer"]
    assert all(j["company"] == "Acme" for j in out)


def test_discover_job_urls_checks_multiple_careers_pages(monkeypatch):
    def get_contents(urls, **kwargs):
        links_by_url = {
            "https://x.co/careers": ["https://x.co/jobs/from-careers"],
            "https://x.co/jobs": ["https://x.co/jobs/from-board"],
        }
        results = []
        for u in urls:
            results.append(types.SimpleNamespace(
                url=u, links=links_by_url.get(u, []), text="JD text", title="Fetched Title"))
        return types.SimpleNamespace(results=results, errors=[])

    tf = types.SimpleNamespace(
        fetch=types.SimpleNamespace(get_contents=get_contents),
        search=types.SimpleNamespace(query=lambda *a, **k: types.SimpleNamespace(results=[])),
    )
    company = {
        "name": "Acme",
        "careers_url": "https://x.co/jobs",
        "careers_urls": ["https://x.co/careers"],
        "search_domain": "x.co",
        "location": "Remote",
        "region": "EU",
    }
    out = scanner.discover_job_urls(tf, company, set(), {"candidate": {"included_titles": ["backend engineer"]}})
    urls = {j["url"] for j in out}
    assert "https://x.co/jobs/from-board" in urls
    assert "https://x.co/jobs/from-careers" in urls


def test_fetch_job_details(monkeypatch):
    tf = _fake_tf(contents={"https://x.co/jobs/1": "Full job description here"})
    jobs = [{"url": "https://x.co/jobs/1", "title": "old"}]
    out = scanner.fetch_job_details(tf, jobs)
    assert out[0]["content"].startswith("Full job") and out[0]["title"] == "Fetched Title"


# --- Apify LinkedIn ------------------------------------------------------------

def test_normalize_apify_job():
    out = scanner._normalize_apify_job({
        "id": "4388146360",
        "jobUrl": "https://linkedin.com/jobs/view/1",
        "title": "Backend Engineer",
        "companyName": "Acme",
        "companyUrl": "https://linkedin.com/company/acme",
        "location": "European Union",
        "postedDate": "2026-03-19T00:00:00.000Z",
        "experienceLevel": "Mid-Senior level",
        "contractType": "Full-time",
        "workType": "Engineering and Information Technology",
        "applyType": "EXTERNAL",
        "applicationsCount": "75 applicants",
        "description": "Build APIs",
    })
    assert out["url"] == "https://linkedin.com/jobs/view/1"
    assert out["company"] == "Acme"
    assert out["linkedin_id"] == "4388146360"
    assert out["posted_date"] == "2026-03-19T00:00:00.000Z"
    assert out["company_url"] == "https://linkedin.com/company/acme"
    assert out["apply_type"] == "EXTERNAL"
    assert "Contract type: Full-time" in out["content"]
    assert "Applications: 75 applicants" in out["content"]
    assert out["content"].endswith("Build APIs")
    assert out["source"] == "apify_linkedin"


def test_fetch_apify_linkedin_jobs_disabled():
    assert scanner.fetch_apify_linkedin_jobs({}, set()) == []


def test_fetch_apify_linkedin_jobs(monkeypatch):
    class FakeDataset:
        def list_items(self):
            return types.SimpleNamespace(items=[
                {"id": "new-id", "jobUrl": "https://linkedin.com/jobs/view/1", "title": "Backend Engineer",
                 "companyName": "Acme", "location": "EU", "description": "Build APIs"},
                {"id": "old-id", "jobUrl": "https://linkedin.com/jobs/view/old", "title": "Old",
                 "companyName": "Acme"},
                {"id": "url-seen", "jobUrl": "https://linkedin.com/jobs/view/seen", "title": "URL Seen", "companyName": "Acme"},
            ], total=3, offset=0)

    class FakeActor:
        def call(self, run_input=None, logger="default"):
            assert run_input["limit"] == 2
            assert run_input["skipJobId"] == ["config-id", "old-id"]
            assert logger is None
            return {"defaultDatasetId": "ds1", "status": "SUCCEEDED"}

    class FakeClient:
        def __init__(self, token):
            assert token == "apify-real"

        def actor(self, actor_id):
            assert actor_id == "valig/linkedin-jobs-scraper"
            return FakeActor()

        def dataset(self, dataset_id):
            assert dataset_id == "ds1"
            return FakeDataset()

    monkeypatch.setitem(__import__("sys").modules, "apify_client", types.SimpleNamespace(ApifyClient=FakeClient))
    cfg = {
        "apify_api_token": "apify-real",
        "apify_linkedin": {"enabled": True, "limit": 2, "skipJobId": ["config-id"]},
    }
    out = scanner.fetch_apify_linkedin_jobs(cfg, {"https://linkedin.com/jobs/view/seen"}, {"old-id"})
    assert len(out) == 1
    assert out[0]["title"] == "Backend Engineer"
    assert out[0]["linkedin_id"] == "new-id"


def test_fetch_apify_linkedin_jobs_accepts_run_object(monkeypatch):
    class FakeDataset:
        def list_items(self):
            return types.SimpleNamespace(items=[
                {"id": "new-id", "url": "https://linkedin.com/jobs/view/1",
                 "title": "Backend Engineer", "companyName": "Acme"},
            ], total=1, offset=0)

    class FakeActor:
        def call(self, run_input=None, logger=None):
            return types.SimpleNamespace(default_dataset_id="ds1", status="SUCCEEDED")

    class FakeClient:
        def __init__(self, token):
            assert token == "apify-real"

        def actor(self, actor_id):
            return FakeActor()

        def dataset(self, dataset_id):
            assert dataset_id == "ds1"
            return FakeDataset()

    monkeypatch.setitem(__import__("sys").modules, "apify_client", types.SimpleNamespace(ApifyClient=FakeClient))
    cfg = {"apify_api_token": "apify-real", "apify_linkedin": {"enabled": True}}

    out = scanner.fetch_apify_linkedin_jobs(cfg, set(), set())

    assert len(out) == 1
    assert out[0]["linkedin_id"] == "new-id"


def test_apify_run_input_passes_optional_actor_fields():
    cfg = {"apify_linkedin": {
        "datePosted": "r54000",
        "companyName": ["Google"],
        "companyId": ["1441"],
        "urlPath": "/jobs/search",
        "urlParam": [{"key": "f_TPR", "value": "r3600"}],
        "keywords": ["Node.js", "NestJS"],
        "excludeKeywords": ["Python", "Go"],
    }}

    out = scanner._apify_run_input(cfg, {"4219847745"})

    assert out["datePosted"] == "r54000"
    assert out["companyName"] == ["Google"]
    assert out["companyId"] == ["1441"]
    assert out["urlPath"] == "/jobs/search"
    assert out["urlParam"] == [{"key": "f_TPR", "value": "r3600"}]
    assert out["keywords"] == "Node.js, NestJS"
    assert out["excludeKeywords"] == "Python, Go"
    assert out["skipJobId"] == ["4219847745"]


def test_apify_run_input_keeps_keyword_strings_unchanged():
    cfg = {"apify_linkedin": {"keywords": "Node.js, NestJS", "excludeKeywords": "Python, Go"}}

    out = scanner._apify_run_input(cfg)

    assert out["keywords"] == "Node.js, NestJS"
    assert out["excludeKeywords"] == "Python, Go"


def test_apify_keyword_filters_exclude_go_and_require_keywords():
    cfg = {
        "keywords": ["Node.js", "Laravel"],
        "excludeKeywords": ["Go", "Python"],
    }
    assert scanner._matches_apify_keyword_filters(
        {"title": "Backend Developer", "content": "Node.js APIs with TypeScript"},
        cfg,
    )
    assert not scanner._matches_apify_keyword_filters(
        {"title": "Backend Developer", "content": "Go services on Kubernetes"},
        cfg,
    )
    assert not scanner._matches_apify_keyword_filters(
        {"title": "Backend Developer", "content": "Ruby on Rails"},
        cfg,
    )


def test_apify_freshness_and_applicant_limits():
    cfg = {"maxApplicants": 20, "maxAgeHours": 15}
    assert scanner._matches_apify_freshness_and_applicant_limits(
        {"applicationsCount": "19 applicants", "postedDate": datetime.now(UTC).isoformat()},
        cfg,
    )
    assert not scanner._matches_apify_freshness_and_applicant_limits(
        {"applicationsCount": "20 applicants", "postedDate": datetime.now(UTC).isoformat()},
        cfg,
    )
    assert not scanner._matches_apify_freshness_and_applicant_limits(
        {"applicationsCount": "10 applicants", "postedDate": (datetime.now(UTC) - timedelta(days=2)).isoformat()},
        cfg,
    )


def test_parse_application_count_handles_upper_bound_language():
    assert scanner._parse_application_count("Be among the first 25 applicants") == 24
    assert scanner._parse_application_count("Fewer than 10 applicants") == 9
    assert scanner._parse_application_count("Less than 5 applicants") == 4


# --- export --------------------------------------------------------------------

def test_export_to_csv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    jobs = [{"company": "Acme", "extracted_title": "MLE", "url": "u", "score": 88,
             "worth_applying": True, "scan_date": "2026-01-01"}]
    path = scanner._export_to_csv(jobs, "test")
    text = path.read_text()
    assert "Acme" in text and "MLE" in text and "Yes" in text


# --- run_scan integration ------------------------------------------------------

@pytest.fixture
def scan_setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("Senior ML engineer, 10 YOE.")
    monkeypatch.setattr(scanner, "TinyFish", lambda **_: object())
    monkeypatch.setattr(scanner, "discover_job_urls", lambda tf, co, seen, config: [
        {"url": "https://x.co/jobs/1", "title": "MLE", "company": co["name"],
         "location": co["location"], "region": co["region"]}])
    monkeypatch.setattr(scanner, "fetch_job_details", lambda tf, jobs: jobs)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [
        {**jobs[0], "score": 90, "extracted_title": "MLE", "reason": "fit", "stack": "Py"}])
    cfg = {"tinyfish_api_key": "k", "candidate": {"name": "Ada", "resume_path": "resume.md",
                                                  "min_score": 55, "top_n": 5}}
    companies = [{"name": "Acme", "careers_url": "c", "search_domain": "x.co",
                  "location": "Remote", "region": "EU"}]
    return cfg, companies


def test_run_scan_no_telegram_writes_csv(scan_setup, monkeypatch):
    sent = []
    monkeypatch.setattr(scanner, "send_telegram", lambda *a: sent.append(a))
    cfg, companies = scan_setup
    scanner.run_scan(cfg, companies)
    assert not sent  # no telegram configured
    assert json.loads(scanner.LAST_SCAN_FILE.read_text())[0]["score"] == 90
    from pathlib import Path
    assert list(Path("output").glob("jobs_*.csv"))


def test_run_scan_with_telegram(scan_setup, monkeypatch):
    sent = []
    monkeypatch.setattr(scanner, "send_telegram", lambda tok, chat, msg: sent.append(msg) or True)
    cfg, companies = scan_setup
    cfg["telegram"] = {"token": "t", "chat_id": "c"}
    scanner.run_scan(cfg, companies)
    assert sent and "matches" in sent[0]


def test_run_scan_scoring_failure_fallback(scan_setup, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("score boom")

    monkeypatch.setattr(scanner, "score_jobs", boom)
    monkeypatch.setattr(scanner, "send_telegram", lambda *a: True)
    cfg, companies = scan_setup
    scanner.run_scan(cfg, companies)
    saved = json.loads(scanner.LAST_SCAN_FILE.read_text())
    assert saved  # unscored fallback saved


def test_run_apify_scan(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("Senior ML engineer, 10 YOE.")
    monkeypatch.setattr(scanner, "fetch_apify_linkedin_jobs", lambda cfg, seen_urls, seen_ids: [
        {"url": "https://linkedin.com/jobs/view/1", "linkedin_id": "4388146360",
         "title": "Backend Engineer", "company": "LinkedCo", "location": "Remote",
         "region": "LinkedIn", "content": "APIs"}])
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [
        {**jobs[0], "score": 91, "extracted_title": "Backend Engineer", "reason": "fit", "stack": "Python"}])

    cfg = {
        "tinyfish_api_key": "k",
        "apify_api_token": "apify-real",
        "apify_linkedin": {"enabled": True},
        "candidate": {"name": "Ada", "resume_path": "resume.md", "min_score": 55, "top_n": 5},
        "discord": {"webhook_url": "https://discord.com/api/webhooks/abc"},
    }

    sent = []
    monkeypatch.setattr(scanner, "send_discord", lambda webhook, msg: sent.append((webhook, msg)) or True)

    scanner.run_apify_scan(cfg)

    saved = json.loads(scanner.LAST_SCAN_FILE.read_text())
    assert saved and saved[0]["score"] == 91
    state = scanner.load_state()
    assert "4388146360" in state["seen_apify_job_ids"]
    assert sent


def test_run_scan_does_not_run_apify(scan_setup, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("Apify should run through run_apify_scan, not run_scan")

    monkeypatch.setattr(scanner, "fetch_apify_linkedin_jobs", boom)
    cfg, companies = scan_setup
    cfg["apify_linkedin"] = {"enabled": True}

    scanner.run_scan(cfg, companies)

    saved = json.loads(scanner.LAST_SCAN_FILE.read_text())
    assert {j["company"] for j in saved} == {"Acme"}

@pytest.mark.parametrize("source", ["company", "apify"])
def test_failed_scoring_preserves_prior_results_and_retries(source, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    prior = {"url": "https://old.example/jobs/old", "title": "Old", "company": "Old", "location": "Remote", "score": 88}
    scanner.LAST_SCAN_FILE.parent.mkdir()
    scanner.LAST_SCAN_FILE.write_text(json.dumps([prior]))
    scanner.JOB_HISTORY_FILE.write_text(json.dumps([prior]))
    job = {"url": "https://new.example/jobs/new", "linkedin_id": "new-id", "title": "Backend Engineer", "company": "New", "location": "Remote", "region": "Remote"}
    monkeypatch.setattr(scanner, "TinyFish", lambda **kwargs: object())
    monkeypatch.setattr(scanner, "discover_job_urls", lambda tf, company, seen, config: [] if job["url"] in seen else [job.copy()])
    monkeypatch.setattr(scanner, "fetch_job_details", lambda tf, jobs: jobs)
    monkeypatch.setattr(scanner, "fetch_apify_linkedin_jobs", lambda cfg, seen, ids: [] if job["url"] in seen else [job.copy()])
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda token, chat, msg: messages.append(msg) or True)
    cfg = {"tinyfish_api_key": "key", "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    cfg["apify_linkedin"] = {"enabled": True}
    companies = [{"name": "New", "location": "Remote", "region": "Remote", "search_domain": "new.example"}]
    def run():
        return scanner.run_scan(cfg, companies) if source == "company" else scanner.run_apify_scan(cfg)
    run()
    assert {j["url"] for j in json.loads(scanner.LAST_SCAN_FILE.read_text())} == {prior["url"], job["url"]}
    assert {j["url"] for j in json.loads(scanner.JOB_HISTORY_FILE.read_text())} == {prior["url"], job["url"]}
    assert job["url"] not in scanner.load_state()["seen_urls"]
    statuses = json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text())
    assert any(item["source"] == "scoring" and item["status"] == "failed" for item in statuses)
    assert "new-id" not in scanner.load_state()["seen_apify_job_ids"]
    assert not any("No new matches" in msg for msg in messages)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    run()
    assert job["url"] in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.LAST_SCAN_FILE.read_text())[0]["score"] == 90
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert next(item for item in history if item["url"] == job["url"])["score"] == 90


def test_discovery_failure_preserves_results_and_suppresses_empty_notification(scan_setup, monkeypatch):
    cfg, companies = scan_setup
    prior = [{"url": "old", "title": "Old", "company": "Old", "location": "Remote"}]
    scanner.LAST_SCAN_FILE.parent.mkdir()
    scanner.LAST_SCAN_FILE.write_text(json.dumps(prior))
    scanner.JOB_HISTORY_FILE.write_text(json.dumps(prior))
    monkeypatch.setattr(scanner, "discover_job_urls", lambda *args: (_ for _ in ()).throw(RuntimeError("blocked")))
    messages = []
    cfg["telegram"] = {"token": "token", "chat_id": "chat"}
    monkeypatch.setattr(scanner, "send_telegram", lambda token, chat, msg: messages.append(msg) or True)
    scanner.run_scan(cfg, companies)
    assert json.loads(scanner.LAST_SCAN_FILE.read_text()) == prior
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text()) == prior
    assert messages and not any("No new matches" in msg for msg in messages)


def test_blocked_careers_page_is_not_an_empty_search(monkeypatch):
    tf = _fake_tf(contents={"https://x.co/careers": "Access denied: verify you are human"})
    company = {"name": "Acme", "careers_url": "https://x.co/careers", "search_domain": "x.co", "location": "Remote", "region": "Remote"}
    with pytest.raises(RuntimeError, match="blocked"):
        scanner.discover_job_urls(tf, company, set(), {})


def test_incomplete_scoring_response_is_retryable(monkeypatch):
    job = {"url": "u", "company": "Acme", "location": "Remote", "title": "Backend Engineer"}
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *args, **kwargs: '[{"job_number": 1, "score": 90}]')
    with pytest.raises(ValueError, match="missing fields"):
        scanner.score_jobs([job], "resume", {})


def test_storage_failure_does_not_mark_jobs_seen(scan_setup, monkeypatch):
    cfg, companies = scan_setup
    monkeypatch.setattr(scanner, "save_results", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        scanner.run_scan(cfg, companies)
    assert not scanner.STATE_FILE.exists()


def test_job_detail_failure_saves_unscored_job_for_retry(scan_setup, monkeypatch):
    cfg, companies = scan_setup
    monkeypatch.setattr(scanner, "fetch_job_details", lambda *args: (_ for _ in ()).throw(RuntimeError("blocked")))
    scanner.run_scan(cfg, companies)
    job = json.loads(scanner.LAST_SCAN_FILE.read_text())[0]
    assert job["url"] == "https://x.co/jobs/1"
    assert job["url"] not in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["url"] == job["url"]


def test_disabled_apify_does_not_report_no_matches(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda *args: messages.append(args))
    scanner.run_apify_scan({"candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}})
    assert not messages
    assert json.loads((tmp_path / "state/source_status.json").read_text())[0]["status"] == "disabled"


def test_source_outcomes_record_success_and_failure(scan_setup, monkeypatch):
    cfg, companies = scan_setup
    scanner.run_scan(cfg, companies)
    source = next(item for item in json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text()) if item["source"] == "tinyfish" and item.get("query") == "Acme")
    assert (source["source"], source["query"], source["status"], source["count"]) == ("tinyfish", "Acme", "success", 1)
    monkeypatch.setattr(scanner, "discover_job_urls", lambda *args: (_ for _ in ()).throw(RuntimeError("blocked")))
    scanner.run_scan(cfg, companies)
    source = next(item for item in json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text()) if item["source"] == "tinyfish" and item.get("query") == "Acme")
    assert source["status"] == "failed" and "blocked" in source["detail"]


def test_search_error_response_is_not_empty_result():
    tf = _fake_tf()
    tf.search.query = lambda *args, **kwargs: types.SimpleNamespace(results=[], errors=["blocked"])
    company = {"name": "Acme", "search_domain": "x.co", "location": "Remote", "region": "Unknown"}
    with pytest.raises(RuntimeError, match="Search failed"):
        scanner.discover_job_urls(tf, company, set(), {})


def test_csv_exports_do_not_overwrite_earlier_scan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = scanner._export_to_csv([{"url": "first", "company": "First"}], "first")
    second = scanner._export_to_csv([{"url": "second", "company": "Second"}], "second")
    assert first != second
    assert "First" in first.read_text() and "Second" in second.read_text()


def test_partial_discovery_failure_saves_found_job_without_marking_seen(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    tf = _fake_tf(links=["https://x.co/jobs/backend-engineer"])
    tf.search.query = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("search unavailable"))
    monkeypatch.setattr(scanner, "TinyFish", lambda **kwargs: tf)
    cfg = {"tinyfish_api_key": "key", "candidate": {"resume_path": "resume.md"}}
    companies = [{"name": "Acme", "careers_url": "https://x.co/careers", "search_domain": "x.co", "location": "Remote", "region": "Unknown"}]
    scanner.run_scan(cfg, companies)
    jobs = json.loads(scanner.LAST_SCAN_FILE.read_text())
    assert [job["url"] for job in jobs] == ["https://x.co/jobs/backend-engineer"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text()) == jobs
    assert jobs[0]["url"] not in scanner.load_state()["seen_urls"]


def test_telegram_escapes_external_content_and_links():
    job = {"company": "Acme & Co", "title": "Backend <Engineer>", "location": "Remote", "url": "https://example.com/jobs/1?a=1&b=2", "source": "Example & Co", "source_url": "https://example.com/role?a=1&b=2"}
    message = scanner.format_telegram_message([job], "today")
    assert "Acme &amp; Co" in message and "Backend &lt;Engineer&gt;" in message
    assert "?a=1&amp;b=2" in message and "Example &amp; Co" in message


def test_tinyfish_client_failure_records_status_without_overwriting_results(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scanner.LAST_SCAN_FILE.parent.mkdir()
    scanner.LAST_SCAN_FILE.write_text('[{"url": "previous"}]')
    monkeypatch.setattr(scanner, "TinyFish", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("bad key")))
    scanner.run_scan({"tinyfish_api_key": "bad"}, [])
    assert json.loads(scanner.LAST_SCAN_FILE.read_text()) == [{"url": "previous"}]
    assert json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text())[0]["status"] == "failed"


def test_scoring_failure_preserves_successful_batches_and_retries_only_failed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    jobs = [{"url": f"https://x.example/jobs/{i}", "title": "Backend Engineer", "company": "Acme", "location": "Remote"} for i in range(11)]
    def score(batch, resume, config):
        if len(batch) == 1:
            raise RuntimeError("quota")
        return [{**job, "score": 90} for job in batch]
    monkeypatch.setattr(scanner, "score_jobs", score)
    seen, errors = set(), []
    result = scanner._score_and_publish_jobs(jobs, "resume", {}, source_label="Acme", seen_urls=seen, errors=errors)
    assert len(result) == 11 and sum("score" in job for job in result) == 10
    assert seen == {job["url"] for job in jobs[:10]}
    assert errors and jobs[-1]["url"] not in seen


def test_company_scan_retries_saved_job_missing_from_current_search(scan_setup, monkeypatch):
    cfg, companies = scan_setup
    scanner.JOB_HISTORY_FILE.parent.mkdir()
    pending = {"url": "https://x.co/jobs/pending", "title": "Backend Engineer", "company": "Acme", "location": "Remote", "region": "Unknown", "content": "Build APIs"}
    scanner.JOB_HISTORY_FILE.write_text(json.dumps([pending]))
    monkeypatch.setattr(scanner, "discover_job_urls", lambda *args: [])
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    scanner.run_scan(cfg, companies)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    assert pending["url"] in scanner.load_state()["seen_urls"]


def test_apify_scan_retries_saved_job_when_source_is_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    scanner.JOB_HISTORY_FILE.parent.mkdir()
    job = {"url": "https://linkedin.com/jobs/view/1", "linkedin_id": "1", "source": "apify_linkedin", "title": "Backend Engineer", "company": "Acme", "location": "Remote", "content": "Build APIs"}
    scanner.JOB_HISTORY_FILE.write_text(json.dumps([job]))
    monkeypatch.setattr(scanner, "fetch_apify_linkedin_jobs", lambda *args: [])
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    scanner.run_apify_scan({"apify_linkedin": {"enabled": True}, "candidate": {"resume_path": "resume.md"}})
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    assert "1" in scanner.load_state()["seen_apify_job_ids"]


def test_apify_missing_description_is_saved_for_retry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    job = {"url": "https://linkedin.com/jobs/view/1", "linkedin_id": "1", "source": "apify_linkedin", "title": "Backend Engineer", "company": "Acme", "location": "Remote", "snippet": "", "content": "Work type: Remote"}
    monkeypatch.setattr(scanner, "fetch_apify_linkedin_jobs", lambda *args: [job])
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(AssertionError("job without description scored")))
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda token, chat, msg: messages.append(msg) or True)
    cfg = {"apify_linkedin": {"enabled": True}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    scanner.run_apify_scan(cfg)
    assert job["url"] not in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["url"] == job["url"]
    assert not any("No new matches" in msg for msg in messages)


def test_score_jobs_accepts_fractional_numeric_scores(monkeypatch):
    job = {"url": "u", "company": "Acme", "location": "Remote", "title": "Backend Engineer"}
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *args, **kwargs: json.dumps([{"job_number": 1, "score": 87.5, "title": "Backend Engineer", "english_working_language": True, "other_language_required": False, "worth_applying": True}]))
    assert scanner.score_jobs([job], "resume", {})[0]["score"] == 87.5


def test_ineligible_high_score_is_saved_but_not_notified(scan_setup, monkeypatch):
    cfg, companies = scan_setup
    cfg["telegram"] = {"token": "token", "chat_id": "chat"}
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda token, chat, msg: messages.append(msg) or True)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 95, "worth_applying": False}])
    scanner.run_scan(cfg, companies)
    saved = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert saved[0]["score"] == 95 and saved[0]["worth_applying"] is False
    assert not any("95" in msg or "matches found" in msg for msg in messages)
    assert any("No new matches" in msg for msg in messages)


def test_scoring_retains_low_fit_result_with_its_score(monkeypatch):
    job = {"url": "u", "company": "Acme", "location": "Remote", "title": "Backend Engineer"}
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *args, **kwargs: json.dumps([{"job_number": 1, "score": 35, "title": "Backend Engineer", "english_working_language": True, "other_language_required": False, "worth_applying": False}]))
    result = scanner.score_jobs([job], "resume", {})
    assert result[0]["score"] == 35 and result[0]["worth_applying"] is False


def test_apify_failed_actor_with_dataset_is_not_empty_success(tmp_path, monkeypatch):
    import sys
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    scanner.LAST_SCAN_FILE.parent.mkdir()
    prior = [{"url": "old", "company": "Old", "title": "Backend Engineer", "location": "Remote"}]
    scanner.LAST_SCAN_FILE.write_text(json.dumps(prior))
    class Client:
        def __init__(self, token): pass
        def actor(self, actor_id):
            return types.SimpleNamespace(call=lambda **kwargs: {"status": "FAILED", "defaultDatasetId": "ds"})
        def dataset(self, dataset_id):
            raise AssertionError("failed actor dataset must not be used")
    monkeypatch.setitem(sys.modules, "apify_client", types.SimpleNamespace(ApifyClient=Client))
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda token, chat, msg: messages.append(msg) or True)
    cfg = {"apify_api_token": "real-token", "apify_linkedin": {"enabled": True}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    assert scanner.run_apify_scan(cfg) is False
    assert json.loads(scanner.LAST_SCAN_FILE.read_text()) == prior
    assert not any("No new matches" in msg for msg in messages)
    assert next(item for item in json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text()) if item["source"] == "apify_linkedin")["status"] == "failed"


def test_apify_malformed_records_preserve_valid_partial_jobs(tmp_path, monkeypatch):
    import sys
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    rows = [{"url": "https://linkedin.com/jobs/view/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}, {"title": "missing URL"}]
    class Client:
        def __init__(self, token): pass
        def actor(self, actor_id):
            return types.SimpleNamespace(call=lambda **kwargs: {"status": "SUCCEEDED", "defaultDatasetId": "ds"})
        def dataset(self, dataset_id):
            return types.SimpleNamespace(list_items=lambda: types.SimpleNamespace(items=rows, total=len(rows), offset=0))
    monkeypatch.setitem(sys.modules, "apify_client", types.SimpleNamespace(ApifyClient=Client))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"apify_api_token": "real-token", "apify_linkedin": {"enabled": True}, "candidate": {"resume_path": "resume.md"}}
    assert scanner.run_apify_scan(cfg) is False
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    assert next(item for item in json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text()) if item["source"] == "apify_linkedin")["status"] == "uncertain"


def test_apify_rejects_non_web_listing_and_unsafe_application_url():
    assert scanner._normalize_apify_job({"url": "javascript:alert(1)", "title": "Backend Engineer"}) is None
    job = scanner._normalize_apify_job({"url": "https://linkedin.com/jobs/view/1", "applyUrl": "javascript:alert(1)", "title": "Backend Engineer"})
    assert job["apply_url"] == ""


def test_tinyfish_empty_page_with_positive_total_is_incomplete():
    tf = _fake_tf()
    tf.search.query = lambda *args, **kwargs: types.SimpleNamespace(results=[], total_results=10)
    company = {"name": "Acme", "search_domain": "x.co", "location": "Remote", "region": "Unknown"}
    with pytest.raises(RuntimeError, match="incomplete response"):
        scanner.discover_job_urls(tf, company, set(), {})


def test_apify_partial_page_is_uncertain_and_preserves_returned_jobs(tmp_path, monkeypatch):
    import sys
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    rows = [{"url": "https://linkedin.com/jobs/view/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}]
    class Client:
        def __init__(self, token): pass
        def actor(self, actor_id):
            return types.SimpleNamespace(call=lambda **kwargs: {"status": "SUCCEEDED", "defaultDatasetId": "ds"})
        def dataset(self, dataset_id):
            return types.SimpleNamespace(list_items=lambda: types.SimpleNamespace(items=rows, total=2, offset=0))
    monkeypatch.setitem(sys.modules, "apify_client", types.SimpleNamespace(ApifyClient=Client))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"apify_api_token": "real-token", "apify_linkedin": {"enabled": True}, "candidate": {"resume_path": "resume.md"}}
    assert scanner.run_apify_scan(cfg) is False
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    assert next(item for item in json.loads((scanner.STATE_FILE.parent / "source_status.json").read_text()) if item["source"] == "apify_linkedin")["status"] == "uncertain"


def test_himalayas_application_link_is_not_unwrapped():
    apply = "https://himalayas.app/url?q=https%3A%2F%2Fexample.com%2Fapply"
    job = {"company": "Acme", "title": "Backend Engineer", "location": "Remote", "url": "https://himalayas.app/jobs/1", "source": "himalayas", "source_url": "https://himalayas.app/jobs/1", "apply_url": apply}
    assert scanner._application_url(job) == apply
    assert apply.replace("&", "&amp;") in scanner.format_telegram_message([job], "today")
    assert apply in scanner.format_discord_message([job], "today")
