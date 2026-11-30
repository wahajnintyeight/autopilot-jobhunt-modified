"""Read-only OpeningsMCP client and opt-in discovery pipeline."""
import asyncio
import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from job_hunt import scanner
from job_hunt.company_candidates import record_candidates
from job_hunt.jobspy_discovery import _identity
from job_hunt.scanner_filters import DiscoveryError
from job_hunt.scanner_storage import (
    exclusive_scan,
    pending_jobs,
    save_results,
    update_source_status,
    write_json,
)

ALLOWED_TOOLS = {"search_jobs_by_company", "amazon_search_jobs", "apple_search_jobs", "google_search_jobs",
                 "meta_search_jobs", "tsmc_search_jobs", "flowxtra_search_jobs", "freehire_search_jobs",
                 "linkedin_search_jobs", "indeed_search_jobs", "jobindex_search_jobs", "104_search_jobs",
                 "cake_search_jobs", "mynavi_search_jobs"}


async def _request(url: str, tool: str, arguments: dict) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url, timeout=15, sse_read_timeout=30) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool, arguments)
            if result.isError:
                raise RuntimeError("; ".join(getattr(item, "text", "") for item in result.content) or "MCP tool failed")
            payload = result.structuredContent
            if payload is None:
                text = next((item.text for item in result.content if getattr(item, "type", "") == "text"), "")
                payload = json.loads(text)
            if not isinstance(payload, dict):
                raise ValueError("Invalid OpeningsMCP response")
            return payload


def _has_more_results(payload: dict, tool: str = "", arguments: dict | None = None) -> bool:
    arguments = arguments or {}
    pagination = payload.get("metadata", {}).get("pagination", {}) if isinstance(payload.get("metadata"), dict) else {}
    page = payload.get("page", payload.get("current_page", pagination.get("currentPage")))
    total_pages = payload.get("total_pages") or payload.get("last_page") or pagination.get("lastPage")
    if isinstance(page, int) and isinstance(total_pages, int) and page < total_pages:
        return True
    if tool == "apple_search_jobs" and type(page) is int and type(payload.get("total")) is int:
        return page * 20 < payload["total"]
    if tool in {"tsmc_search_jobs", "mynavi_search_jobs"} and type(payload.get("total")) is int:
        return arguments.get("page", 1) * (10 if tool == "tsmc_search_jobs" else 50) < payload["total"]
    if tool in {"amazon_search_jobs", "meta_search_jobs", "freehire_search_jobs"} and type(payload.get("total")) is int:
        return arguments.get("offset", 0) + len(payload.get("data") or []) < payload["total"]
    if tool in {"google_search_jobs", "linkedin_search_jobs"} and isinstance(payload.get("data"), list):
        return len(payload["data"]) >= (20 if tool == "google_search_jobs" else 10)
    return bool(payload.get("next_cursor") or payload.get("has_more"))


def _detail_query(tool: str, row: dict, arguments: dict) -> tuple[str, dict] | None:
    if tool == "search_jobs_by_company":
        job_id = row.get("job_id") or row.get("id")
        return ("get_job_detail_by_company", {"company": arguments["company"], "job_id": str(job_id)}) if job_id and arguments.get("company") else None
    provider = tool.removesuffix("_search_jobs")
    if tool not in ALLOWED_TOOLS or provider == tool:
        return None
    fields = {"indeed": ("job_key", ("key", "job_key")), "jobindex": ("tid", ("tid",)),
              "cake": ("path", ("path",)), "104": ("job_code", ("job_code", "jobCode")),
              "freehire": ("job_id", ("public_slug", "slug", "job_id", "id"))}
    argument, candidates = fields.get(provider, ("job_id", ("job_id", "id")))
    value = next((row.get(key) for key in candidates if row.get(key)), None)
    if not value:
        return None
    detail = {argument: str(value)}
    if provider == "indeed":
        country = row.get("country") or arguments.get("country")
        if not country:
            return None
        detail["country"] = str(country)
    return f"{provider}_get_job_detail", detail


