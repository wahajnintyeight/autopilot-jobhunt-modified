"""Search the attributed We Work Remotely public programming RSS feed."""
from __future__ import annotations

from html.parser import HTMLParser
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import requests

FEED = "https://weworkremotely.com/categories/remote-programming-jobs.rss"


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
    def handle_data(self, data):
        self.parts.append(data)


def _plain(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())[:3000]


def search_wwr(query: str = "backend", limit: int = 20, *, get=requests.get) -> dict:
    if not query.strip() or len(query) > 200 or not 1 <= limit <= 25:
        raise ValueError("Query must be 1–200 characters and limit must be 1–25")
    status = {"source": "we_work_remotely", "query": query, "location": "", "country": ""}
    try:
        response = get(FEED, timeout=(5, 20), headers={"User-Agent": "AutopilotJobhunt/1.0 (personal job discovery)"}, stream=True)
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > 2_000_000:
                raise ValueError("RSS feed exceeds size limit")
            chunks.append(chunk)
        payload = b"".join(chunks)
        if re.search(br'<!\s*(DOCTYPE|ENTITY)', payload, re.I):
            raise ValueError("Unsupported RSS declaration")
        root = ET.fromstring(payload)
        if root.find('channel') is None:
            raise ValueError("Invalid RSS feed")
        jobs = []
        for item in root.findall('./channel/item'):
            raw_title = (item.findtext('title') or '').strip()
            description = _plain(item.findtext('description') or '')
            if query.casefold() not in (raw_title + ' ' + description).casefold():
                continue
            url = (item.findtext('link') or '').strip()
            parsed = urlsplit(url)
            if parsed.scheme != 'https' or parsed.hostname not in ('weworkremotely.com', 'www.weworkremotely.com'):
                continue
            company, sep, title = raw_title.partition(': ')
            jobs.append({'title': title if sep else raw_title, 'company': company if sep else '',
                         'location': (item.findtext('region') or '').strip() or 'Unknown',
                         'url': url, 'content': description, 'posted_date': item.findtext('pubDate') or '',
                         'source': 'we_work_remotely', 'company_region': 'unknown',
                         'remote_eligibility': 'unknown', 'sponsorship': 'unknown'})
            if len(jobs) >= limit:
                break
        status.update(status='returned_results' if jobs else 'no_matches', count=len(jobs))
        return {'jobs': jobs, 'sources': [status]}
    except (requests.RequestException, ValueError, ET.ParseError) as exc:
        status.update(status='failed', error=type(exc).__name__)
        return {'jobs': [], 'sources': [status]}
