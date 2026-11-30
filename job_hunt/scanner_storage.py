"""Persist scan results before marking their URLs as processed."""
import json
import os
import tempfile
from functools import wraps
from pathlib import Path


class ScanBusy(RuntimeError):
    pass


def exclusive_scan(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        path = Path("state/.scan.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise ScanBusy("Another scan or state update is running; retry after it finishes") from exc
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ScanBusy("Another scan or state update is running; retry after it finishes") from exc
            try:
                return fn(*args, **kwargs)
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return run


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            name = handle.name
            json.dump(value, handle, indent=2)
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def save_results(last_file: Path, history_file: Path, jobs: list[dict], incomplete: bool) -> list[dict]:
    from datetime import UTC, datetime
    purge_himalayas(last_file, history_file)
    now = datetime.now(UTC).timestamp()
    jobs = [job for job in jobs if job.get("source") != "himalayas" or
            isinstance(job.get("expiry_date"), (int, float)) and job["expiry_date"] > now]
    history = json.loads(history_file.read_text(encoding="utf-8")) if history_file.exists() else []
    prior = json.loads(last_file.read_text(encoding="utf-8")) if incomplete and last_file.exists() else []
    if not isinstance(history, list) or not isinstance(prior, list):
        raise ValueError("Invalid scan results or history; existing files preserved")
    prior_by_url = {job["url"]: job for job in prior}
    merged = []
    for job in jobs:
        previous = prior_by_url.pop(job["url"], None)
        merged.append(previous if previous and "score" in previous and "score" not in job else job)
    merged = list(prior_by_url.values()) + merged
    existing = {job["url"]: index for index, job in enumerate(history)}
    for job in merged:
        if job["url"] in existing:
            index = existing[job["url"]]
            previous = history[index]
            if "score" in job or job.get("evaluation_status"):
                history[index] = job
            elif "score" not in previous and not previous.get("evaluation_status"):
                history[index] = {**previous, **{key: value for key, value in job.items() if value not in (None, "")}}
        else:
            existing[job["url"]] = len(history)
            history.append(job)
    write_json(history_file, history)
    write_json(last_file, merged)
    return merged


def update_source_status(outcomes: list[dict]) -> None:
    path = Path("state/source_status.json")
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not isinstance(existing, list) or any(not isinstance(item, dict) for item in existing):
        raise ValueError("Invalid source status; existing file preserved")
    keys = {(item.get("source"), item.get("query", "")) for item in outcomes}
    existing = [item for item in existing if (item.get("source"), item.get("query", "")) not in keys]
    write_json(path, existing + outcomes)


def new_csv_file(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = path
    index = 1
    while True:
        try:
            return candidate, candidate.open("x", newline="", encoding="utf-8")
        except FileExistsError:
            candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
            index += 1


def purge_himalayas(last_file: Path, history_file: Path, closed_urls=()) -> None:
    """Remove expired or confirmed closed Himalayas listings from managed state."""
    from datetime import UTC, datetime

    closed = set(closed_urls)
    now = datetime.now(UTC).timestamp()
    loaded = {}
    for path in (last_file, history_file):
        if not path.exists():
            continue
        jobs = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
            raise ValueError(f"Invalid results in {path}; existing file preserved")
        loaded[path] = jobs
        for job in jobs:
            expiry = job.get("expiry_date")
            if job.get("source") == "himalayas" and isinstance(expiry, (int, float)) and expiry <= now:
                closed.add(job.get("url"))
    candidates_file = history_file.parent / "company_candidates.json"
    candidates = None
    if candidates_file.exists():
        candidates = json.loads(candidates_file.read_text(encoding="utf-8"))
        if not isinstance(candidates, dict) or any(not isinstance(value, dict) for value in candidates.values()):
            raise ValueError("Invalid company candidates; existing files preserved")
        for candidate in candidates.values():
            listings = candidate.get("listings", [])
            if not isinstance(listings, list) or any(not isinstance(item, dict) for item in listings):
                raise ValueError("Invalid candidate listings; existing files preserved")
    for path, jobs in loaded.items():
        retained = [job for job in jobs if not (job.get("source") == "himalayas" and job.get("url") in closed)]
        if len(retained) != len(jobs):
            write_json(path, retained)
    if candidates is not None:
        changed = False
        for candidate in candidates.values():
            listings = candidate.get("listings", [])
            kept = [item for item in listings if not (
                item.get("source") == "himalayas" and (
                    item.get("url") in closed or
                    isinstance(item.get("expiry_date"), (int, float)) and item["expiry_date"] <= now
                )
            )]
            if len(kept) != len(listings):
                candidate["listings"] = kept
                changed = True
        if changed:
            write_json(candidates_file, candidates)


def pending_jobs(history_file: Path, prefixes: tuple[str, ...]) -> list[dict]:
    if not history_file.exists():
        return []
    history = json.loads(history_file.read_text(encoding="utf-8"))
    if not isinstance(history, list):
        raise ValueError("Invalid job history; existing file preserved")
    return [job for job in history if isinstance(job, dict) and "score" not in job
            and not job.get("evaluation_status") and str(job.get("source") or "").startswith(prefixes) and job.get("url")]


def pending_company_jobs(history_file: Path, company: str, seen: set[str]) -> list[dict]:
    if not history_file.exists():
        return []
    history = json.loads(history_file.read_text(encoding="utf-8"))
    if not isinstance(history, list):
        raise ValueError("Invalid job history; existing file preserved")
    return [job for job in history if isinstance(job, dict) and "score" not in job
            and not job.get("evaluation_status") and job.get("source") in (None, "careers") and job.get("url") not in seen
            and str(job.get("company") or "").casefold() == company.casefold() and job.get("url")]