def normalize_openings(payload: dict, tool: str, arguments: dict | None = None) -> list[dict]:
    rows = payload.get("data", payload.get("results"))
    if isinstance(rows, dict):
        rows = rows.get("data") if "data" in rows else rows.get("jobs")
    if not isinstance(rows, list):
        raise ValueError("OpeningsMCP response did not contain a job list")
    jobs = []
    malformed = 0
    for row in rows:
        if not isinstance(row, dict):
            malformed += 1
            continue
        url = str(row.get("url") or row.get("job_url") or "").strip()
        title = str(row.get("title") or row.get("job_title") or row.get("jobName") or row.get("headline") or "").strip()
        if urlsplit(url).scheme not in {"http", "https"} or not urlsplit(url).hostname or not title:
            malformed += 1
            continue
        company = row.get("company_name") or row.get("companyName") or row.get("company") or (arguments or {}).get("company")
        if isinstance(company, dict):
            company = company.get("name")
        if not company:
            company = {"amazon_search_jobs": "Amazon", "apple_search_jobs": "Apple", "meta_search_jobs": "Meta", "tsmc_search_jobs": "TSMC"}.get(tool, "Unknown company")
        location = row.get("location") or row.get("normalized_location") or row.get("locations") or row.get("jobAddrNoDesc") or row.get("area") or "Unknown"
        if isinstance(location, list):
            location = ", ".join(value for value in location if isinstance(value, str) and value.strip()) or "Unknown"
        if not isinstance(location, str):
            location = "Unknown"
        description = str(row.get("description") or row.get("snippet") or "")
        jobs.append({"url": url, "source_url": url, "source": f"openings:{tool}", "title": title,
                     "company": str(company), "location": location, "region": "Unknown",
                     "content": description[:3000], "snippet": description[:500],
                     "source_job_id": str(row.get("job_id") or row.get("id") or ""),
                     "detail_query": _detail_query(tool, row, arguments or {})})
    if malformed:
        raise DiscoveryError(f"{malformed} OpeningsMCP job(s) lacked a valid title or source URL", jobs)
    return jobs


def _mark_uncertain(outcome: dict, detail: str) -> None:
    if outcome.get("status") in (None, "success", "uncertain"):
        outcome.update(status="uncertain", detail=detail)


def _detail_content(detail: dict) -> str:
    fields = ("description", "job_description", "jobDescription", "about", "summary", "responsibilities",
              "qualifications", "basic_qualifications", "minimum_qualifications", "preferred_qualifications", "requirements")
    parts = []
    for field in fields:
        value = detail.get(field)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
        elif isinstance(value, list):
            parts.extend(item.strip() for item in value if isinstance(item, str) and item.strip())
    return "\n\n".join(parts)[:3000]


def _failure_status(exc: Exception) -> str:
    nested = getattr(exc, "exceptions", ())
    statuses = {_failure_status(item) for item in nested if isinstance(item, Exception)}
    if "authentication_required" in statuses:
        return "authentication_required"
    code = getattr(getattr(exc, "response", None), "status_code", None)
    message = str(exc).lower()
    if code == 401 or "unauthorized" in message or "authentication required" in message:
        return "authentication_required"
    if "unavailable" in statuses or isinstance(exc, ConnectionError) or any(text in message for text in ("connection refused", "all connection attempts failed", "name or service not known")):
        return "unavailable"
    return "failed"


