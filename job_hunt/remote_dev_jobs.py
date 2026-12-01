"""Read-only Remote Dev Jobs discovery through the publisher's public MCP."""
from __future__ import annotations

import asyncio
from html.parser import HTMLParser
from urllib.parse import urlsplit

ENDPOINT = "https://www.remotefrontendjobs.com/mcp"
BOARD_HOSTS = {"backend": "www.remotebackendjobs.com", "frontend": "www.remotefrontendjobs.com", "java": "www.remotejavajobs.com"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def normalize(payload: dict, board: str, country: str = "PK") -> list[dict]:
    if not isinstance(payload, dict) or payload.get("board") != board or not isinstance(payload.get("jobs"), list):
        raise ValueError("Unexpected source response")
    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            raise ValueError("Unexpected job record")
        url = item.get("url")
        parsed = urlsplit(url if isinstance(url, str) else "")
        if parsed.scheme != "https" or parsed.hostname != BOARD_HOSTS[board] or parsed.username or parsed.password:
            raise ValueError("Unexpected listing URL")
        if not isinstance(item.get("title"), str) or not isinstance(item.get("company"), str):
            raise ValueError("Missing job title or company")
        parser = _Text()
        parser.feed(str(item.get("snippet") or "")[:10000])
        jobs.append({"title": item["title"], "company": item["company"], "url": url,
                     "location": str(item.get("geo") or ("Worldwide" if item.get("worldwide") else "Unknown")),
                     "content": " ".join(" ".join(parser.parts).split())[:3000],
                     "posted_date": str(item.get("postedAt") or ""), "source": f"remote_dev_{board}",
                     "company_region": "unknown", "remote_eligibility": "unknown", "sponsorship": "unknown",
                     "eligibility_note": f"Source filtered for {country}; verify on original posting"})
    return jobs


async def search_remote_dev(query: str, *, board: str = "backend", country: str = "PK", limit: int = 20) -> dict:
    if not isinstance(query, str) or not query.strip() or len(query) > 200 or board not in BOARD_HOSTS or not 1 <= limit <= 20:
        raise ValueError("Invalid query, board or limit")
    if not isinstance(country, str) or not country.strip() or len(country) > 60:
        raise ValueError("Invalid country")
    status = {"source": f"remote_dev_{board}", "query": query, "location": "remote", "country": country}
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async with asyncio.timeout(30):
            async with streamablehttp_client(ENDPOINT) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("search_jobs", {"query": query, "board": board, "country": country, "limit": limit})
                    if result.isError:
                        raise RuntimeError("Source reported an error")
                    jobs = normalize(result.structuredContent, board, country)
        status.update(status="returned_results" if jobs else "no_matches", count=len(jobs))
        return {"jobs": jobs, "sources": [status]}
    except Exception as exc:
        status.update(status="failed", error=type(exc).__name__)
        return {"jobs": [], "sources": [status]}
