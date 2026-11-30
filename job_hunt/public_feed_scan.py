"""Opt-in public feed scans using the shared scoring and persistence pipeline."""
import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

import requests

from job_hunt import scanner
from job_hunt.company_candidates import record_candidates
from job_hunt.jobspy_discovery import _identity
from job_hunt.public_feeds import (
    FeedPageIncomplete,
    displayable,
    fetch_public_feed,
    verify_himalayas,
)
from job_hunt.scanner_filters import DiscoveryError
from job_hunt.scanner_storage import (
    exclusive_scan,
    pending_jobs,
    purge_himalayas,
    save_results,
    update_source_status,
    write_json,
)


def _himalayas_pages(cursor: str | None) -> tuple[list[dict], str | None]:
    def page(value):
        try:
            return fetch_public_feed("himalayas", cursor=value), None
        except FeedPageIncomplete as exc:
            return exc.jobs, exc.next_cursor

    fresh, fresh_next = page(None)
    if not cursor:
        return fresh, fresh_next
    try:
        older, older_next = page(cursor)
    except DiscoveryError as exc:
        raise DiscoveryError(str(exc), fresh + exc.jobs) from exc
    except Exception as exc:
        raise DiscoveryError(f"Himalayas continuation failed: {exc}", fresh) from exc
    return fresh + older, older_next


