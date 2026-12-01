import csv
import json
import os
import random
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tinyfish import RateLimitError, TinyFish

from job_hunt.llm_utils import chat_with_llm
from job_hunt.log import get_logger
from job_hunt.notifier import send_discord, send_telegram
from job_hunt.state_lock import exclusive_scan

logger = get_logger()

STATE_FILE = Path("state/seen_jobs.json")
LAST_SCAN_FILE = Path("state/last_scan.json")
JOB_HISTORY_FILE = Path("state/job_history.json")
COMPANY_STATUS_FILE = Path("state/company_scan_status.json")


class DailyAllowanceExhausted(RuntimeError):
    """TinyFish reported that a daily free allowance is exhausted."""


class IncompleteDiscovery(RuntimeError):
    def __init__(self, jobs: list[dict]):
        super().__init__("Company discovery incomplete; retry this source")
        self.jobs = jobs


def _daily_allowance_exhausted(error: RateLimitError) -> bool:
    try:
        body = error.response.json()
        detail = body.get("error", body)
        return isinstance(detail, dict) and (detail.get("details") or {}).get("reason") == "free_allowance_exhausted"
    except (AttributeError, TypeError, ValueError):
        return False

JOB_URL_RE = re.compile(
    r"/(job|jobs|opening|openings|position|positions|vacancy|vacancies|role|roles|apply)"
    r"/[a-zA-Z0-9_%@.-]{4,}",
    re.IGNORECASE,
)
ATS_JOB_RE = re.compile(
    r"(greenhouse\.io/.+/jobs/\d+"
    r"|lever\.co/[^/]+/[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"
    r"|myworkdayjobs\.com/[^?#]+"
    r"|smartrecruiters\.com/[^/]+/[A-Z0-9]+"
    r"|ashbyhq\.com/[^/]+/[a-f0-9-]{32,})",
    re.IGNORECASE,
)
ATS_LISTING_RE = re.compile(
    r"^https?://(jobs\.lever\.co|boards\.greenhouse\.io|apply\.workable\.com"
    r"|jobs\.smartrecruiters\.com)/[^/?#]+/?(\?.*)?$",
    re.IGNORECASE,
)

DEFAULT_INCLUDED_TITLE_TERMS = [
    "backend engineer",
    "backend developer",
    "nodejs engineer",
    "node.js developer",
    "php developer",
    "php engineer",
    "full stack engineer",
    "full stack developer",
]

DEFAULT_EXCLUDED_TITLE_TERMS = [
    "staff",
    "principal",
    "lead",
    "ml",
    "machine learning",
    "ai engineer",
    "artificial intelligence",
    "java",
    "kotlin",
    "data scientist",
    "data science",
    "deep learning",
]

DEFAULT_EXCLUDED_LOCATION_TERMS = [
    "pakistan",
    "south asia",
    "afghanistan",
    "bangladesh",
    "bhutan",
    "india",
    "maldives",
    "nepal",
    "sri lanka",
]

SCORE_PROMPT = """You are evaluating job postings for a candidate. Output ONLY a JSON array, no other text.

CANDIDATE:
{candidate_profile}

RESUME SUMMARY:
{resume_summary}

JOBS TO SCORE:
{jobs_text}

For each job output:
{{
  "job_number": 1,
  "score": 0-100,
  "title": "extracted job title",
  "stack": "key tech from JD (comma-separated, max 6 items)",
  "location_remote": "location + remote policy",
  "english_working_language": true/false/null,
  "other_language_required": true/false/null,
  "reason": "one sentence why this fits or doesn't fit the candidate",
  "worth_applying": true/false
}}

Scoring: 80-100 near-perfect; 60-79 good fit; 40-59 partial; <40 poor.
Language policy:
- Use null when the working language or language requirements are unknown.
- German, French, or any other additional language is optional unless the JD explicitly says it is required, mandatory, or essential.
- Do not infer a language requirement from the country, city, or office location.
- Set english_working_language=false if the role is conducted in a non-English language or the posting explicitly requires a non-English working language.
- Set other_language_required=true only when a non-English language is explicitly required. Optional or nice-to-have language skills must be false.
- A job is not worth applying to if English is explicitly not the working language or another language is explicitly required. Unknown is not a rejection.
If included titles are provided, only jobs whose title clearly matches one of them should be worth applying.
If excluded titles are provided, any job matching them should be worth applying=false.
If excluded locations are provided, jobs in those locations should be worth applying=false, except explicitly configured remote-location exceptions. An exception does not verify employer location or eligibility.
Otherwise set score low and worth_applying=false even if the description has some overlap.
Set worth_applying=true only if score >= {min_score}.
Include ALL jobs. Output ONLY the JSON array."""

EXPORT_FIELDS = [
    "Company", "Role", "Location", "Application URL",
    "Score (%)", "Stack", "Region", "Reason", "Worth Applying", "Scan Date",
]


def _build_candidate_profile(config: dict) -> str:
    cand = config.get("candidate", {})
    name = cand.get("name", "the candidate")
    profile = cand.get("profile", "")
    seeking = cand.get("seeking", "")
    not_suitable = cand.get("not_suitable", "")
    included_titles = cand.get("included_titles", [])
    excluded_titles = cand.get("excluded_titles", []) or cand.get("blocked_titles", [])
    excluded_locations = cand.get("excluded_locations", []) or cand.get("blocked_locations", [])

    lines = [f"- {name}"]
    if profile:
        lines.append(f"- {profile}")
    if seeking:
        lines.append(f"- Seeking: {seeking}")
    if not_suitable:
        lines.append(f"- NOT suitable: {not_suitable}")
    if included_titles:
        lines.append("- Included titles: " + ", ".join(included_titles))
    if excluded_titles:
        lines.append("- Excluded titles: " + ", ".join(excluded_titles))
    if excluded_locations:
        lines.append("- Excluded locations: " + ", ".join(excluded_locations))
    remote_exceptions = _normalize_terms(cand.get("remote_location_exceptions"))
    if remote_exceptions:
        lines.append("- Remote-location exceptions (eligibility still requires verification): " + ", ".join(remote_exceptions))
    return "\n".join(lines)


def _normalize_terms(values) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    return [str(value).strip() for value in values if str(value).strip()]


