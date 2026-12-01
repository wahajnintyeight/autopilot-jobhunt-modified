"""Conservative job listing identity for deduplication."""
from urllib.parse import parse_qs, urlsplit, urlunsplit
import re


def job_identity(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
        if parts.scheme not in ("http", "https") or not host:
            return url
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            match = re.search(r"/jobs/view/(?:[^/?]*-)?(\d+)", parts.path)
            if match:
                return "linkedin:" + match.group(1)
        if host == "indeed.com" or host.endswith(".indeed.com") or host.endswith(".indeed.co.uk"):
            key = parse_qs(parts.query).get("jk", [""])[0]
            if key:
                return "indeed:" + key
        # Preserve query parameters for other providers, which may encode job IDs.
        return urlunsplit((parts.scheme.lower(), host, parts.path.rstrip("/") or "/", parts.query, ""))
    except (TypeError, ValueError):
        return str(url)
