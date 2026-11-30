"""Adapters for public feeds. Provider links are retained for attribution."""
import html
import re
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests

from job_hunt.scanner_filters import DiscoveryError


def _url(value) -> str:
    value = str(value or "").strip()
    parsed = urlsplit(value)
    return value if parsed.scheme in {"http", "https"} and parsed.hostname else ""


def himalayas_jobs(payload: dict) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Invalid Himalayas response")
    jobs = []
    malformed = 0
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            malformed += 1
            continue
        source_url, apply_url = _url(item.get("guid")), _url(item.get("applicationLink"))
        title = str(item.get("title") or "").strip()
        expires = item.get("expiryDate")
        if not source_url or not apply_url or not title or not isinstance(expires, (int, float)):
            malformed += 1
            continue
        if expires <= datetime.now(UTC).timestamp():
            continue
        countries = item.get("locationRestrictions") or []
        timezones = item.get("timezoneRestrictions") or []
        invalid_evidence = False
        if not isinstance(countries, list) or any(not isinstance(value, str) for value in countries):
            countries = []
            invalid_evidence = True
        if not isinstance(timezones, list) or any(
            not isinstance(value, str) and not (type(value) in (int, float) and -12 <= value <= 14)
            for value in timezones
        ):
            timezones = []
            invalid_evidence = True
        else:
            timezones = [value if isinstance(value, str) else f"UTC offset {value:+g} hours" for value in timezones]
        if invalid_evidence:
            malformed += 1
        jobs.append({"url": source_url, "source_url": source_url, "apply_url": apply_url,
                     "source": "himalayas", "title": title, "company": item.get("companyName") or "Unknown company",
                     "location": ", ".join(countries) if countries else "Not specified", "region": "Unknown",
                     "location_evidence": countries, "timezone_evidence": timezones,
                     "content": str(item.get("description") or item.get("excerpt") or "")[:3000],
                     "expiry_date": expires})
    if malformed:
        raise DiscoveryError(f"{malformed} incomplete Himalayas job(s)", jobs)
    return jobs


def startup_jobs(xml_data: bytes) -> list[dict]:
    root = ElementTree.fromstring(xml_data)
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("Invalid Startup Jobs RSS feed")
    jobs = []
    malformed = 0
    for item in root.findall("./channel/item"):
        title, separator, company = (item.findtext("title") or "").rpartition(" at ")
        url = _url(item.findtext("link"))
        if not url or not separator or not title or not company:
            malformed += 1
            continue
        jobs.append({"url": url, "source_url": url, "apply_url": url, "source": "startup_jobs",
                     "title": title, "company": company, "location": "Not specified", "region": "Unknown",
                     "content": html.unescape(item.findtext("description") or "")[:3000],
                     "posted_date": item.findtext("pubDate") or ""})
    if malformed:
        raise DiscoveryError(f"{malformed} incomplete Startup Jobs RSS item(s)", jobs)
    return jobs


def remote_ok_jobs(payload) -> list[dict]:
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict) or not payload[0].get("legal"):
        raise ValueError("Invalid Remote OK response")
    jobs, malformed = [], 0
    for item in payload[1:]:
        if not isinstance(item, dict):
            malformed += 1
            continue
        url = _url(item.get("url"))
        title = str(item.get("position") or "").strip()
        if not url or (urlsplit(url).hostname or "").casefold() not in {"remoteok.com", "www.remoteok.com"} or not title:
            malformed += 1
            continue
        content = html.unescape(re.sub(r"<[^>]*>", " ", str(item.get("description") or "")))
        jobs.append({"url": url, "source_url": url, "apply_url": url, "source": "Remote OK",
                     "title": title, "company": item.get("company") or "Unknown company",
                     "location": item.get("location") or "Not specified", "region": "Unknown",
                     "content": content[:3000], "posted_date": item.get("date") or ""})
    if malformed:
        raise DiscoveryError(f"{malformed} incomplete Remote OK job(s)", jobs)
    return jobs


class FeedPageIncomplete(DiscoveryError):
    def __init__(self, jobs, next_cursor):
        super().__init__("Additional Himalayas feed pages remain", jobs)
        self.next_cursor = next_cursor


def fetch_public_feed(source: str, cursor: str | None = None) -> list[dict]:
    endpoints = {"himalayas": "https://himalayas.app/jobs/api",
                 "startup_jobs": "https://startup.jobs/feeds/jobs", "remote_ok": "https://remoteok.com/api"}
    if source not in endpoints:
        raise ValueError(f"Unsupported public feed: {source}")
    params = {"limit": 20, **({"cursor": cursor} if cursor else {})} if source == "himalayas" else None
    response = requests.get(endpoints[source], params=params, timeout=15, headers={"User-Agent": "autopilot-jobhunt/0.4"})
    response.raise_for_status()
    if source == "himalayas":
        payload = response.json()
        jobs = himalayas_jobs(payload)
        if payload.get("nextCursor"):
            if not isinstance(payload["nextCursor"], str):
                raise ValueError("Invalid Himalayas continuation cursor")
            raise FeedPageIncomplete(jobs, payload["nextCursor"])
        return jobs
    return remote_ok_jobs(response.json()) if source == "remote_ok" else startup_jobs(response.content)


def verify_himalayas(job: dict) -> bool:
    """Check the public single-job endpoint before displaying a listing."""
    parsed = urlsplit(job.get("source_url", ""))
    if parsed.hostname != "himalayas.app" or not parsed.path.startswith("/companies/") or "/jobs/" not in parsed.path:
        raise ValueError("Invalid Himalayas listing URL")
    url = "https://himalayas.app/jobs/api" + parsed.path
    response = requests.get(url, timeout=15)
    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After", "")
        if retry_after.isdigit() and int(retry_after) <= 60:
            time.sleep(int(retry_after))
            response = requests.get(url, timeout=15)
    if response.status_code in (404, 410):
        return False
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("job"), dict):
        raise ValueError("Invalid Himalayas verification response")
    job["verified_open_at"] = datetime.now(UTC).isoformat()
    return True


def displayable(job: dict) -> bool:
    if job.get("source") != "himalayas":
        return True
    try:
        verified = datetime.fromisoformat(job["verified_open_at"])
        return 0 <= (datetime.now(UTC) - verified).total_seconds() <= 900 and float(job["expiry_date"]) > datetime.now(UTC).timestamp()
    except (KeyError, ValueError, TypeError):
        return False