def _candidate_included_titles(config: dict) -> list[str]:
    cand = config.get("candidate", {})
    titles = _normalize_terms(cand.get("included_titles"))
    if titles:
        return titles
    search_titles = _normalize_terms(cand.get("search_titles"))
    if search_titles:
        return search_titles
    return DEFAULT_INCLUDED_TITLE_TERMS


def _candidate_excluded_titles(config: dict) -> list[str]:
    cand = config.get("candidate", {})
    titles = _normalize_terms(
        cand.get("excluded_titles")
        or cand.get("blocked_titles")
        or cand.get("exclude_titles")
    )
    if titles:
        return titles
    return DEFAULT_EXCLUDED_TITLE_TERMS


def _candidate_excluded_locations(config: dict) -> list[str]:
    cand = config.get("candidate", {})
    locations = _normalize_terms(
        cand.get("excluded_locations")
        or cand.get("blocked_locations")
        or cand.get("exclude_locations")
    )
    if locations:
        return locations
    return DEFAULT_EXCLUDED_LOCATION_TERMS


def _job_filter_text(job: dict) -> str:
    return "\n".join(
        str(job.get(key, ""))
        for key in ("title", "extracted_title", "company", "location", "snippet", "content", "stack")
    )


def _job_matches_candidate_filters(job: dict, config: dict) -> bool:
    title = "\n".join(str(job.get(key) or "") for key in ("title", "extracted_title"))
    location = str(job.get("location") or "")

    excluded_terms = _candidate_excluded_titles(config)
    if any(_term_in_text(term, title) for term in excluded_terms):
        return False

    excluded_locations = _candidate_excluded_locations(config)
    remote_exceptions = _normalize_terms(config.get("candidate", {}).get("remote_location_exceptions"))
    remote = _term_in_text("remote", location) and not any(_term_in_text(term, location) for term in ("hybrid", "onsite", "on-site"))
    if any(_term_in_text(term, location) and not (remote and any(term.casefold() == item.casefold() for item in remote_exceptions)) for term in excluded_locations):
        return False

    included_titles = _candidate_included_titles(config)
    if included_titles and not any(_term_in_text(term, title) for term in included_titles):
        return False

    return True


def _build_search_query(domain: str, config: dict) -> str:
    titles = _candidate_included_titles(config)
    quoted_titles = " OR ".join(f'"{title}"' for title in titles)
    return f"site:{domain} ({quoted_titles})"


def _company_careers_urls(company: dict) -> list[str]:
    urls: list[str] = []

    primary = company.get("careers_url")
    if isinstance(primary, str) and primary.strip():
        urls.append(primary.strip())

    extra = company.get("careers_urls") or []
    if isinstance(extra, str):
        extra = [extra]
    for url in extra:
        if isinstance(url, str) and url.strip():
            urls.append(url.strip())

    deduped: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def is_job_url(url: str) -> bool:
    return bool(JOB_URL_RE.search(url)) or bool(ATS_JOB_RE.search(url))


def is_ats_listing(url: str) -> bool:
    return bool(ATS_LISTING_RE.match(url))


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"seen_urls": [], "seen_apify_job_ids": []}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    _atomic_json(STATE_FILE, state)


def _atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as out:
            temp_name = out.name
            json.dump(value, out, indent=2)
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def _append_history(jobs: list[dict]) -> None:
    history = json.loads(JOB_HISTORY_FILE.read_text()) if JOB_HISTORY_FILE.exists() else []
    if not isinstance(history, list):
        raise ValueError("Invalid job history; existing file preserved")
    seen = {item.get("url") for item in history if isinstance(item, dict)}
    for job in jobs:
        if job.get("url") and job["url"] not in seen:
            history.append(job)
            seen.add(job["url"])
    _atomic_json(JOB_HISTORY_FILE, history)


def _record_company_status(company: dict, status: str, *, count: int | None = None, stage: str = "") -> None:
    """Record an observed outcome without exposing provider error details."""
    key = str(company.get("careers_url") or company.get("search_domain") or "").strip().casefold().rstrip("/")
    if not key:
        return
    try:
        records = json.loads(COMPANY_STATUS_FILE.read_text()) if COMPANY_STATUS_FILE.exists() else {}
        if not isinstance(records, dict):
            raise ValueError("Company status file is not an object")
        previous = records.get(key) if isinstance(records.get(key), dict) else {}
        now = datetime.now(timezone.utc).isoformat()
        record = {"status": status, "checked_at": now, "last_success": previous.get("last_success", ""),
                  "last_error": previous.get("last_error", ""), "last_error_at": previous.get("last_error_at", ""),
                  "new_jobs": count}
        if status in {"success", "no_new_jobs"}:
            record["last_success"] = now
        else:
            record["last_error"] = stage or "scan"
            record["last_error_at"] = now
        records[key] = record
        _atomic_json(COMPANY_STATUS_FILE, records)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.error("Company status could not be saved: %s", type(exc).__name__)


_FETCH_URL_DELAY = 2.5


def _is_configured_secret(value: str | None) -> bool:
    if not value:
        return False
    return not (value.startswith("YOUR_") or value.startswith("your_") or value.endswith("_here"))


