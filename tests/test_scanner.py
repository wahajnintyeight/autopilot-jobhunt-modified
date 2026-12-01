"""Scanner pipeline — TinyFish + LLM mocked, filesystem in tmp_path."""
import json
import types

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
        {"job_number": 2, "score": 20, "title": "Frontend", "worth_applying": False},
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

    assert [job["url"] for job in out] == ["u3"]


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
    assert scanner.score_jobs([{"company": "A", "location": "L", "title": "T", "url": "u"}], "r", {}) == []


def test_score_jobs_llm_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("llm down")

    monkeypatch.setattr(scanner, "chat_with_llm", boom)
    assert scanner.score_jobs([{"company": "A", "location": "L", "title": "T", "url": "u"}], "r", {}) == []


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
                {"id": "url-seen", "jobUrl": "seen", "title": "URL Seen", "companyName": "Acme"},
                {"title": "Missing URL"},
            ])

    class FakeActor:
        def call(self, run_input=None, logger="default", run_timeout=None):
            assert run_input["limit"] == 2
            assert run_timeout.total_seconds() == 900
            assert run_input["skipJobId"] == ["config-id", "old-id"]
            assert logger is None
            return {"defaultDatasetId": "ds1"}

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
    out = scanner.fetch_apify_linkedin_jobs(cfg, {"seen"}, {"old-id"})
    assert len(out) == 1
    assert out[0]["title"] == "Backend Engineer"
    assert out[0]["linkedin_id"] == "new-id"


def test_fetch_apify_linkedin_jobs_accepts_run_object(monkeypatch):
    class FakeDataset:
        def list_items(self):
            return types.SimpleNamespace(items=[
                {"id": "new-id", "url": "https://linkedin.com/jobs/view/1",
                 "title": "Backend Engineer", "companyName": "Acme"},
            ])

    class FakeActor:
        def call(self, run_input=None, logger=None, run_timeout=None):
            return types.SimpleNamespace(default_dataset_id="ds1")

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
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    fresh = now.isoformat()
    old = (now - timedelta(hours=30)).isoformat()
    cfg = {"maxApplicants": 20, "maxAgeHours": 15}
    assert scanner._matches_apify_freshness_and_applicant_limits(
        {"applicationsCount": "19 applicants", "postedDate": fresh},
        cfg,
    )
    assert not scanner._matches_apify_freshness_and_applicant_limits(
        {"applicationsCount": "20 applicants", "postedDate": fresh},
        cfg,
    )
    assert not scanner._matches_apify_freshness_and_applicant_limits(
        {"applicationsCount": "10 applicants", "postedDate": old},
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
    scanner.LAST_SCAN_FILE.parent.mkdir(exist_ok=True)
    scanner.LAST_SCAN_FILE.write_text('[ {"url": "previous"} ]')
    scanner.run_scan(cfg, companies)
    saved = json.loads(scanner.LAST_SCAN_FILE.read_text())
    assert saved == [{"url": "previous"}]
    assert "https://x.co/jobs/1" not in scanner.load_state()["seen_urls"]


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
