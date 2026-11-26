"""Persist unverified research leads separately from scored scan history."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_jobspy_results(result: dict, state_dir: Path = Path("state"), companies_path: Path = Path("companies.json")) -> dict:
    """Merge leads and latest source observations; never promote a name to a verified company."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "discovery.json"
    data = _read(path, {"jobs": [], "candidates": [], "sources": []})
    companies = _read(companies_path, [])
    if not isinstance(data, dict) or not isinstance(companies, list):
        raise ValueError("Invalid discovery state or company watchlist")
    jobs = data.get("jobs", [])
    candidates = data.get("candidates", [])
    if not isinstance(jobs, list) or not isinstance(candidates, list):
        raise ValueError("Invalid discovery state; existing data was not replaced")
    seen_urls = {item.get("url") for item in jobs if isinstance(item, dict)}
    by_name = {str(item.get("name", "")).strip().casefold(): item for item in candidates if isinstance(item, dict)}
    tracked = {str(item.get("name", "")).strip().casefold() for item in companies if isinstance(item, dict)}
    timestamp = datetime.now(timezone.utc).isoformat()
    for job in result.get("jobs", []):
        url = job.get("url")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        item = dict(job, discovered_at=timestamp)
        jobs.append(item)
        name = str(job.get("company") or "").strip()
        key = name.casefold()
        if name and key not in by_name:
            candidate = {"name": name, "status": "possible_match" if key in tracked else "needs_review",
                         "discovery_source": job.get("source", "jobspy"), "evidence_url": url,
                         "discovered_at": timestamp, "careers_url": "", "domain": "",
                         "employer_region_evidence": "", "verification": "not verified"}
            candidates.append(candidate)
            by_name[key] = candidate
    latest = {item.get("source"): item for item in data.get("sources", []) if isinstance(item, dict)}
    for source in result.get("sources", []):
        latest[source.get("source")] = dict(source, checked_at=timestamp)
    data.update(jobs=jobs, candidates=candidates, sources=list(latest.values()))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=state_dir, encoding="utf-8", delete=False) as out:
            temporary = out.name
            json.dump(data, out, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return {"jobs": len(jobs), "candidates": len(candidates)}
