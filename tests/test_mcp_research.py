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
