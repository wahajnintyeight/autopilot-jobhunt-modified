import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from job_hunt.remote_dev_jobs import normalize, search_remote_dev


def test_normalization_preserves_attribution_and_unknown_eligibility():
    url = 'https://www.remotebackendjobs.com/job-1?utm_source=mcp&utm_medium=assistant'
    payload = {'board': 'backend', 'jobs': [{'title': 'Backend Engineer', 'company': 'Example', 'url': url, 'geo': 'Pakistan', 'snippet': '<p>Node.js</p>'}]}
    job = normalize(payload, 'backend')[0]
    assert job['url'] == url and job['content'] == 'Node.js'
    assert job['remote_eligibility'] == 'unknown'
    payload['jobs'][0]['url'] = 'https://evil.example/job'
    with pytest.raises(ValueError):
        normalize(payload, 'backend')


def test_source_failure_is_not_empty_success(monkeypatch):
    import mcp.client.streamable_http as transport
    @asynccontextmanager
    async def broken(url):
        raise OSError('offline')
        yield
    monkeypatch.setattr(transport, 'streamablehttp_client', broken)
    result = asyncio.run(search_remote_dev('node'))
    assert result['sources'][0]['status'] == 'failed'


def test_source_query_and_country_filter(monkeypatch):
    import mcp
    import mcp.client.streamable_http as transport
    captured = {}
    class Session:
        def __init__(self, *args): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def initialize(self): pass
        async def call_tool(self, name, args):
            captured.update(name=name, args=args)
            return SimpleNamespace(isError=False, structuredContent={'board': 'backend', 'jobs': []})
    @asynccontextmanager
    async def client(url):
        yield None, None, None
    monkeypatch.setattr(mcp, 'ClientSession', Session)
    monkeypatch.setattr(transport, 'streamablehttp_client', client)
    result = asyncio.run(search_remote_dev('node'))
    assert captured['args'] == {'query': 'node', 'board': 'backend', 'country': 'PK', 'limit': 20}
    assert result['sources'][0]['status'] == 'no_matches'
