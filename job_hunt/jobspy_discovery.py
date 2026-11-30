"""Opt-in JobSpy discovery; each configured source is queried independently."""
import math
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from job_hunt import scanner
from job_hunt.company_candidates import record_candidates
from job_hunt.scanner_storage import (
    exclusive_scan,
    pending_jobs,
    save_results,
    update_source_status,
)

SOURCE_STATUS_FILE = Path("state/source_status.json")


def _text(value) -> str:
    if value is None or isinstance(value, float) and math.isnan(value):
        return ""
    text = str(value).strip()
    return "" if text in {"<NA>", "NaT", "nan"} else text


def _identity(url: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(sorted(query)), ""))


def normalize_job(row: dict, source: str) -> dict | None:
    url = _text(row.get("job_url"))
    title = _text(row.get("title"))
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or not title:
        return None
    description = _text(row.get("description"))
    return {
        "url": url, "title": title, "company": _text(row.get("company")) or "Unknown company",
        "location": _text(row.get("location")) or "Unknown", "region": "Unknown",
        "content": description[:3000], "snippet": description[:500],
        "source": f"jobspy:{source}", "source_url": url,
        "posted_date": _text(row.get("date_posted")),
        "company_url": _text(row.get("company_url_direct")) or _text(row.get("company_url")),
        "employer_location": _text(row.get("company_addresses")),
        "employer_location_source": url if _text(row.get("company_addresses")) else "",
    }


