"""On-demand JobSpy research; eligibility and employer location need verification."""
from __future__ import annotations

import math
import time

from job_hunt.job_identity import job_identity


def _text(value):
    if value is None or isinstance(value, float) and math.isnan(value):
        return ""
    return str(value).strip()


def search_jobspy(query: str, location: str, country: str, limit: int = 20) -> dict:
    """Search boards independently, retaining source and unknown eligibility."""
    if not query.strip() or not location.strip() or not country.strip():
        raise ValueError("query, location and country are required")
    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    try:
        from jobspy import scrape_jobs
    except ImportError as exc:
        raise RuntimeError("Install JobSpy with: pip install 'autopilot-jobhunt[jobspy]'") from exc
    jobs, sources, seen = [], [], set()
    for site in ("indeed", "linkedin"):
        try:
            rows = []
            for attempt in range(2):
                rows = scrape_jobs(site_name=[site], search_term=query, location=location,
                                   country_indeed=country, results_wanted=limit,
                                   hours_old=168, verbose=0).to_dict(orient="records")
                if rows or attempt:
                    break
                time.sleep(2)
            count = 0
            for row in rows:
                url = _text(row.get("job_url"))
                if not url.startswith(("https://", "http://")) or job_identity(url) in seen:
                    continue
                seen.add(job_identity(url))
                count += 1
                jobs.append({"title": _text(row.get("title")), "company": _text(row.get("company")),
                             "location": _text(row.get("location")), "url": url,
                             "content": _text(row.get("description")), "source": "jobspy_" + site,
                             "company_region": "unknown", "remote_eligibility": "unknown",
                             "sponsorship": "unknown"})
            # JobSpy may report upstream blocks as empty results without raising.
            sources.append({"source": site, "status": "returned_results" if rows else "empty_or_blocked", "count": count})
        except Exception as exc:
            sources.append({"source": site, "status": "failed", "error": str(exc)[:300]})
    for source in sources:
        source.update(query=query, location=location, country=country)
    return {"jobs": jobs, "sources": sources,
            "note": "Search location is not proof of employer location or eligibility. Verify listings."}