def _as_apify_string(value) -> str:
    """Convert flexible config values to the string fields expected by Apify."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item) for item in value if item)
    return str(value)


def _apify_run_input(config: dict, seen_job_ids: set[str] | None = None) -> dict:
    apify_cfg = config.get("apify_linkedin", {})
    run_input = {
        "title": apify_cfg.get(
            "title",
            "backend engineer OR full stack engineer OR nodejs engineer OR php developer",
        ),
        "location": apify_cfg.get("location", "European Union"),
        "limit": int(apify_cfg.get("limit", 100)),
        "skipEasyApply": bool(apify_cfg.get("skipEasyApply", True)),
        "experienceLevel": apify_cfg.get("experienceLevel", ["3", "4", "5"]),
        "contractType": apify_cfg.get("contractType", ["F", "C"]),
        "remote": apify_cfg.get("remote", ["2", "3"]),
    }
    for key in ("datePosted", "companyName", "companyId", "urlPath", "urlParam", "keywords", "excludeKeywords"):
        if key in apify_cfg:
            value = apify_cfg[key]
            if key in ("keywords", "excludeKeywords"):
                value = _as_apify_string(value)
            run_input[key] = value
    if "datePosted" not in run_input:
        run_input["datePosted"] = "r54000"
    skip_job_ids = set(str(job_id) for job_id in apify_cfg.get("skipJobId", []) if job_id)
    if seen_job_ids:
        skip_job_ids.update(str(job_id) for job_id in seen_job_ids if job_id)
    if skip_job_ids:
        run_input["skipJobId"] = sorted(skip_job_ids)
    return run_input


def _first_present(item: dict, keys: list[str], default: str = "") -> str:
    for key in keys:
        value = item.get(key)
        if value:
            return str(value)
    return default


def _unwrap_redirect_url(url: str) -> str:
    """Return the destination from a search-engine redirect URL when present."""
    if not isinstance(url, str):
        return ""

    candidate = url.strip()
    parsed = urlsplit(candidate)
    if parsed.path.rstrip("/") not in {"/url", "/link"}:
        return candidate

    params = parse_qs(parsed.query)
    for key in ("q", "url", "u", "uddg"):
        target = params.get(key, [""])[0].strip()
        if urlsplit(target).scheme in {"http", "https"}:
            return target
    return candidate


def _application_url(job: dict) -> str:
    """Select the direct application URL, falling back to the job posting URL."""
    return _unwrap_redirect_url(job.get("apply_url") or job.get("url") or "")


def _value_from_mapping_or_object(source, *names):
    for name in names:
        if isinstance(source, dict) and source.get(name):
            return source[name]
        value = getattr(source, name, None)
        if value:
            return value
    return None


def _telegram_configured(config: dict) -> bool:
    tg = config.get("telegram", {})
    return _is_configured_secret(tg.get("token")) and _is_configured_secret(tg.get("chat_id"))


def _term_in_text(term: str, text: str) -> bool:
    term = term.strip()
    if not term:
        return False
    if re.fullmatch(r"[A-Za-z0-9+#]+", term):
        pattern = rf"(?<![A-Za-z0-9+#]){re.escape(term)}(?![A-Za-z0-9+#])"
        return bool(re.search(pattern, text, re.IGNORECASE))
    return term.lower() in text.lower()


def _matches_apify_keyword_filters(job: dict, apify_cfg: dict) -> bool:
    text = "\n".join(
        str(job.get(key, ""))
        for key in ("title", "company", "location", "snippet", "content", "stack")
    )
    exclude_keywords = [str(k) for k in apify_cfg.get("excludeKeywords", []) if k]
    if any(_term_in_text(term, text) for term in exclude_keywords):
        return False

    keywords = [str(k) for k in apify_cfg.get("keywords", []) if k]
    if keywords and not any(_term_in_text(term, text) for term in keywords):
        return False
    return True


def _parse_application_count(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().lower()
    upper_bound_match = re.search(
        r"(be among the first|fewer than|less than|under|no more than)\s+(\d+)\s+applicants?",
        text,
    )
    if upper_bound_match:
        # LinkedIn often shows "Be among the first 25 applicants" or similar
        # wording when the true count is below the displayed threshold.
        upper_bound = int(upper_bound_match.group(2))
        return max(0, upper_bound - 1)

    match = re.search(r"(\d+)", text)
    return int(match.group(1)) if match else None


def _parse_posted_date(item: dict) -> datetime | None:
    raw = item.get("postedDate") or item.get("posted_date")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    posted_time_ago = str(item.get("postedTimeAgo") or item.get("posted_time_ago") or "").strip().lower()
    if not posted_time_ago:
        return None
    match = re.search(r"(\d+)\s*(minute|hour|day|week|month|year)s?\s+ago", posted_time_ago)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2)
    delta_kwargs = {
        "minute": {"minutes": amount},
        "hour": {"hours": amount},
        "day": {"days": amount},
        "week": {"weeks": amount},
        "month": {"days": amount * 30},
        "year": {"days": amount * 365},
    }[unit]
    return datetime.now(UTC) - timedelta(**delta_kwargs)


def _matches_apify_freshness_and_applicant_limits(item: dict, apify_cfg: dict) -> bool:
    max_applicants = int(apify_cfg.get("maxApplicants", 20))
    applicant_count = _parse_application_count(item.get("applicationsCount"))
    if applicant_count is not None and applicant_count >= max_applicants:
        return False

    max_age_hours = int(apify_cfg.get("maxAgeHours", 15))
    posted_dt = _parse_posted_date(item)
    if posted_dt is not None:
        age_hours = (datetime.now(UTC) - posted_dt).total_seconds() / 3600
        if age_hours > max_age_hours:
            return False

    return True


def _normalize_apify_job(item: dict) -> dict | None:
    url = _unwrap_redirect_url(
        _first_present(item, ["url", "jobUrl", "job_url", "link", "applyUrl", "apply_url"])
    )
    title = _first_present(item, ["title", "jobTitle", "job_title", "position"])
    company = _first_present(item, ["companyName", "company", "company_name"], "LinkedIn")
    location = _first_present(item, ["location", "jobLocation", "job_location"], "LinkedIn")
    description = _first_present(item, ["description", "jobDescription", "job_description", "text"])
    apply_url = _unwrap_redirect_url(_first_present(item, ["applyUrl", "apply_url"]))

    if not url or not title:
        return None

    metadata = [
        f"Experience level: {item.get('experienceLevel')}" if item.get("experienceLevel") else "",
        f"Contract type: {item.get('contractType')}" if item.get("contractType") else "",
        f"Work type: {item.get('workType')}" if item.get("workType") else "",
        f"Sector: {item.get('sector')}" if item.get("sector") else "",
        f"Posted: {item.get('postedDate') or item.get('postedTimeAgo')}" if item.get("postedDate") or item.get("postedTimeAgo") else "",
        f"Applications: {item.get('applicationsCount')}" if item.get("applicationsCount") else "",
        f"Apply type: {item.get('applyType')}" if item.get("applyType") else "",
    ]
    content = "\n".join([line for line in metadata if line] + ([description] if description else []))

    return {
        "url": url,
        "title": title,
        "snippet": description[:500],
        "content": content[:3000],
        "company": company,
        "company_url": _first_present(item, ["companyUrl", "company_url"]),
        "location": location,
        "linkedin_id": _first_present(item, ["id"]),
        "posted_date": _first_present(item, ["postedDate", "posted_date"]),
        "apply_url": apply_url,
        "apply_type": _first_present(item, ["applyType", "apply_type"]),
        "contract_type": _first_present(item, ["contractType", "contract_type"]),
        "experience_level": _first_present(item, ["experienceLevel", "experience_level"]),
        "region": "LinkedIn",
        "source": "apify_linkedin",
    }


def fetch_apify_linkedin_jobs(config: dict, seen_urls: set, seen_job_ids: set | None = None) -> list[dict]:
    apify_cfg = config.get("apify_linkedin", {})
    if not apify_cfg.get("enabled", False):
        return []

    token = config.get("apify_api_token")
    if not _is_configured_secret(token):
        raise RuntimeError("Apify LinkedIn source enabled but API token is not configured")

    try:
        from apify_client import ApifyClient
    except ImportError:
        raise RuntimeError("Apify LinkedIn source requires apify-client")

    actor_id = apify_cfg.get("actor_id", "valig/linkedin-jobs-scraper")
    run_input = _apify_run_input(config, seen_job_ids)
    logger.info(
        "Apify LinkedIn: running %s for %r in %r (limit=%s, skipJobId=%s)",
        actor_id,
        run_input["title"],
        run_input["location"],
        run_input["limit"],
        len(run_input.get("skipJobId", [])),
    )

    try:
        client = ApifyClient(token)
        # Disable Apify's redirected log streaming here. The client spawns a background
        # thread for streamed logs by default, and that thread can emit noisy timeout
        # tracebacks even when the actor run itself succeeds.
        timeout_seconds = int(apify_cfg.get("run_timeout_seconds", 900))
        if not 60 <= timeout_seconds <= 3600:
            raise ValueError("Apify run_timeout_seconds must be between 60 and 3600")
        run = client.actor(actor_id).call(run_input=run_input, logger=None,
                                          run_timeout=timedelta(seconds=timeout_seconds))
        status = _value_from_mapping_or_object(run, "status")
        if status and str(status).upper() != "SUCCEEDED":
            raise RuntimeError(f"Apify actor ended with status {status}")
        dataset_id = _value_from_mapping_or_object(run, "defaultDatasetId", "default_dataset_id")
        if not dataset_id:
            raise RuntimeError("Apify LinkedIn run finished without a dataset id")
        dataset_items = client.dataset(dataset_id).list_items()
        items = _value_from_mapping_or_object(dataset_items, "items") or []
    except Exception as e:
        logger.error("Apify fetch failed (%s): %s", type(e).__name__, str(e)[:300])
        raise RuntimeError("Apify LinkedIn fetch failed") from e

    jobs: list[dict] = []
    seen_job_ids = seen_job_ids or set()
    for item in items:
        job = _normalize_apify_job(item)
        if (
            job
            and job["url"] not in seen_urls
            and job.get("linkedin_id") not in seen_job_ids
            and _matches_apify_keyword_filters(job, apify_cfg)
            and _matches_apify_freshness_and_applicant_limits(item, apify_cfg)
        ):
            jobs.append(job)
    logger.info("Apify LinkedIn: %d new job(s) from %d dataset item(s)", len(jobs), len(items))
    return jobs


def _score_and_publish_jobs(
    jobs: list[dict],
    resume: str,
    config: dict,
    *,
    source_label: str,
    state: dict | None = None,
    seen_urls: set[str] | None = None,
    seen_apify_job_ids: set[str] | None = None,
    all_scored_jobs: list[dict] | None = None,
    errors: list[str] | None = None,
    min_score: int = 55,
    top_n: int = 5,
    discord_configured: bool = False,
    discord_webhook: str | None = None,
) -> list[dict]:
    if not jobs:
        return []

    logger.info("%s: scoring %d job(s)...", source_label, len(jobs))
    try:
        scored: list[dict] = []
        for i in range(0, len(jobs), 10):
            batch = jobs[i: i + 10]
            logger.debug("%s: scoring batch %d (%d jobs)...", source_label, i // 10 + 1, len(batch))
            scored.extend(score_jobs(batch, resume, {**config, "_raise_scoring_errors": True}))
    except Exception as score_err:
        logger.error("%s scoring failed: %s", source_label, score_err)
        if errors is not None:
            errors.append(f"⚠️ Scoring failed for {source_label}: {score_err}")
        return []

    for job in scored:
        job["scan_date"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        _append_history(scored)
    except Exception as err:
        logger.error("%s: history save failed: %s", source_label, err)
        if errors is not None:
            errors.append(f"⚠️ History save failed for {source_label}")
        return []
    if seen_urls is not None:
        seen_urls.update(j["url"] for j in jobs if j.get("url"))
    if seen_apify_job_ids is not None:
        seen_apify_job_ids.update(j["linkedin_id"] for j in jobs if j.get("linkedin_id"))
    if state is not None and (seen_urls is not None or seen_apify_job_ids is not None):
        if seen_urls is not None:
            state["seen_urls"] = list(seen_urls)
        if seen_apify_job_ids is not None:
            state["seen_apify_job_ids"] = list(seen_apify_job_ids)
        save_state(state)

    if scored:
        if all_scored_jobs is not None:
            all_scored_jobs.extend(scored)
        titles = [j.get("extracted_title") or j.get("title", "?") for j in scored[:3]]
        logger.info(
            "%s: %d job(s) saved: %s%s",
            source_label,
            len(scored),
            ", ".join(titles),
            " ..." if len(scored) > 3 else "",
        )
        discord_jobs = sorted(
            [j for j in scored if j.get("score", 0) >= min_score],
            key=lambda x: x.get("score", 0),
            reverse=True,
        )[:top_n]
        if discord_configured and discord_jobs and discord_webhook:
            date_str = datetime.now().strftime("%d %b %Y")
            sent = send_discord(discord_webhook, format_discord_message(discord_jobs, date_str))
            if sent:
                logger.info("%s: Discord notification sent for scored jobs.", source_label)
            else:
                logger.warning("%s: Discord send failed for scored jobs.", source_label)
    return scored


@exclusive_scan
def run_apify_scan(config: dict) -> bool:
    scan_start = time.time()
    logger.info("=== Apify LinkedIn scan started ===")
    logger.info("Candidate: %s", config.get("candidate", {}).get("name", "unknown"))
    logger.info("Min score: %s | Top N: %s", config.get("candidate", {}).get("min_score", 55), config.get("candidate", {}).get("top_n", 5))

    min_score = config.get("candidate", {}).get("min_score", 55)
    top_n = config.get("candidate", {}).get("top_n", 5)
    discord = config.get("discord", {})
    discord_webhook = discord.get("webhook_url")
    discord_configured = bool(discord_webhook)

    resume_path = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md"))
    resume = resume_path.read_text()
    logger.debug(f"Resume loaded: {resume_path} ({len(resume)} chars)")

    state = load_state()
    seen_urls: set = set(state.get("seen_urls", []))
    seen_apify_job_ids: set = set(state.get("seen_apify_job_ids", []))
    logger.info(
        "State loaded — %d previously seen URLs, %d Apify LinkedIn job IDs",
        len(seen_urls),
        len(seen_apify_job_ids),
    )

    all_scored_jobs: list[dict] = []
    errors: list[str] = []

    try:
        if not config.get("apify_linkedin", {}).get("enabled", False):
            raise RuntimeError("Apify LinkedIn source is disabled")
        apify_jobs = fetch_apify_linkedin_jobs(config, seen_urls, seen_apify_job_ids)
    except Exception as err:
        logger.error("Apify source failed: %s", err)
        errors.append("⚠️ Apify source unavailable; results may be incomplete")
        apify_jobs = []
    _score_and_publish_jobs(
        apify_jobs,
        resume,
        config,
        source_label="Apify LinkedIn",
        state=state,
        seen_urls=seen_urls,
        seen_apify_job_ids=seen_apify_job_ids,
        all_scored_jobs=all_scored_jobs,
        errors=errors,
        min_score=min_score,
        top_n=top_n,
        discord_configured=discord_configured,
        discord_webhook=discord_webhook,
    )

    state["seen_urls"] = list(seen_urls)
    state["seen_apify_job_ids"] = list(seen_apify_job_ids)
    if not errors:
        state["last_scan"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    logger.debug("State saved")

    scan_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for job in all_scored_jobs:
        job["scan_date"] = scan_date

    LAST_SCAN_FILE.parent.mkdir(exist_ok=True)
    if not errors:
        _atomic_json(LAST_SCAN_FILE, all_scored_jobs)
    logger.debug("Last scan %s: %d total jobs → %s", "preserved after failure" if errors else "saved", len(all_scored_jobs), LAST_SCAN_FILE)


    elapsed = time.time() - scan_start
    top_jobs = sorted([j for j in all_scored_jobs if j.get("score", 0) >= min_score], key=lambda x: x.get("score", 0), reverse=True)[:top_n]
    if errors:
        logger.warning("Apify LinkedIn scan incomplete: %d errors, %d matches saved", len(errors), len(all_scored_jobs))
    else:
        logger.info(
            f"=== Apify LinkedIn scan complete — {len(all_scored_jobs)} jobs found, {len(top_jobs)} top matches "
            f"({elapsed / 60:.1f} min) ==="
        )
    if errors:
        logger.info("Apify LinkedIn scan recorded %d error(s).", len(errors))

    csv_path = _export_to_csv(all_scored_jobs, "apify scan results") if all_scored_jobs else None
    date_str = datetime.now().strftime("%d %b %Y")
    tg = config.get("telegram", {})
    telegram_configured = _telegram_configured(config)

    if errors and telegram_configured:
        error_msg = f"<b>Apify Job Hunt Errors — {date_str}</b>\n" + "\n".join(errors)
        send_telegram(tg["token"], tg["chat_id"], error_msg)

    if not top_jobs and errors:
        logger.warning("Apify scan incomplete; no empty-result notification will be sent.")
        return False
    if not top_jobs:
        logger.info("No matching Apify jobs found today.")
        if telegram_configured:
            msg = f"<b>Apify Job Hunt — {date_str}</b>\nNo new matches today."
            send_telegram(tg["token"], tg["chat_id"], msg)
        return True
    logger.info("Apify CSV saved: %s", csv_path)

    msg = format_telegram_message(top_jobs, date_str)
    logger.info("\n" + msg)
    if telegram_configured:
        sent = send_telegram(tg["token"], tg["chat_id"], msg)
        if sent:
            logger.info(f"Apify Telegram notification sent. Results also saved to CSV: {csv_path}")
        else:
            logger.warning(f"Apify Telegram send failed — results saved to CSV: {csv_path}")
    else:
        logger.info(f"Apify Telegram not configured — results saved to CSV: {csv_path}")
    return not errors


def _fetch_with_ratelimit(tf: TinyFish, urls: list[str], **kwargs):
    for attempt in range(2):
        try:
            resp = tf.fetch.get_contents(urls, **kwargs)
            for error in getattr(resp, "errors", []) or []:
                logger.warning("TinyFish fetch failed for %s: %s",
                               getattr(error, "url", "unknown URL"),
                               getattr(error, "error", "unknown error"))
            time.sleep(len(urls) * _FETCH_URL_DELAY)
            return resp
        except RateLimitError as exc:
            if _daily_allowance_exhausted(exc):
                raise DailyAllowanceExhausted("TinyFish daily fetch allowance exhausted") from exc
            logger.warning("Fetch rate-limited — waiting 65s before retry...")
            time.sleep(65)
        except Exception as e:
            logger.error(f"Fetch error for {urls[:1]}: {e}")
            time.sleep(len(urls) * _FETCH_URL_DELAY)
            return None
    return None


def _fetch_links(tf: TinyFish, urls: list[str]) -> dict[str, list[str]]:
    result = {}
    for i in range(0, len(urls), 10):
        batch = urls[i: i + 10]
        resp = _fetch_with_ratelimit(tf, batch, format="markdown", links=True)
        if resp:
            for r in resp.results:
                result[r.url] = r.links
    return result


def discover_job_urls(tf: TinyFish, company: dict, seen_urls: set, config: dict) -> list[dict]:
    found_urls: set[str] = set()
    incomplete = False

    for careers_url in _company_careers_urls(company):
        logger.debug(f"  [{company['name']}] Fetching careers page: {careers_url}")
        resp = _fetch_with_ratelimit(tf, [careers_url], format="markdown", links=True)
        if not resp or not resp.results:
            incomplete = True
        if resp and resp.results:
            links = resp.results[0].links
            normalized_links = {_unwrap_redirect_url(link) for link in links}
            direct = [link for link in normalized_links if is_job_url(link) and link not in seen_urls]
            ats_pages = list({link for link in normalized_links if is_ats_listing(link)})
            found_urls.update(direct)
            logger.debug(f"  [{company['name']}] Careers page: {len(direct)} direct job links, {len(ats_pages)} ATS listing pages")

            if ats_pages:
                logger.debug(f"  [{company['name']}] Expanding {len(ats_pages)} ATS listing page(s)...")
                ats_link_map = _fetch_links(tf, ats_pages[:5])
                if len(ats_link_map) < len(ats_pages[:5]):
                    incomplete = True
                ats_jobs = 0
                for page_links in ats_link_map.values():
                    for link in page_links:
                        normalized_link = _unwrap_redirect_url(link)
                        if is_job_url(normalized_link) and normalized_link not in seen_urls:
                            found_urls.add(normalized_link)
                            ats_jobs += 1
                logger.debug(f"  [{company['name']}] ATS expansion: {ats_jobs} additional job links")

    query = _build_search_query(company["search_domain"], config)
    logger.debug(f"  [{company['name']}] Search query: {query}")
    for attempt in range(2):
        try:
            resp = tf.search.query(query, language="en")
            search_new = 0
            for r in resp.results:
                normalized_url = _unwrap_redirect_url(r.url)
                if is_job_url(normalized_url) and normalized_url not in seen_urls:
                    found_urls.add(normalized_url)
                    search_new += 1
            logger.debug(f"  [{company['name']}] Search: {len(resp.results)} results, {search_new} new job URLs")
            time.sleep(13)
            break
        except RateLimitError as exc:
            if _daily_allowance_exhausted(exc):
                raise DailyAllowanceExhausted("TinyFish daily search allowance exhausted") from exc
            logger.warning(f"  [{company['name']}] Search rate-limited — waiting 60s...")
            if attempt == 1:
                incomplete = True
            time.sleep(62)
        except Exception as e:
            logger.error(f"  [{company['name']}] Search error: {e}")
            incomplete = True
            time.sleep(13)
            break

    new = [
        {
            "url": u,
            "title": u.split("/")[-1].replace("-", " ").title(),
            "snippet": "",
            "company": company["name"],
            "location": company["location"],
            "region": company["region"],
        }
        for u in found_urls
    ]
    if incomplete:
        raise IncompleteDiscovery(new)
    return new


def fetch_job_details(tf: TinyFish, jobs: list[dict]) -> list[dict]:
    enriched = []
    for i in range(0, len(jobs), 10):
        batch = jobs[i: i + 10]
        urls = [j["url"] for j in batch]
        logger.debug(f"  Fetching details for {len(batch)} job(s): {[j['title'][:40] for j in batch]}")
        resp = _fetch_with_ratelimit(tf, urls, format="markdown")
        if not resp:
            raise RuntimeError("Job detail fetch failed; jobs remain retryable")
        fetched = {r.url: r for r in resp.results}
        for job in batch:
            r = fetched.get(job["url"])
            if r and r.text:
                job["content"] = r.text[:3000]
                job["title"] = r.title or job["title"]
                logger.debug(f"    Fetched '{job['title']}' — {len(r.text)} chars")
            else:
                raise RuntimeError("Job detail fetch incomplete; jobs remain retryable")
            enriched.append(job)
    return enriched


def _parse_score_response(raw: str, expected: int, strict: bool) -> list[dict]:
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\[", raw):
        try:
            scored, _ = decoder.raw_decode(raw, match.start())
        except ValueError:
            continue
        if not isinstance(scored, list) or not all(isinstance(item, dict) for item in scored):
            continue
        numbers = [item.get("job_number") for item in scored]
        if strict and sorted(numbers, key=str) != sorted(range(1, expected + 1), key=str):
            continue
        return scored
    raise ValueError("LLM returned invalid or incomplete job scores")


def score_jobs(jobs: list[dict], resume: str, config: dict) -> list[dict]:
    if not jobs:
        return []

    filtered_jobs = [job for job in jobs if _job_matches_candidate_filters(job, config)]
    skipped_jobs = len(jobs) - len(filtered_jobs)
    if skipped_jobs:
        logger.debug("  Filtered out %d job(s) by title rules before scoring", skipped_jobs)
    if not filtered_jobs:
        return []

    jobs_text = "\n\n".join(
        f"JOB {i + 1}:\nCompany: {j['company']} | Location: {j['location']}\n"
        f"Title: {j['title']}\nURL: {j['url']}\n"
        f"Content:\n{j.get('content', j.get('snippet', ''))[:1500]}"
        for i, j in enumerate(filtered_jobs)
    )

    min_score = config.get("candidate", {}).get("min_score", 55)
    candidate_profile = _build_candidate_profile(config)

    prompt = SCORE_PROMPT.format(
        candidate_profile=candidate_profile,
        resume_summary=resume[:2500],
        jobs_text=jobs_text,
        min_score=min_score,
    )

    logger.debug(f"  Scoring {len(jobs)} job(s) via LLM (min_score={min_score})...")
    t0 = time.time()
    try:
        for attempt in range(2):
            raw = chat_with_llm(config, messages=[{"role": "user", "content": prompt}], temperature=0.1)
            try:
                scored = _parse_score_response(raw, len(filtered_jobs), bool(config.get("_raise_scoring_errors")))
                break
            except ValueError:
                if attempt:
                    raise
                logger.warning("Invalid scoring response; retrying the batch once")
        elapsed = time.time() - t0
        logger.debug(f"  LLM scoring complete in {elapsed:.1f}s — {len(scored)} results parsed")
    except Exception as e:
        logger.error(f"  Scoring error: {e}")
        if config.get("_raise_scoring_errors"):
            raise RuntimeError("Scoring failed; jobs remain retryable") from e
        return []

    results = []
    for item in scored:
        score = item.get("score", 0)
        title = item.get("title", "?")
        reason = item.get("reason", "")
        worth = item.get("worth_applying", False)
        english_working_language = item.get("english_working_language")
        other_language_required = item.get("other_language_required")
        if english_working_language is False or other_language_required is True:
            worth = False
            logger.debug("    Skipping %s - English working language policy not met", title)
        logger.debug(f"    [{score:3d}] {title} — {reason[:80]}")
        if not worth:
            continue
        idx = item.get("job_number", 0) - 1
        if 0 <= idx < len(filtered_jobs):
            job = filtered_jobs[idx].copy()
            job.update(
                {
                    "score": score,
                    "extracted_title": title,
                    "stack": item.get("stack", ""),
                    "location_remote": item.get("location_remote", job["location"]),
                    "english_working_language": english_working_language,
                    "other_language_required": other_language_required,
                    "reason": reason,
                }
            )
            results.append(job)

    passing = len(results)
    logger.debug(f"  {passing}/{len(scored)} jobs passed min_score threshold")
    return sorted(results, key=lambda x: x["score"], reverse=True)


def format_telegram_message(top_jobs: list[dict], date_str: str) -> str:
    lines = [f"<b>Job Hunt — {date_str}</b>", f"<i>{len(top_jobs)} matches found</i>\n"]
    for i, job in enumerate(top_jobs, 1):
        lines.append(
            f"<b>#{i}</b> | {job['company']} | {job.get('extracted_title', job['title'])}\n"
            f"📍 {job.get('location_remote', job['location'])}\n"
            f"🔧 {job.get('stack', 'N/A')}\n"
            f"✅ {job.get('reason', '')}\n"
            f"<a href=\"{_application_url(job)}\">Apply</a>\n"
        )
    lines.append('Reply "apply to #N" to draft application.')
    return "\n".join(lines)


def format_discord_message(jobs: list[dict], date_str: str) -> str:
    lines = [f"**Job Hunt - {date_str}**", f"*{len(jobs)} scored match(es)*", ""]
    for i, job in enumerate(jobs, 1):
        lines.extend(
            [
                f"**#{i}** | {job['company']} | {job.get('extracted_title', job['title'])}",
                f"Score: {job.get('score', '?')}/100",
                f"Location: {job.get('location_remote', job['location'])}",
                f"Stack: {job.get('stack', 'N/A')}",
                f"Reason: {job.get('reason', '')}",
                f"[Apply]({_application_url(job)})",
                "",
            ]
        )
    return "\n".join(lines).strip()


def _export_to_csv(jobs: list[dict], label: str) -> Path:
    date_str = datetime.now().strftime("%Y-%m-%d")
    out_path = Path("output") / f"jobs_{date_str}.csv"
    out_path.parent.mkdir(exist_ok=True)

    def _row(j: dict) -> dict:
        worth = j.get("worth_applying")
        return {
            "Company": j.get("company", ""),
            "Role": j.get("extracted_title") or j.get("title", ""),
            "Location": j.get("location_remote") or j.get("location", ""),
            "Application URL": j.get("url", ""),
            "Score (%)": j.get("score", ""),
            "Stack": j.get("stack", ""),
            "Region": j.get("region", ""),
            "Reason": j.get("reason", ""),
            "Worth Applying": "Yes" if worth else ("No" if worth is False else ""),
            "Scan Date": j.get("scan_date", ""),
        }

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        for j in jobs:
            writer.writerow(_row(j))

    logger.info(f"Results exported to CSV ({label}): {out_path}")
    return out_path


@exclusive_scan
def run_scan(config: dict, companies: list[dict]) -> bool:
    scan_start = time.time()
    total = len(companies)

    # Randomise scan order so no single company always goes first (and gets the
    # full wait if the run is interrupted early). A fixed `scan_seed` in config
    # makes the order reproducible for debugging; absent it, a fresh shuffle
    # every run. The seed is logged so a problematic run can be replayed.
    companies = list(companies)
    seed = config.get("scan_seed")
    rng = random.Random(seed) if seed is not None else random.Random()
    rng.shuffle(companies)
    logger.info(f"=== Scan started — {total} companies to check ===")
    if seed is not None:
        logger.info(f"Scan order seeded with scan_seed={seed} (reproducible)")
    else:
        logger.info("Scan order randomised (no scan_seed set — fresh shuffle)")
    logger.info(f"Candidate: {config.get('candidate', {}).get('name', 'unknown')}")
    logger.info(f"Min score: {config.get('candidate', {}).get('min_score', 55)} | Top N: {config.get('candidate', {}).get('top_n', 5)}")
    provider = (config.get("llm_provider") or "openrouter").lower()
    model_by_provider = {
        "openrouter": config.get("openrouter_model", "default"),
        "deepseek": config.get("deepseek_model", "default"),
        "huggingface": config.get("huggingface_model", "default"),
        "anthropic": config.get("anthropic_model", "default"),
        "claude_cli": config.get("claude_cli_model") or "claude default",
    }
    logger.info(f"LLM provider: {provider} | Model: {model_by_provider.get(provider, 'default')}")

    try:
        tf = TinyFish(api_key=config["tinyfish_api_key"])
        logger.debug("TinyFish client initialised")
    except Exception as e:
        logger.error(f"TinyFish init error: {e}")
        return False

    resume_path = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md"))
    resume = resume_path.read_text()
    logger.debug(f"Resume loaded: {resume_path} ({len(resume)} chars)")

    min_score = config.get("candidate", {}).get("min_score", 55)
    top_n = config.get("candidate", {}).get("top_n", 5)
    discord = config.get("discord", {})
    discord_webhook = discord.get("webhook_url")
    discord_configured = bool(discord_webhook)

    state = load_state()
    seen_urls: set = set(state.get("seen_urls", []))
    seen_apify_job_ids: set = set(state.get("seen_apify_job_ids", []))
    logger.info(
        f"State loaded — {len(seen_urls)} previously seen URLs, "
        f"{len(seen_apify_job_ids)} Apify LinkedIn job IDs"
    )

    all_scored_jobs: list[dict] = []
    errors: list[str] = []
    companies_scanned = 0
    companies_with_jobs = 0

    for idx, company in enumerate(companies, 1):
        logger.info(f"[{idx}/{total}] Scanning {company['name']}...")
        stage = "discovery"
        try:
            partial_discovery = False
            try:
                new_jobs = discover_job_urls(tf, company, seen_urls, config)
            except IncompleteDiscovery as exc:
                partial_discovery = True
                new_jobs = exc.jobs
                errors.append(f"⚠️ {company['name']}: {exc}")
                _record_company_status(company, "failed", stage="discovery")
                logger.warning("  Discovery incomplete; processing %d found job(s)", len(new_jobs))
            if not new_jobs:
                if partial_discovery:
                    continue
                logger.info("  No new job URLs found")
                _record_company_status(company, "no_new_jobs", count=0)
                companies_scanned += 1
                continue

            logger.info(f"  {len(new_jobs)} new job URL(s) — fetching details...")
            stage = "details"
            new_jobs = fetch_job_details(tf, new_jobs)
            logger.info(f"  Scoring {len(new_jobs)} job(s)...")
            stage = "scoring"
            scored: list[dict] = []
            try:
                for i in range(0, len(new_jobs), 10):
                    batch = new_jobs[i: i + 10]
                    logger.debug(f"  Scoring batch {i // 10 + 1} ({len(batch)} jobs)...")
                    batch_scored = score_jobs(batch, resume, {**config, "_raise_scoring_errors": True})
                    scored.extend(batch_scored)
            except Exception as score_err:
                logger.error(f"  Scoring failed: {score_err}")
                errors.append(f"⚠️ Scoring failed for {company['name']}: {score_err}")
                _record_company_status(company, "failed", stage=stage)
                continue

            for job in scored:
                job["scan_date"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            stage = "persistence"
            _append_history(scored)
            seen_urls.update(j["url"] for j in new_jobs)
            state["seen_urls"] = list(seen_urls)
            save_state(state)
            if not partial_discovery:
                _record_company_status(company, "success", count=len(new_jobs))

            if scored:
                all_scored_jobs.extend(scored)
                companies_with_jobs += 1
                titles = [j.get("extracted_title") or j.get("title", "?") for j in scored[:3]]
                logger.info(f"  {len(scored)} job(s) saved: {', '.join(titles)}{' ...' if len(scored) > 3 else ''}")
                discord_jobs = sorted(
                    [j for j in scored if j.get("score", 0) >= min_score],
                    key=lambda x: x.get("score", 0),
                    reverse=True,
                )[:top_n]
                if discord_configured and discord_jobs:
                    date_str = datetime.now().strftime("%d %b %Y")
                    sent = send_discord(discord_webhook, format_discord_message(discord_jobs, date_str))
                    if sent:
                        logger.info("  Discord notification sent for scored jobs.")
                    else:
                        logger.warning("  Discord send failed for scored jobs.")

            if not partial_discovery:
                companies_scanned += 1

        except DailyAllowanceExhausted as company_err:
            errors.append(f"⚠️ {company_err}; remaining companies were not checked")
            logger.warning("%s; stopping the scan without marking remaining companies checked", company_err)
            _record_company_status(company, "failed", stage="daily_allowance_exhausted")
            break
        except Exception as company_err:
            msg = f"❌ {company['name']}: {company_err}"
            errors.append(msg)
            logger.error(f"  Company scan failed: {company_err}")
            _record_company_status(company, "failed", stage=stage)
            continue

    state["seen_urls"] = list(seen_urls)
    state["seen_apify_job_ids"] = list(seen_apify_job_ids)
    if not errors:
        state["last_scan"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    logger.debug("State saved")

    top_jobs = sorted(
        [j for j in all_scored_jobs if j.get("score", 0) >= min_score],
        key=lambda x: x.get("score", 0), reverse=True
    )[:top_n]

    scan_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for job in all_scored_jobs:
        job["scan_date"] = scan_date

    LAST_SCAN_FILE.parent.mkdir(exist_ok=True)
    if not errors:
        _atomic_json(LAST_SCAN_FILE, all_scored_jobs)
    logger.debug(f"Last scan saved: {len(all_scored_jobs)} total jobs → {LAST_SCAN_FILE}")


    elapsed = time.time() - scan_start
    if errors:
        logger.warning("Scan incomplete: %d/%d companies completed, %d errors, %d matches saved", companies_scanned, total, len(errors), len(all_scored_jobs))
    else:
        logger.info(
            f"=== Scan complete — {companies_scanned}/{total} companies, "
            f"{len(all_scored_jobs)} jobs found, {len(top_jobs)} top matches "
            f"({elapsed / 60:.1f} min) ==="
        )

    if top_jobs:
        logger.info("Top matches:")
        for j in top_jobs:
            logger.info(f"  [{j.get('score', '?'):3}] {j.get('extracted_title') or j.get('title')} @ {j['company']} — {j.get('reason', '')[:80]}")

    date_str = datetime.now().strftime("%d %b %Y")
    tg = config.get("telegram", {})
    telegram_configured = _telegram_configured(config)

    # Always persist results to CSV when there are scored jobs ? this is the
    # durable record regardless of whether Telegram or Discord is configured.
    csv_path = _export_to_csv(all_scored_jobs, "scan results") if all_scored_jobs else None

    if errors and telegram_configured:
        error_msg = f"<b>Job Hunt Errors ? {date_str}</b>\n" + "\n".join(errors)
        send_telegram(tg["token"], tg["chat_id"], error_msg)

    if not top_jobs and errors:
        logger.warning("Scan incomplete; no empty-result notification will be sent.")
        return False
    if not top_jobs:
        logger.info("No matching jobs found today.")
        if telegram_configured:
            msg = f"<b>Job Hunt ? {date_str}</b>\nNo new matches today."
            send_telegram(tg["token"], tg["chat_id"], msg)
        return True

    msg = format_telegram_message(top_jobs, date_str)
    logger.info("\n" + msg)

    # Telegram is an optional notification on top of the CSV. When it's not
    # configured we simply skip it ? no error, the CSV already holds the results.
    if telegram_configured:
        sent = send_telegram(tg["token"], tg["chat_id"], msg)
        if sent:
            logger.info(f"Telegram notification sent. Results also saved to CSV: {csv_path}")
        else:
            logger.warning(f"Telegram send failed ? results saved to CSV: {csv_path}")
    else:
        logger.info(f"Telegram not configured ? results saved to CSV: {csv_path}")
        logger.info("Add telegram.token and telegram.chat_id to config.json to enable notifications.")
    return not errors