@exclusive_scan
def run_jobspy_scan(config: dict) -> bool:
    cfg = config.get("jobspy", {})
    if not cfg.get("enabled"):
        scanner.logger.info("JobSpy is disabled")
        return True
    sources = cfg.get("sources", [])
    terms = cfg.get("search_terms", [])
    if not isinstance(sources, list) or not sources or not isinstance(terms, list) or not terms:
        raise ValueError("JobSpy requires non-empty sources and search_terms lists")
    try:
        from jobspy import scrape_jobs
    except ImportError as exc:
        update_source_status([{"source": f"jobspy:{source}", "query": term, "checked_at": datetime.now(UTC).isoformat(),
                               "status": "unavailable", "detail": "Install the jobspy optional dependency"}
                              for source in sources for term in terms])
        raise RuntimeError("Install the jobspy optional dependency to enable JobSpy") from exc

    resume = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md")).read_text(encoding="utf-8")
    state = scanner.load_state()
    seen = set(state.get("seen_urls", []))
    identities = {_identity(url) for url in seen}
    discovered = set(identities)
    pending = pending_jobs(scanner.JOB_HISTORY_FILE, ("jobspy:",))
    pending_by_id = {_identity(job["url"]): job for job in pending}
    jobs, outcomes, errors, incomplete = [], [], [], []
    incomplete_by_id = {}
    for source in sources:
        for term in terms:
            outcome = {"source": f"jobspy:{source}", "query": term, "checked_at": datetime.now(UTC).isoformat(), "count": 0}
            try:
                frame = scrape_jobs(site_name=[source], search_term=term, location=cfg.get("location"),
                                    results_wanted=cfg.get("results_wanted", 20),
                                    fetch_description=cfg.get("fetch_description", True), verbose=0,
                                    **({"country_indeed": cfg["country_indeed"]} if cfg.get("country_indeed") else {}))
                attrs = getattr(frame, "attrs", {})
                source_errors = attrs.get("errors", {})
                warnings = attrs.get("warnings", {})
                rows = frame.to_dict(orient="records")
                outcome["status"] = "failed" if source_errors else ("uncertain" if warnings or "errors" not in attrs else "success")
                outcome["detail"] = str(source_errors or warnings or ("Provider did not report source errors" if "errors" not in attrs else ""))
                if len(rows) >= cfg.get("results_wanted", 20) and outcome["status"] == "success":
                    outcome.update(status="uncertain", detail="Result limit reached; more jobs may exist")
                query_incomplete = set()
                for row in rows:
                    job = normalize_job(row, source)
                    if not job:
                        if outcome["status"] != "failed":
                            outcome.update(status="uncertain", detail="One or more results lacked a valid title or URL")
                        continue
                    identity = _identity(job["url"])
                    if identity in pending_by_id:
                        previous = pending_by_id[identity]
                        job.update(url=previous["url"], source=previous["source"])
                        if not job["content"]:
                            job.update(content=previous.get("content", ""), snippet=previous.get("snippet", ""))
                    if identity in incomplete_by_id and job["content"]:
                        incomplete.remove(incomplete_by_id.pop(identity))
                        query_incomplete.discard(identity)
                        jobs.append(job)
                    elif identity not in discovered:
                        discovered.add(identity)
                        if job["content"]:
                            jobs.append(job)
                        else:
                            incomplete.append(job)
                            incomplete_by_id[identity] = job
                            query_incomplete.add(identity)
                        outcome["count"] += 1
                if query_incomplete and outcome["status"] == "success":
                    outcome.update(status="uncertain", detail="One or more jobs had no description; they remain retryable")
            except Exception as exc:
                outcome.update(status="failed", detail=str(exc))
            outcomes.append(outcome)
            if outcome["status"] != "success":
                errors.append(f"{source} / {term}: {outcome['detail'] or outcome['status']}")

    for job in pending:
        if job.get("source") not in {f"jobspy:{source}" for source in sources}:
            continue
        identity = _identity(job["url"])
        if identity in discovered:
            continue
        discovered.add(identity)
        if job.get("content"):
            jobs.append(job)
        else:
            incomplete.append(job)
            errors.append(f"Pending job has no description: {job['url']}")
    record_candidates(jobs + incomplete)
    scored = list(incomplete)
    candidate = config.get("candidate", {})
    min_score = candidate.get("min_score", 55)
    top_n = candidate.get("top_n", 5)
    discord = config.get("discord", {}).get("webhook_url")
    scanner._score_and_publish_jobs(jobs, resume, config, source_label="JobSpy", seen_urls=seen,
                                    all_scored_jobs=scored, errors=errors, min_score=min_score, top_n=top_n,
                                    discord_configured=scanner._is_configured_secret(discord), discord_webhook=discord)
    top_jobs = sorted((job for job in scored if job.get("score", 0) >= min_score and job.get("worth_applying", True)),
                      key=lambda job: job["score"], reverse=True)[:top_n]
    for job in scored:
        job["scan_date"] = datetime.now(UTC).strftime("%Y-%m-%d")
    saved = save_results(scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE, scored, bool(errors))
    pending_count = sum("score" not in job and not job.get("evaluation_status") for job in scored)
    outcomes.append({"source": "pending", "query": "JobSpy", "checked_at": datetime.now(UTC).isoformat(),
                     "status": "uncertain" if pending_count else "success", "count": pending_count,
                     "detail": "Jobs need scoring, a description, or an availability check" if pending_count else ""})
    update_source_status(outcomes)
    state["seen_urls"] = list(seen)
    state["last_scan"] = datetime.now(UTC).isoformat()
    scanner.save_state(state)
    if saved:
        scanner._export_to_csv(saved, "JobSpy scan results")
    tg = config.get("telegram", {})
    if scanner._telegram_configured(config):
        date = datetime.now().strftime("%d %b %Y")
        if errors:
            scanner.send_telegram(tg["token"], tg["chat_id"], "<b>JobSpy scan incomplete</b>\n" + "\n".join(escape(error) for error in errors))
        if top_jobs:
            scanner.send_telegram(tg["token"], tg["chat_id"], scanner.format_telegram_message(top_jobs, date))
        elif not errors:
            scanner.send_telegram(tg["token"], tg["chat_id"], f"<b>JobSpy — {date}</b>\nNo new matches today.")
    return not errors
