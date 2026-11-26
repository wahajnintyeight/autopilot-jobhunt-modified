"""Opt-in JobSpy discovery and scoring with retryable failures."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from job_hunt.discovery_store import save_jobspy_results
from job_hunt.jobspy_source import search_jobspy
from job_hunt.scanner import score_jobs, format_discord_message, send_discord


def run_jobspy_scan(config: dict) -> dict:
    settings = config.get("jobspy", {})
    queries = settings.get("queries", [])
    if not queries:
        raise ValueError("Configure jobspy.queries before running a JobSpy scan")
    resume = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md")).read_text(encoding="utf-8")
    state_dir = Path("state")
    state_dir.mkdir(exist_ok=True)
    history_path = state_dir / "job_history.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
    if not isinstance(history, list):
        raise ValueError("Invalid job history; existing state was not changed")
    existing = {job.get("url") for job in history if isinstance(job, dict)}
    matched = []
    sources = []
    failures = []
    for query in queries:
        try:
            result = search_jobspy(query["query"], query["location"], query["country"], int(query.get("limit", 20)))
            save_jobspy_results(result)
            sources.extend(result["sources"])
            fresh = [job for job in result["jobs"] if job.get("url") not in existing]
            for start in range(0, len(fresh), 10):
                batch = fresh[start:start + 10]
                try:
                    scores = score_jobs(batch, resume, {**config, "_raise_scoring_errors": True})
                except Exception:
                    failures.append("Scoring failed; saved leads remain available for retry")
                    continue
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                for job in scores:
                    if job.get("url") not in existing:
                        job["scan_date"] = today
                        history.append(job)
                        existing.add(job["url"])
                        matched.append(job)
                # Never replace an existing history file on a failed score.
                temporary = history_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(history, indent=2), encoding="utf-8")
                temporary.replace(history_path)
        except Exception as exc:
            failures.append(f"Search failed: {type(exc).__name__}")
    webhook = config.get("discord", {}).get("webhook_url")
    top_n = config.get("candidate", {}).get("top_n", 5)
    if webhook and matched:
        best = sorted(matched, key=lambda item: item.get("score", 0), reverse=True)[:top_n]
        if not send_discord(webhook, format_discord_message(best, datetime.now().strftime("%d %b %Y"))):
            failures.append("Discord notification failed")
    return {"sources": sources, "matches_saved": len(matched), "errors": failures}
