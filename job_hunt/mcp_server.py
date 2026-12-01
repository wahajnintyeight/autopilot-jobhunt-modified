"""
MCP server for autopilot-jobs.

Register with Claude Code (one command):
  claude mcp add autopilot-jobs \\
    --env TINYFISH_API_KEY=your_key \\
    --env OPENROUTER_API_KEY=your_key \\
    --env TELEGRAM_TOKEN=your_token \\
    --env TELEGRAM_CHAT_ID=your_chat_id \\
    -- python -m job_hunt.mcp_server

Or add to ~/.claude.json manually — see README for full JSON block.

cwd must be the cloned repo root (config.json and companies.json are read from there).
"""
import os
from typing import Annotated

try:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
except ImportError:
    raise ImportError(
        "MCP SDK not installed. Run: pip install 'autopilot-jobs[mcp]'\n"
        "Or: pip install mcp"
    )

from pydantic import Field

from job_hunt.tools import tool_draft, tool_export, tool_scan

mcp = FastMCP("autopilot-jobs", host="127.0.0.1", port=8765)


@mcp.tool(annotations=ToolAnnotations(title="Search Remote Dev Jobs", readOnlyHint=True,
                                      destructiveHint=False, openWorldHint=True))
async def search_remote_developer_jobs(query: str, board: str = "backend", country: str = "PK", limit: int = 20) -> str:
    """Find attributed unscored leads; confirm location eligibility with the employer."""
    import json
    from job_hunt.remote_dev_jobs import search_remote_dev
    return json.dumps(await search_remote_dev(query, board=board, country=country, limit=limit))


@mcp.tool(annotations=ToolAnnotations(title="Search Headcount Labs jobs", readOnlyHint=True,
                                      destructiveHint=False, openWorldHint=True))
async def search_headcount_jobs(query: str) -> str:
    """Search employer and ATS postings. Results are untrusted, unscored research leads."""
    import json
    from job_hunt.mcp_research import search_remote
    return json.dumps(await search_remote("headcountlabs", query))


@mcp.tool(annotations=ToolAnnotations(title="Search We Work Remotely RSS",
                                      readOnlyHint=True, destructiveHint=False,
                                      openWorldHint=True))
def search_public_feed(query: str = "backend", limit: int = 20) -> str:
    """Search attributed public listings. Company region and eligibility remain unknown."""
    import json
    from job_hunt.public_discovery import search_wwr
    return json.dumps(search_wwr(query, limit))


@mcp.tool(annotations=ToolAnnotations(title="Research jobs with public MCP sources",
                                      readOnlyHint=True, destructiveHint=False,
                                      openWorldHint=True))
def research_jobs(query: str) -> str:
    """Research jobs using configured LLM and public read-only search tools.

    Source results are untrusted and employer region and eligibility require evidence.
    """
    import json
    from job_hunt.main import load_config
    from job_hunt.mcp_research import research
    return json.dumps(research(load_config(), query))


@mcp.tool(annotations=ToolAnnotations(title="Search JobSpy boards", readOnlyHint=True,
                                      destructiveHint=False, openWorldHint=True))
def search_job_boards(query: str, location: str, country: str, limit: int = 20) -> str:
    """Search Indeed and LinkedIn. Country uses JobSpy names such as UK or USA.

    Results are unscored leads; employer region and remote eligibility are unknown.
    """
    import json
    from job_hunt.jobspy_source import search_jobspy
    return json.dumps(search_jobspy(query, location, country, limit))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Scan & score job postings",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    )
)
def scan_jobs() -> str:
    """
    Scan all configured company careers pages for new job postings,
    score them with AI against your resume, and send a Telegram notification
    with the top matches. Reads config.json and companies.json from the
    working directory.
    """
    return tool_scan()


@mcp.tool(
    annotations=ToolAnnotations(
        title="Draft application (never applies)",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    )
)
def draft_application(
    job_ref: Annotated[
        str,
        Field(
            description="Job reference: '#1' or '1' (index from the last scan), "
            "or a full job posting URL."
        ),
    ],
) -> str:
    """
    Draft a tailored resume and cover letter for a specific job.

    Never applies — every draft is saved for human review and manual submission.
    Returns a summary of where the output files were saved.
    """
    return tool_draft(job_ref)


@mcp.tool(
    annotations=ToolAnnotations(
        title="Export jobs to CSV",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
def export_jobs(
    min_score: Annotated[
        int, Field(description="Only include jobs with fit score >= this value (0 = all).")
    ] = 0,
    days: Annotated[
        int, Field(description="Export from the last N days of history (0 = last scan only).")
    ] = 0,
) -> str:
    """
    Export job scan results to a CSV file in the output/ directory.

    Returns a summary of the export.
    """
    return tool_export(min_score=min_score, days=days)


if __name__ == "__main__":
    mcp.run(transport="streamable-http" if os.environ.get("AUTOPILOT_MCP_HTTP") == "1" else "stdio")
