import json
from types import SimpleNamespace

import pytest

from job_hunt.mcp_research import research, search_remote


class Message:
    def __init__(self, calls=None, content=None):
        self.tool_calls = calls
        self.content = content
    def model_dump(self, **kwargs):
        return {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "himalayas", "arguments": '{"query":"backend"}'}}]}


def test_research_calls_only_explicit_search_tool():
    call = SimpleNamespace(id="1", function=SimpleNamespace(name="himalayas", arguments='{"query":"backend"}'))
    messages = [Message([call]), Message(content="Review the original listing.")]
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: SimpleNamespace(choices=[SimpleNamespace(message=messages.pop(0))]))))
    result = research({}, "Find backend jobs", client=client, search=lambda source, term: {"source": source, "status": "returned", "data": term})
    assert result["sources"][0]["data"] == "backend"
    assert result["answer"] == "Review the original listing."


def test_remote_rejects_unknown_source():
    import asyncio
    with pytest.raises(ValueError):
        asyncio.run(search_remote("unsafe", "backend"))


def test_research_uses_next_provider_when_primary_fails(monkeypatch):
    from job_hunt import mcp_research
    def fail(**kwargs):
        raise RuntimeError('provider unavailable')
    failing = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fail)))
    working = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(message=Message(content='done'))]))))
    monkeypatch.setattr(mcp_research, '_research_clients', lambda config: iter([(failing, 'bad'), (working, 'good')]))
    assert research({}, 'Find backend jobs')['answer'] == 'done'


def test_openings_missing_is_unavailable(monkeypatch):
    import asyncio
    from job_hunt import mcp_research
    monkeypatch.setattr(mcp_research, 'openings_binary', lambda: None)
    result = asyncio.run(mcp_research.search_openings('openings_jobindex', 'backend'))
    assert result['status'] == 'unavailable'


def test_openings_rejects_unlisted_tools():
    import asyncio
    from job_hunt import mcp_research
    with pytest.raises(ValueError):
        asyncio.run(mcp_research.search_openings('delete_account', 'backend'))


def test_headcount_uses_public_search_schema(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    import mcp
    import mcp.client.streamable_http as transport
    captured = {}

    class Session:
        def __init__(self, read, write):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def initialize(self):
            pass
        async def call_tool(self, name, arguments):
            captured.update(name=name, arguments=arguments)
            return SimpleNamespace(isError=False, content=[SimpleNamespace(type='text', text='results')])

    @asynccontextmanager
    async def client(url):
        captured['url'] = url
        yield None, None, None

    monkeypatch.setattr(mcp, 'ClientSession', Session)
    monkeypatch.setattr(transport, 'streamablehttp_client', client)
    result = asyncio.run(search_remote('headcountlabs', 'backend engineer'))
    assert result['status'] == 'returned'
    assert captured == {'url': 'https://api.headcountlabs.com/mcp/public', 'name': 'search_jobs', 'arguments': {'filters': {'q': 'backend engineer'}, 'limit': 10}}
