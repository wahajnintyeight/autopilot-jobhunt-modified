import csv
import json
import random
import re
import time
from datetime import UTC, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tinyfish import RateLimitError, TinyFish

from job_hunt.llm_utils import chat_with_llm
from job_hunt.log import get_logger
from job_hunt.notifier import send_discord, send_telegram
from job_hunt.scanner_filters import (
    ATS_JOB_RE,
    ATS_LISTING_RE,
    JOB_URL_RE,
    SCORE_PROMPT,
    DiscoveryError,
    _blocked_response,
    _build_candidate_profile,
    _build_search_query,
    _job_matches_candidate_filters,
    _parse_application_count,
    _term_in_text,
    apify_page_incomplete,
    prepare_apify_jobs,
)
from job_hunt.scanner_storage import (
    exclusive_scan,
    new_csv_file,
    pending_company_jobs,
    pending_jobs,
    save_results,
    update_source_status,
    write_json,
)

logger = get_logger()

STATE_FILE = Path("state/seen_jobs.json")
LAST_SCAN_FILE = Path("state/last_scan.json")
JOB_HISTORY_FILE = Path("state/job_history.json")

EXPORT_FIELDS = [
    "Company", "Role", "Location", "Application URL",
    "Score (%)", "Stack", "Region", "Reason", "Worth Applying", "Scan Date", "Source", "Source URL",
]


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
    write_json(STATE_FILE, state)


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
    url = job.get("apply_url") or job.get("url") or ""
    return url if job.get("source") == "himalayas" else _unwrap_redirect_url(url)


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

    parsed_url = urlsplit(url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname or not title:
        return None
    if apply_url and (urlsplit(apply_url).scheme not in {"http", "https"} or not urlsplit(apply_url).hostname):
        apply_url = ""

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
        logger.warning("Apify LinkedIn source enabled but APIFY_API_TOKEN is not configured")
        raise RuntimeError("Apify API token is not configured")

    try:
        from apify_client import ApifyClient
    except ImportError:
        raise RuntimeError("Apify LinkedIn source requires apify-client; install autopilot-jobhunt[apify]")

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
        run = client.actor(actor_id).call(run_input=run_input, logger=None)
        status = _value_from_mapping_or_object(run, "status")
        if str(status or "").upper() != "SUCCEEDED":
            raise RuntimeError(f"Apify actor did not succeed (status: {status or 'unknown'})")
        dataset_id = _value_from_mapping_or_object(run, "defaultDatasetId", "default_dataset_id")
        if not dataset_id:
            raise RuntimeError("Apify LinkedIn run finished without a dataset id")
        dataset_items = client.dataset(dataset_id).list_items()
        items = dataset_items.get("items") if isinstance(dataset_items, dict) else getattr(dataset_items, "items", None)
        if not isinstance(items, list):
            raise RuntimeError("Apify dataset response has no items list")
    except Exception as e:
        raise RuntimeError(f"Apify LinkedIn fetch failed: {e}") from e

    jobs: list[dict] = []
    malformed = 0
    seen_job_ids = seen_job_ids or set()
    for item in items:
        job = _normalize_apify_job(item) if isinstance(item, dict) else None
        if not job:
            malformed += 1
            continue
        if (
            job["url"] not in seen_urls
            and job.get("linkedin_id") not in seen_job_ids
            and _matches_apify_keyword_filters(job, apify_cfg)
            and _matches_apify_freshness_and_applicant_limits(item, apify_cfg)
        ):
            jobs.append(job)
    logger.info("Apify LinkedIn: %d new job(s) from %d dataset item(s)", len(jobs), len(items))
    if malformed or apify_page_incomplete(dataset_items, len(items)):
        raise DiscoveryError(f"Apify response incomplete or has {malformed} malformed job(s)", jobs)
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

    score_outcome = {"source": "scoring", "query": source_label, "checked_at": datetime.now(timezone.utc).isoformat(), "count": len(jobs)}
    logger.info("%s: scoring %d job(s)...", source_label, len(jobs))
    scored: list[dict] = []
    successful: list[dict] = []
    failures = []
    for i in range(0, len(jobs), 10):
        batch = jobs[i: i + 10]
        try:
            batch_scored = score_jobs(batch, resume, config)
            scored.extend(batch_scored)
            selected = {job["url"] for job in batch_scored}
            scored.extend({**job, "evaluation_status": "not_selected"} for job in batch if job["url"] not in selected)
            successful.extend(batch)
        except Exception as score_err:
            failures.append(str(score_err))
            scored.extend(batch)
            logger.error("%s scoring failed: %s", source_label, score_err)
            if errors is not None:
                errors.append(f"Scoring failed for {source_label}: {score_err}")
    score_outcome.update(status="failed" if failures else "success", detail="; ".join(failures))
    if seen_urls is not None:
        seen_urls.update(j["url"] for j in successful if j.get("url"))
    if seen_apify_job_ids is not None:
        seen_apify_job_ids.update(j["linkedin_id"] for j in successful if j.get("linkedin_id"))
    try:
        update_source_status([score_outcome])
    except (OSError, ValueError) as exc:
        logger.error("Could not record scoring status: %s", exc)
        if errors is not None:
            errors.append(f"Could not record scoring status: {exc}")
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
        from job_hunt.public_feeds import displayable
        discord_jobs = sorted(
            [j for j in scored if j.get("score", 0) >= min_score and j.get("worth_applying", True) and displayable(j)],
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
    if not config.get("apify_linkedin", {}).get("enabled"):
        update_source_status([{"source": "apify_linkedin", "query": "", "status": "disabled", "checked_at": datetime.now(timezone.utc).isoformat()}])
        return True

    source_status = {"source": "apify_linkedin", "query": "", "checked_at": datetime.now(timezone.utc).isoformat()}
    try:
        apify_jobs = fetch_apify_linkedin_jobs(config, seen_urls, seen_apify_job_ids)
        source_status.update(status="success" if config.get("apify_linkedin", {}).get("enabled") else "disabled", count=len(apify_jobs))
    except Exception as exc:
        errors.append(f"Apify LinkedIn fetch failed: {exc}")
        apify_jobs = getattr(exc, "jobs", [])
        source_status.update(status="uncertain" if isinstance(exc, DiscoveryError) else "failed", detail=str(exc), count=len(apify_jobs))
    found_urls = {job["url"] for job in apify_jobs}
    apify_jobs.extend(job for job in pending_jobs(JOB_HISTORY_FILE, ("apify_linkedin",)) if job["url"] not in seen_urls and job["url"] not in found_urls)
    apify_jobs, incomplete = prepare_apify_jobs(apify_jobs, errors, source_status)
    all_scored_jobs.extend(incomplete)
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

    top_jobs = sorted([j for j in all_scored_jobs if j.get("score", 0) >= min_score and j.get("worth_applying", True)], key=lambda x: x.get("score", 0), reverse=True)[:top_n]
    scan_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for job in all_scored_jobs:
        job["scan_date"] = scan_date

    update_source_status([source_status])
    all_scored_jobs = save_results(LAST_SCAN_FILE, JOB_HISTORY_FILE, all_scored_jobs, bool(errors))
    state["seen_urls"] = list(seen_urls)
    state["seen_apify_job_ids"] = list(seen_apify_job_ids)
    state["last_scan"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    logger.debug("State saved")
    elapsed = time.time() - scan_start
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
        error_msg = f"<b>Apify Job Hunt Errors — {date_str}</b>\n" + "\n".join(escape(error) for error in errors)
        send_telegram(tg["token"], tg["chat_id"], error_msg)

    if not top_jobs and errors:
        logger.warning("Scan incomplete; match status is unknown.")
        return False
    if not top_jobs:
        logger.info("No matching Apify jobs found today.")
        if telegram_configured:
            msg = f"<b>Apify Job Hunt — {date_str}</b>\nNo new matches today."
            send_telegram(tg["token"], tg["chat_id"], msg)
        return not errors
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
            time.sleep(len(urls) * _FETCH_URL_DELAY)
            return resp
        except RateLimitError:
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
        if not resp or getattr(resp, "errors", None) or len(resp.results) != len(batch):
            raise RuntimeError("ATS listing fetch failed or returned incomplete results")
        if resp:
            for r in resp.results:
                if _blocked_response(getattr(r, "text", "")) or not getattr(r, "links", None) and not getattr(r, "text", ""):
                    raise RuntimeError(f"ATS listing blocked or empty: {r.url}")
                result[r.url] = r.links
    return result


def discover_job_urls(tf: TinyFish, company: dict, seen_urls: set, config: dict) -> list[dict]:
    found_urls: set[str] = set()

    try:
        for careers_url in _company_careers_urls(company):
            logger.debug(f"  [{company['name']}] Fetching careers page: {careers_url}")
            resp = _fetch_with_ratelimit(tf, [careers_url], format="markdown", links=True)
            if not resp or getattr(resp, "errors", None) or not resp.results:
                raise RuntimeError(f"Careers page fetch failed: {careers_url}")
            if _blocked_response(getattr(resp.results[0], "text", "")) or not getattr(resp.results[0], "text", "") and not getattr(resp.results[0], "links", None):
                raise RuntimeError(f"Careers page blocked or empty: {careers_url}")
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
                if getattr(resp, "errors", None) or not hasattr(resp, "results") or (getattr(resp, "total_results", 0) > 0 and not resp.results):
                    raise RuntimeError("Search returned an error or incomplete response")
                search_new = 0
                for r in resp.results:
                    normalized_url = _unwrap_redirect_url(r.url)
                    if is_job_url(normalized_url) and normalized_url not in seen_urls:
                        found_urls.add(normalized_url)
                        search_new += 1
                logger.debug(f"  [{company['name']}] Search: {len(resp.results)} results, {search_new} new job URLs")
                time.sleep(13)
                break
            except RateLimitError:
                logger.warning(f"  [{company['name']}] Search rate-limited — waiting 60s...")
                time.sleep(62)
            except Exception as e:
                logger.error(f"  [{company['name']}] Search error: {e}")
                raise RuntimeError(f"Search failed: {e}") from e
        else:
            raise RuntimeError("Search rate limit retries exhausted")

    except Exception as exc:
        partial = [{"url": url, "title": url.split("/")[-1].replace("-", " ").title(), "snippet": "",
                    "company": company["name"], "location": company["location"], "region": company["region"]}
                   for url in found_urls]
        raise DiscoveryError(str(exc), partial) from exc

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
    return new


def fetch_job_details(tf: TinyFish, jobs: list[dict]) -> list[dict]:
    enriched = []
    for i in range(0, len(jobs), 10):
        batch = jobs[i: i + 10]
        urls = [j["url"] for j in batch]
        logger.debug(f"  Fetching details for {len(batch)} job(s): {[j['title'][:40] for j in batch]}")
        resp = _fetch_with_ratelimit(tf, urls, format="markdown")
        if not resp or getattr(resp, "errors", None):
            raise RuntimeError("Job detail fetch failed")
        fetched = {r.url: r for r in resp.results}
        for job in batch:
            r = fetched.get(job["url"])
            if r and r.text and not _blocked_response(r.text):
                job["content"] = r.text[:3000]
                job["title"] = r.title or job["title"]
                logger.debug(f"    Fetched '{job['title']}' — {len(r.text)} chars")
            else:
                raise RuntimeError(f"No job content for: {job['url']}")
            enriched.append(job)
    return enriched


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
        raw = chat_with_llm(
            config,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
        )
        elapsed = time.time() - t0
        start, end = raw.find("["), raw.rfind("]") + 1
        if start == -1:
            raise ValueError("LLM returned no JSON array")
        scored = json.loads(raw[start:end])
        logger.debug(f"  LLM scoring complete in {elapsed:.1f}s — {len(scored)} results parsed")
    except Exception as e:
        raise ValueError(f"Scoring error: {e}") from e

    if not isinstance(scored, list) or any(not isinstance(item, dict) for item in scored):
        raise ValueError("Invalid scoring response")
    numbers = [item.get("job_number") for item in scored]
    if any(type(number) is not int for number in numbers) or sorted(numbers) != list(range(1, len(filtered_jobs) + 1)):
        raise ValueError("Scoring response omitted or duplicated jobs")

    for item in scored:
        if (type(item.get("score")) not in (int, float) or not 0 <= item["score"] <= 100
                or any(type(item.get(key)) is not bool for key in
                       ("worth_applying", "english_working_language", "other_language_required"))):
            raise ValueError("Scoring response has invalid or missing fields")

    results = []
    for item in scored:
        score = item.get("score", 0)
        title = item.get("title", "?")
        reason = item.get("reason", "")
        worth = item.get("worth_applying", False)
        english_working_language = item.get("english_working_language", False)
        other_language_required = item.get("other_language_required", False)
        if english_working_language is not True or other_language_required is True:
            worth = False
            logger.debug("    Skipping %s - English working language policy not met", title)
        logger.debug("    [%s] %s — %s", score, title, reason[:80])
        worth = bool(worth and score >= min_score)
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
                    "worth_applying": worth,
                }
            )
            results.append(job)

    passing = sum(job["worth_applying"] for job in results)
    logger.debug(f"  {passing}/{len(scored)} jobs passed eligibility and score checks")
    return sorted(results, key=lambda x: x["score"], reverse=True)


def format_telegram_message(top_jobs: list[dict], date_str: str) -> str:
    lines = [f"<b>Job Hunt — {date_str}</b>", f"<i>{len(top_jobs)} matches found</i>\n"]
    for i, job in enumerate(top_jobs, 1):
        lines.append(
            f"<b>#{i}</b> | {escape(str(job['company']))} | {escape(str(job.get('extracted_title', job['title'])))}\n"
            f"📍 {escape(str(job.get('location_remote', job['location'])))}\n"
            f"🔧 {escape(str(job.get('stack', 'N/A')))}\n"
            f"✅ {escape(str(job.get('reason', '')))}\n"
            f"<a href=\"{escape(_application_url(job), quote=True)}\">Apply</a>\n"
            + (f"Source: <a href=\"{escape(job['source_url'], quote=True)}\">{escape(str(job['source']))}</a>\n" if job.get("source_url") else "")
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
                f"Source: [{job['source']}]({job['source_url']})" if job.get("source_url") else "",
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
            "Application URL": _application_url(j),
            "Score (%)": j.get("score", ""),
            "Stack": j.get("stack", ""),
            "Region": j.get("region", ""),
            "Reason": j.get("reason", ""),
            "Worth Applying": "Yes" if worth else ("No" if worth is False else ""),
            "Scan Date": j.get("scan_date", ""),
            "Source": j.get("source", ""), "Source URL": j.get("source_url", ""),
        }

    out_path, csv_file = new_csv_file(out_path)
    with csv_file as fh:
        writer = csv.DictWriter(fh, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        from job_hunt.public_feeds import displayable
        for j in jobs:
            if j.get("source") != "himalayas" and displayable(j):
                writer.writerow(_row(j))

    logger.info(f"Results exported to CSV ({label}): {out_path}")
    return out_path


@exclusive_scan
def run_scan(config: dict, companies: list[dict]) -> bool:
    scan_start = time.time()
    total = len(companies)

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
        update_source_status([{"source": "tinyfish", "query": "client", "status": "success", "checked_at": datetime.now(timezone.utc).isoformat()}])
    except Exception as e:
        logger.error(f"TinyFish init error: {e}")
        update_source_status([{"source": "tinyfish", "query": "client", "status": "failed", "detail": str(e), "checked_at": datetime.now(timezone.utc).isoformat()}])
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
    source_outcomes = []

    for idx, company in enumerate(companies, 1):
        logger.info(f"[{idx}/{total}] Scanning {company['name']}...")
        outcome = {"source": "tinyfish", "query": company["name"], "checked_at": datetime.now(timezone.utc).isoformat()}
        source_outcomes.append(outcome)
        pending = pending_company_jobs(JOB_HISTORY_FILE, company["name"], seen_urls)
        try:
            new_jobs = discover_job_urls(tf, company, seen_urls, config)
            outcome.update(status="success", count=len(new_jobs))
            discovered_urls = {job["url"] for job in new_jobs}
            new_jobs.extend(job for job in pending if job["url"] not in discovered_urls)
            if not new_jobs:
                logger.info("  No new job URLs found")
                companies_scanned += 1
                continue

            logger.info(f"  {len(new_jobs)} new job URL(s) — fetching details...")
            try:
                new_jobs = [job for job in new_jobs if job.get("content")] + fetch_job_details(tf, [job for job in new_jobs if not job.get("content")])
            except Exception as exc:
                errors.append(f"Job details failed for {company['name']}: {exc}")
                outcome.update(status="failed", detail=f"Job details: {exc}")
                all_scored_jobs.extend(new_jobs)
                continue
            scored = _score_and_publish_jobs(
                new_jobs, resume, config, source_label=company["name"], state=state,
                seen_urls=seen_urls, all_scored_jobs=all_scored_jobs, errors=errors,
                min_score=min_score, top_n=top_n, discord_configured=discord_configured,
                discord_webhook=discord_webhook,
            )
            if scored:
                companies_with_jobs += 1

            companies_scanned += 1

        except Exception as company_err:
            msg = f"❌ {company['name']}: {company_err}"
            errors.append(msg)
            partial = getattr(company_err, "jobs", [])
            partial_urls = {job["url"] for job in partial}
            partial.extend(job for job in pending if job["url"] not in partial_urls)
            all_scored_jobs.extend(partial)
            outcome.update(status="failed", detail=str(company_err), count=len(partial))
            logger.error(f"  Company scan failed: {company_err}")
            continue

    top_jobs = sorted(
        [j for j in all_scored_jobs if j.get("score", 0) >= min_score and j.get("worth_applying", True)],
        key=lambda x: x.get("score", 0), reverse=True
    )[:top_n]

    scan_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for job in all_scored_jobs:
        job["scan_date"] = scan_date

    update_source_status(source_outcomes)
    all_scored_jobs = save_results(LAST_SCAN_FILE, JOB_HISTORY_FILE, all_scored_jobs, bool(errors))
    state["seen_urls"] = list(seen_urls)
    state["seen_apify_job_ids"] = list(seen_apify_job_ids)
    state["last_scan"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    logger.debug("State saved")
    elapsed = time.time() - scan_start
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

    csv_path = _export_to_csv(all_scored_jobs, "scan results") if all_scored_jobs else None

    if errors and telegram_configured:
        error_msg = f"<b>Job Hunt Errors ? {date_str}</b>\n" + "\n".join(escape(error) for error in errors)
        send_telegram(tg["token"], tg["chat_id"], error_msg)

    if not top_jobs and errors:
        logger.warning("Scan incomplete; match status is unknown.")
        return False
    if not top_jobs:
        logger.info("No matching jobs found today.")
        if telegram_configured:
            msg = f"<b>Job Hunt ? {date_str}</b>\nNo new matches today."
            send_telegram(tg["token"], tg["chat_id"], msg)
        return not errors

    msg = format_telegram_message(top_jobs, date_str)
    logger.info("\n" + msg)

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
