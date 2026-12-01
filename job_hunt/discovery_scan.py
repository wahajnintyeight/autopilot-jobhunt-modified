"""Opt-in JobSpy discovery and scoring with retryable failures."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from job_hunt.discovery_store import save_jobspy_results
from job_hunt.job_identity import job_identity
from job_hunt.jobspy_source import search_jobspy
from job_hunt.scanner import _append_history, _atomic_json, score_jobs, format_discord_message, send_discord
from job_hunt.state_lock import exclusive_scan


@exclusive_scan
def run_jobspy_scan(config: dict) -> dict:
    queries = config.get("jobspy", {}).get("queries", [])
    if not isinstance(queries, list) or not queries:
        raise ValueError("Configure jobspy.queries before running a JobSpy scan")
    resume = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md")).read_text(encoding="utf-8")
    state_dir = Path("state")
    state_dir.mkdir(exist_ok=True)
    history_path = state_dir / "job_history.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
    if not isinstance(history, list):
        raise ValueError("Invalid job history; existing state was not changed")
    existing = {job_identity(job.get("url", "")) for job in history if isinstance(job, dict)}
    sources, failures, matched = [], [], []
    for query in queries:
        try:
            result = search_jobspy(query["query"], query["location"], query["country"], int(query.get("limit", 20)))
        except Exception as exc:
            result = {"jobs": [], "sources": [{"source": "jobspy", "status": "failed", "error": type(exc).__name__,
                      "query": str(query.get("query", "")) if isinstance(query, dict) else "",
                      "location": str(query.get("location", "")) if isinstance(query, dict) else "",
                      "country": str(query.get("country", "")) if isinstance(query, dict) else ""}]}
        save_jobspy_results(result)
        sources.extend(result["sources"])
        for source in result["sources"]:
            if source.get("status") != "returned_results":
                failures.append(f"{source.get('source', 'JobSpy')}: {source.get('status', 'unknown')}")

    # Retry saved leads even when the provider returned nothing in this run.
    discovery_path = state_dir / "discovery.json"
    data = json.loads(discovery_path.read_text(encoding="utf-8"))
    processed = set(data.get("processed_job_ids", []))
    pending = [job for job in data.get("jobs", []) if isinstance(job, dict) and job.get("url")
               and (not job.get("source") or str(job.get("source")).startswith("jobspy_"))
               and job_identity(job["url"]) not in processed and job_identity(job["url"]) not in existing]
    for start in range(0, len(pending), 10):
        batch = pending[start:start + 10]
        try:
            scores = score_jobs(batch, resume, {**config, "_raise_scoring_errors": True})
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            for job in scores:
                job["scan_date"] = today
            # Commit matches before marking any evaluated lead processed.
            _append_history(scores)
            data = json.loads(discovery_path.read_text(encoding="utf-8"))
            processed = set(data.get("processed_job_ids", []))
            processed.update(job_identity(job["url"]) for job in batch)
            data["processed_job_ids"] = sorted(processed)
            _atomic_json(discovery_path, data)
            for job in scores:
                key = job_identity(job["url"])
                if key not in existing:
                    existing.add(key)
                    matched.append(job)
        except Exception:
            failures.append("Scoring or persistence failed; saved leads remain available for retry")
    webhook = config.get("discord", {}).get("webhook_url")
    if webhook:
        data = json.loads(discovery_path.read_text(encoding="utf-8"))
        queue = list(dict.fromkeys(data.get("pending_discord_urls", []) + [job["url"] for job in matched]))
        data["pending_discord_urls"] = queue
        if queue:
            _atomic_json(discovery_path, data)
            saved = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
            by_url = {job.get("url"): job for job in saved if isinstance(job, dict)}
            jobs_to_send = [by_url[url] for url in queue if url in by_url]
            top_n = max(1, int(config.get("candidate", {}).get("top_n", 5)))
            batch = sorted(jobs_to_send, key=lambda item: item.get("score", 0), reverse=True)[:top_n]
            if batch:
                try:
                    sent = send_discord(webhook, format_discord_message(batch, datetime.now().strftime("%d %b %Y")))
                except Exception:
                    sent = False
                if sent:
                    sent_urls = {job["url"] for job in batch}
                    data = json.loads(discovery_path.read_text(encoding="utf-8"))
                    data["pending_discord_urls"] = [url for url in data.get("pending_discord_urls", []) if url not in sent_urls]
                    _atomic_json(discovery_path, data)
                else:
                    failures.append("Discord notification failed; matches queued for retry")
    return {"sources": sources, "matches_saved": len(matched), "errors": failures}
