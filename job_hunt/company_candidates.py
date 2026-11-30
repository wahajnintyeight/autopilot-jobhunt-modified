"""Collect employer leads and require an explicit review before watchlist changes."""
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlsplit

from job_hunt.scanner_storage import write_json

CANDIDATES_FILE = Path("state/company_candidates.json")


def _key(name: str) -> str:
    return hashlib.sha256(name.strip().casefold().encode()).hexdigest()[:20]


def _read() -> dict:
    if not CANDIDATES_FILE.exists():
        return {}
    data = json.loads(CANDIDATES_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or any(
        not isinstance(candidate, dict)
        or not isinstance(candidate.get("id"), str)
        or not isinstance(candidate.get("name"), str)
        or not isinstance(candidate.get("listings"), list)
        or any(not isinstance(item, dict) or not isinstance(item.get("url"), str) for item in candidate["listings"])
        or candidate.get("verification") is not None and not isinstance(candidate["verification"], dict)
        or candidate.get("employer_location") is not None and not isinstance(candidate["employer_location"], dict)
        for candidate in data.values()
    ):
        raise ValueError("Invalid company candidates file")
    return data


def record_candidates(jobs: list[dict]) -> None:
    data = _read()
    for job in jobs:
        name = str(job.get("company") or "").strip()
        url = str(job.get("source_url") or job.get("url") or "")
        if not name or name.casefold() in {"unknown", "unknown company", "linkedin"} or not url.startswith(("https://", "http://")):
            continue
        candidate = data.setdefault(_key(name), {"id": _key(name), "name": name, "listings": [], "employer_location": None, "verification": None})
        evidence = {"url": url, "title": job.get("title", ""), "listing_location": job.get("location", "Unknown"), "source": job.get("source", "Unknown"), "careers_hint": job.get("careers_url") or job.get("company_url") or job.get("apply_url") or "", "expiry_date": job.get("expiry_date")}
        if all(item["url"] != url for item in candidate["listings"]):
            candidate["listings"].append(evidence)
        if job.get("employer_location") and job.get("employer_location_source"):
            candidate["employer_location"] = {"value": job["employer_location"], "source_url": job["employer_location_source"]}
    write_json(CANDIDATES_FILE, data)


def list_candidates(companies: list[dict]) -> list[dict]:
    data = _read()
    names = {str(c.get("name", "")).strip().casefold() for c in companies if isinstance(c, dict)}
    output = []
    for candidate in data.values():
        name = candidate["name"].casefold()
        if name in names:
            continue
        hints = [c["name"] for c in companies if isinstance(c, dict) and isinstance(c.get("name"), str) and SequenceMatcher(None, name, c["name"].strip().casefold()).ratio() >= 0.78]
        output.append({**candidate, "duplicate_hints": hints})
    return sorted(output, key=lambda c: c["name"].casefold())


def verify_candidate(candidate_id: str, careers_url: str, fetch_page) -> dict:
    data = _read()
    candidate = data.get(candidate_id)
    if not candidate:
        raise ValueError("Candidate not found")
    if candidate.get("verification"):
        candidate["verification"] = None
        write_json(CANDIDATES_FILE, data)
    parsed = urlsplit(careers_url)
    hostname = (parsed.hostname or "").casefold()
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", hostname)
            or hostname.endswith((".local", ".internal"))):
        raise ValueError("Use a public HTTPS careers URL")
    if not re.search(r"careers?|jobs?|openings?|positions?|greenhouse|lever|ashby|workable|workday", careers_url, re.I):
        raise ValueError("URL must identify a careers or ATS page")
    name_words = re.findall(r"[a-z0-9]+", candidate["name"].casefold())
    while name_words and name_words[-1] in {"inc", "ltd", "llc", "limited", "company", "corp", "corporation"}:
        name_words.pop()
    company_key = "".join(name_words)
    hostname_labels = hostname.split(".")
    domain_index = -3 if len(hostname_labels) >= 3 and len(hostname_labels[-1]) == 2 and hostname_labels[-2] in {"co", "com", "org", "net"} else -2
    domain_key = re.sub(r"[^a-z0-9]", "", hostname_labels[domain_index])
    path_segments = {re.sub(r"[^a-z0-9]", "", segment) for segment in parsed.path.casefold().split("/")}
    ats_hosts = {"boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com",
                 "apply.workable.com", "jobs.smartrecruiters.com"}
    if len(company_key) < 3 or not (company_key == domain_key or hostname in ats_hosts and company_key in path_segments):
        raise ValueError("The careers URL does not identify this employer")
    title, text = fetch_page(careers_url)
    normalized_name = re.sub(r"[^a-z0-9]+", " ", candidate["name"].casefold()).strip()
    normalized_page = re.sub(r"[^a-z0-9]+", " ", (title + " " + text[:15000]).casefold())
    if len(normalized_name) < 3 or normalized_name not in normalized_page:
        raise ValueError("The page did not identify this employer")
    candidate["verification"] = {"url": careers_url, "page_title": title, "checked_at": datetime.now(UTC).isoformat()}
    write_json(CANDIDATES_FILE, data)
    return candidate


def verified_candidate(candidate_id: str) -> dict:
    candidate = _read().get(candidate_id)
    if not candidate or not candidate.get("verification"):
        raise ValueError("Verify the candidate's careers page first")
    try:
        url = candidate["verification"]["url"]
        if not isinstance(url, str) or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            raise ValueError("Invalid verification record")
        checked = datetime.fromisoformat(candidate["verification"]["checked_at"])
        age = datetime.now(UTC) - checked
        if age < timedelta(0) or age > timedelta(days=7):
            raise ValueError("Verification expired or invalid; check the careers page again")
    except (KeyError, TypeError):
        raise ValueError("Invalid verification record") from None
    return candidate


def candidate_name(candidate_id: str) -> str:
    candidate = _read().get(candidate_id)
    if not candidate:
        raise ValueError("Candidate not found")
    return candidate["name"]