@exclusive_scan
def run_openings_scan(config: dict) -> bool:
    cfg = config.get("openings_mcp", {})
    if not cfg.get("enabled"):
        scanner.logger.info("OpeningsMCP is disabled")
        return True
    queries = cfg.get("queries", [])
    if not isinstance(queries, list) or not queries:
        raise ValueError("OpeningsMCP requires at least one query")
    url = cfg.get("url", "http://127.0.0.1:8080")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Invalid OpeningsMCP server URL")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Remote OpeningsMCP servers require HTTPS")
    resume = Path(config.get("candidate", {}).get("resume_path", "resume/YOUR_RESUME.md")).read_text(encoding="utf-8")
    state = scanner.load_state()
    seen = set(state.get("seen_urls", []))
    identities = {_identity(value) for value in seen}
    jobs, errors, outcomes, incomplete = [], [], [], []
    incomplete_by_id = {}
    pending = pending_jobs(scanner.JOB_HISTORY_FILE, ("openings:",))
    pending_by_id = {_identity(job["url"]): job for job in pending}
    cursor_file = Path("state/openings_cursors.json")
    cursors = json.loads(cursor_file.read_text(encoding="utf-8")) if cursor_file.exists() else {}
    if not isinstance(cursors, dict) or any(value is not None and (type(value) is not int or value < 2) for value in cursors.values()):
        raise ValueError("Invalid OpeningsMCP cursor state; existing file preserved")
    cursor_updates = {}
    for query in queries:
        tool = query.get("tool") if isinstance(query, dict) else None
        arguments = query.get("arguments", {}) if isinstance(query, dict) else None
        if tool not in ALLOWED_TOOLS or not isinstance(arguments, dict):
            raise ValueError("Only configured OpeningsMCP search tools are supported")
        outcome = {"source": f"openings:{tool}", "query": json.dumps(arguments, sort_keys=True), "checked_at": datetime.now(UTC).isoformat(), "count": 0}
        try:
            payload = asyncio.run(_request(url, tool, arguments))
            payloads = [payload]
            cursor_key = f"{tool}:{json.dumps(arguments, sort_keys=True)}"
            automatic = tool == "search_jobs_by_company" and "page" not in arguments
            can_advance = automatic
            if automatic and cursors.get(cursor_key):
                try:
                    payloads.append(asyncio.run(_request(url, tool, {**arguments, "page": cursors[cursor_key]})))
                except Exception as exc:
                    can_advance = False
                    outcome.update(status="failed", detail=f"Continuation failed: {exc}")
            last_payload = payloads[-1]
            if _has_more_results(last_payload, tool, arguments):
                outcome.setdefault("status", "uncertain")
                outcome.setdefault("detail", "Additional result pages remain")
            rows = []
            for page in payloads:
                provider_error = page.get("error") or page.get("errors")
                if provider_error:
                    can_advance = False
                    outcome.update(status=_failure_status(RuntimeError(str(provider_error))), detail=str(provider_error))
                    if "data" not in page and "results" not in page:
                        continue
                try:
                    rows.extend(normalize_openings(page, tool, arguments))
                except DiscoveryError as exc:
                    rows.extend(exc.jobs)
                    can_advance = False
                    _mark_uncertain(outcome, str(exc))
            if can_advance and type(last_payload.get("page")) is int and type(last_payload.get("total_pages")) is int:
                page, total = last_payload["page"], last_payload["total_pages"]
                cursor_updates[cursor_key] = page + 1 if page < total else None
            detail_count = 0
            query_incomplete = set()
            for job in rows:
                key = _identity(job["url"])
                if key in pending_by_id:
                    previous = pending_by_id[key]
                    job.update(url=previous["url"], source=previous["source"])
                    if not job["content"]:
                        job.update(content=previous.get("content", ""), snippet=previous.get("snippet", ""))
                if key in incomplete_by_id and job["content"]:
                    incomplete.remove(incomplete_by_id.pop(key))
                    query_incomplete.discard(key)
                    jobs.append(job)
                elif key not in identities:
                    identities.add(key)
                    if not job["content"] and job["detail_query"] and detail_count < 5:
                        detail_count += 1
                        try:
                            detail_tool, detail_args = job["detail_query"]
                            detail = asyncio.run(_request(url, detail_tool, detail_args))
                            job["content"] = _detail_content(detail)
                        except Exception as exc:
                            _mark_uncertain(outcome, f"Some job details could not be retrieved: {exc}")
                    if job["content"]:
                        jobs.append(job)
                    else:
                        incomplete.append(job)
                        incomplete_by_id[key] = job
                        query_incomplete.add(key)
                    outcome["count"] += 1
            if query_incomplete:
                _mark_uncertain(outcome, "Some jobs have no description and remain retryable")
            outcome.setdefault("status", "success")
        except ImportError:
            outcome.update(status="unavailable", detail="Install the mcp optional dependency")
        except Exception as exc:
            outcome.update(status=_failure_status(exc), detail=str(exc))
        outcomes.append(outcome)
        if outcome["status"] != "success":
            errors.append(f"{tool}: {outcome.get('detail', outcome['status'])}")
    enabled_sources = {f"openings:{query['tool']}" for query in queries}
    pending_detail_budget = 5
    for job in pending:
        if job.get("source") not in enabled_sources:
            continue
        identity = _identity(job["url"])
        if identity in identities:
            continue
        identities.add(identity)
        if not job.get("content") and job.get("detail_query") and pending_detail_budget:
            pending_detail_budget -= 1
            try:
                detail_tool, detail_args = job["detail_query"]
                detail = asyncio.run(_request(url, detail_tool, detail_args))
                job["content"] = _detail_content(detail)
            except Exception as exc:
                errors.append(f"Pending job detail failed: {exc}")
        if job.get("content"):
            jobs.append(job)
        else:
            incomplete.append(job)
            errors.append(f"Pending job has no description: {job['url']}")
    record_candidates(jobs + incomplete)
    scored = list(incomplete)
    candidate = config.get("candidate", {})
    minimum, top_n = candidate.get("min_score", 55), candidate.get("top_n", 5)
    webhook = config.get("discord", {}).get("webhook_url")
    scanner._score_and_publish_jobs(jobs, resume, config, source_label="OpeningsMCP", seen_urls=seen,
                                    all_scored_jobs=scored, errors=errors, min_score=minimum, top_n=top_n,
                                    discord_configured=scanner._is_configured_secret(webhook), discord_webhook=webhook)
    top = sorted((job for job in scored if job.get("score", 0) >= minimum and job.get("worth_applying", True)), key=lambda item: item["score"], reverse=True)[:top_n]
    for job in scored:
        job["scan_date"] = datetime.now(UTC).strftime("%Y-%m-%d")
    saved = save_results(scanner.LAST_SCAN_FILE, scanner.JOB_HISTORY_FILE, scored, bool(errors))
    pending_count = sum("score" not in job and not job.get("evaluation_status") for job in scored)
    outcomes.append({"source": "pending", "query": "OpeningsMCP", "checked_at": datetime.now(UTC).isoformat(),
                     "status": "uncertain" if pending_count else "success", "count": pending_count,
                     "detail": "Jobs need scoring, a description, or an availability check" if pending_count else ""})
    update_source_status(outcomes)
    state["seen_urls"] = list(seen)
    state["last_scan"] = datetime.now(UTC).isoformat()
    scanner.save_state(state)
    if cursor_updates:
        cursors.update(cursor_updates)
        write_json(cursor_file, cursors)
    if saved:
        scanner._export_to_csv(saved, "OpeningsMCP results")
    tg = config.get("telegram", {})
    if scanner._telegram_configured(config):
        date = datetime.now().strftime("%d %b %Y")
        if errors:
            scanner.send_telegram(tg["token"], tg["chat_id"], "<b>OpeningsMCP scan incomplete</b>\n" + "\n".join(escape(error) for error in errors))
        if top:
            scanner.send_telegram(tg["token"], tg["chat_id"], scanner.format_telegram_message(top, date))
        elif not errors:
            scanner.send_telegram(tg["token"], tg["chat_id"], f"<b>OpeningsMCP — {date}</b>\nNo new matches today.")
    return not errors