@exclusive_scan
def run_public_feeds(config: dict) -> bool:
    cfg = config.get("public_feeds", {})
    sources = cfg.get("sources", []) if cfg.get("enabled") else []
    if not sources:
        scanner.logger.info("Public feeds are disabled or no sources configured")
        return True
    if not isinstance(sources, list) or any(source not in {"himalayas", "startup_jobs", "remote_ok"} for source in sources):
        raise ValueError("Unsupported public feed configuration")
    resume = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md")).read_text(encoding="utf-8")
    state = scanner.load_state()
    seen = set(state.get("seen_urls", []))
    identities = {_identity(url) for url in seen}
    jobs, outcomes, errors, refreshed, incomplete = [], [], [], [], []
    job_indexes = {}
    cursor_file = Path("state/feed_cursors.json")
    cursors = json.loads(cursor_file.read_text(encoding="utf-8")) if cursor_file.exists() else {}
    if not isinstance(cursors, dict) or cursors.get("himalayas") is not None and not isinstance(cursors["himalayas"], str):
        raise ValueError("Invalid feed cursor state; existing file preserved")
    next_cursor, cursor_ready = None, False
    purge_himalayas(scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE)
    closed_urls = set()
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text(encoding="utf-8")) if scanner.JOB_HISTORY_FILE.exists() else []
    saved_by_url = {_identity(job["url"]): job for job in history if job.get("url")}
    pending = pending_jobs(scanner.JOB_HISTORY_FILE, ("himalayas", "startup_jobs", "Remote OK"))
    pending_by_id = {_identity(job["url"]): job for job in pending}
    for source in dict.fromkeys(sources):
        outcome = {"source": source, "query": "", "checked_at": datetime.now(UTC).isoformat(), "count": 0}
        try:
            try:
                if source == "himalayas":
                    rows, next_cursor = _himalayas_pages(cursors.get("himalayas"))
                    cursor_ready = True
                    if next_cursor:
                        outcome.update(status="uncertain", detail="Additional Himalayas feed pages remain")
                else:
                    rows = fetch_public_feed(source)
            except DiscoveryError as exc:
                rows = exc.jobs
                outcome.update(status="uncertain", detail=str(exc))
            for job in rows:
                identity = _identity(job["url"])
                previous = pending_by_id.get(identity)
                if previous and previous.get("source") == ("Remote OK" if source == "remote_ok" else source):
                    job["url"] = previous["url"]
                    if not job.get("content"):
                        job.update(content=previous.get("content", ""), snippet=previous.get("snippet", ""))
                if identity in identities:
                    if identity in job_indexes and not jobs[job_indexes[identity]].get("content") and job.get("content"):
                        if source != "himalayas" or verify_himalayas(job):
                            jobs[job_indexes[identity]] = job
                    if source == "himalayas" and saved_by_url.get(identity, {}).get("source") == "himalayas":
                        if displayable(saved_by_url[identity]):
                            refreshed.append(saved_by_url[identity])
                        elif verify_himalayas(job):
                            refreshed.append({**saved_by_url[identity], "verified_open_at": job["verified_open_at"], "expiry_date": job["expiry_date"]})
                        else:
                            closed_urls.add(saved_by_url[identity]["url"])
                    continue
                if source == "himalayas" and not verify_himalayas(job):
                    continue
                identities.add(identity)
                job_indexes[identity] = len(jobs)
                jobs.append(job)
                outcome["count"] += 1
            outcome.setdefault("status", "success")
        except Exception as exc:
            if source == "himalayas":
                cursor_ready = False
            outcome.update(status="unavailable" if isinstance(exc, requests.ConnectionError) else "failed", detail=str(exc))
        if outcome["status"] != "success":
            errors.append(f"{source}: {outcome['detail']}")
        outcomes.append(outcome)
    for job in pending:
        if ("remote_ok" if job.get("source") == "Remote OK" else job.get("source")) not in sources:
            continue
        identity = _identity(job["url"])
        if identity in identities:
            continue
        identities.add(identity)
        if job["source"] == "himalayas":
            try:
                if not verify_himalayas(job):
                    closed_urls.add(job["url"])
                    continue
            except Exception as exc:
                incomplete.append(job)
                errors.append(f"Pending Himalayas availability check failed: {exc}")
                continue
        if job.get("content"):
            jobs.append(job)
        else:
            incomplete.append(job)
            errors.append(f"Pending job has no description: {job['url']}")
    missing = [job for job in jobs if not job.get("content")]
    if missing:
        errors.append(f"{len(missing)} feed job(s) have no description and remain retryable")
        incomplete.extend(missing)
        jobs = [job for job in jobs if job.get("content")]
    purge_himalayas(scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE, closed_urls)
    record_candidates(jobs + incomplete)
    scored = list(incomplete)
    candidate = config.get("candidate", {})
    minimum, top_n = candidate.get("min_score", 55), candidate.get("top_n", 5)
    webhook = config.get("discord", {}).get("webhook_url")
    scanner._score_and_publish_jobs(jobs, resume, config, source_label="Public feeds", seen_urls=seen,
                                    all_scored_jobs=scored, errors=errors, min_score=minimum, top_n=top_n,
                                    discord_configured=scanner._is_configured_secret(webhook), discord_webhook=webhook)
    top = sorted((job for job in scored if job.get("score", 0) >= minimum and job.get("worth_applying", True) and displayable(job)), key=lambda j: j["score"], reverse=True)[:top_n]
    if any(job.get("score", 0) >= minimum and job.get("worth_applying", True) and not displayable(job) for job in scored):
        errors.append("Some listings need a fresh availability check before display")
    for job in scored:
        job["scan_date"] = datetime.now(UTC).strftime("%Y-%m-%d")
    saved = save_results(scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE, scored + refreshed, bool(errors))
    pending_count = sum("score" not in job and not job.get("evaluation_status") for job in scored)
    outcomes.append({"source": "pending", "query": "Public feeds", "checked_at": datetime.now(UTC).isoformat(),
                     "status": "uncertain" if pending_count else "success", "count": pending_count,
                     "detail": "Jobs need scoring, a description, or an availability check" if pending_count else ""})
    update_source_status(outcomes)
    state["seen_urls"] = list(seen)
    state["last_scan"] = datetime.now(UTC).isoformat()
    scanner.save_state(state)
    if cursor_ready:
        cursors["himalayas"] = next_cursor
        write_json(cursor_file, cursors)
    if saved:
        scanner._export_to_csv(saved, "public feed results")
    tg = config.get("telegram", {})
    if scanner._telegram_configured(config):
        date = datetime.now().strftime("%d %b %Y")
        if errors:
            scanner.send_telegram(tg["token"], tg["chat_id"], "<b>Public feed scan incomplete</b>\n" + "\n".join(escape(error) for error in errors))
        if top:
            scanner.send_telegram(tg["token"], tg["chat_id"], scanner.format_telegram_message(top, date))
        elif not errors:
            scanner.send_telegram(tg["token"], tg["chat_id"], f"<b>Public feed scan — {date}</b>\nNo new matches today.")
    return not errors
