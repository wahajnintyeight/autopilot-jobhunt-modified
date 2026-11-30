#!/usr/bin/env python3
"""
Usage:
  autopilot init              — set up working directory (first-time pip install setup)
  autopilot scan              — run daily job scan
  autopilot draft #1          — draft application for job #1 from last scan
  autopilot draft https://... — draft application for a specific URL
  autopilot export            — export last scan to CSV (output/jobs_YYYY-MM-DD.csv)
  autopilot export --min 60   — export only jobs with score >= 60
  autopilot export --days 7   — export jobs from last 7 days (requires scan history)
  autopilot export --days 7 --min 60  — combine filters
  autopilot apify            — run the Apify LinkedIn scrape + scoring pipeline
  autopilot jobspy           — run configured JobSpy sources
  autopilot feeds            — run configured public feeds
  autopilot openings         — query configured OpeningsMCP sources
  autopilot ui               — serve the local read-only monitoring dashboard
  autopilot mcp               — run the MCP server over stdio (for Claude Code)
"""
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

from job_hunt.scanner_storage import exclusive_scan

_PLACEHOLDERS = {
    "YOUR_TINYFISH_API_KEY", "your_tinyfish_api_key_here",
    "YOUR_OPENROUTER_API_KEY", "your_openrouter_api_key_here",
    "YOUR_DEEPSEEK_API_KEY", "your_deepseek_api_key_here",
    "YOUR_HF_TOKEN", "your_hf_token_here",
    "YOUR_ANTHROPIC_API_KEY", "your_anthropic_api_key_here",
}


def _is_placeholder(val: str) -> bool:
    return val in _PLACEHOLDERS or val.startswith("YOUR_") or val.endswith("_HERE") or val.endswith("_here")


def _use_env(val: str | None) -> bool:
    """An env var overrides config.json only if it's set and not a placeholder.

    Without the placeholder guard, the default `.env` template (which `autopilot
    init` writes with `your_..._here` values) would clobber real keys in
    config.json — the classic "config.json and .env don't compose" bug.
    """
    if not val:
        return False
    return not _is_placeholder(val)


def load_config(*, require_tinyfish: bool = True) -> dict:
    load_dotenv(dotenv_path=Path(".env"), override=True)
    p = Path("config.json")
    if not p.exists():
        sys.exit("config.json not found.\nRun 'autopilot init' to set up your working directory.")

    config = json.loads(p.read_text())

    env_mapping = {
        "TINYFISH_API_KEY": "tinyfish_api_key",
        "APIFY_API_TOKEN": "apify_api_token",
        "LLM_PROVIDER": "llm_provider",
        "OPENROUTER_API_KEY": "openrouter_api_key",
        "OPENROUTER_MODEL": "openrouter_model",
        "OPENROUTER_FALLBACK_MODELS": "openrouter_fallback_models",
        "DEEPSEEK_API_KEY": "deepseek_api_key",
        "DEEPSEEK_MODEL": "deepseek_model",
        "DEEPSEEK_FALLBACK_MODELS": "deepseek_fallback_models",
        "MISTRAL_API_KEY": "mistral_api_key",
        "MISTRAL_API_KEYS": "mistral_api_key",
        "MISTRAL_MODEL": "mistral_model",
        "MISTRAL_FALLBACK_MODELS": "mistral_fallback_models",
        "GOOGLE_KEY": "google_api_key",
        "GOOGLE_API_KEY": "google_api_key",
        "GOOGLE_API_KEYS": "google_api_key",
        "GEMINI_API_KEY": "google_api_key",
        "GEMINI_API_KEYS": "google_api_key",
        "GOOGLE_MODEL": "google_model",
        "GEMINI_MODEL": "google_model",
        "GOOGLE_FALLBACK_MODELS": "google_fallback_models",
        "GEMINI_FALLBACK_MODELS": "google_fallback_models",
        "HF_TOKEN": "huggingface_api_key",
        "HUGGINGFACEHUB_API_TOKEN": "huggingface_api_key",
        "HUGGINGFACE_MODEL": "huggingface_model",
        "HUGGINGFACE_FALLBACK_MODELS": "huggingface_fallback_models",
        "CLAUDE_CLI_MODEL": "claude_cli_model",
        "ANTHROPIC_API_KEY": "anthropic_api_key",
        "ANTHROPIC_MODEL": "anthropic_model",
    }

    for env_key, config_key in env_mapping.items():
        val = os.getenv(env_key)
        if val is not None and _use_env(val):
            if env_key == "OPENROUTER_FALLBACK_MODELS":
                config[config_key] = [m.strip() for m in val.split(",")]
            else:
                config[config_key] = val

    discord_webhook = os.getenv("DISCORD_WEBHOOK_URL") if _use_env(os.getenv("DISCORD_WEBHOOK_URL")) else None
    if discord_webhook:
        if "discord" not in config:
            config["discord"] = {}
        config["discord"]["webhook_url"] = discord_webhook

    tinyfish_key = config.get("tinyfish_api_key", "")
    if require_tinyfish and (not tinyfish_key or _is_placeholder(tinyfish_key)):
        sys.exit(
            "TINYFISH_API_KEY not set.\n"
            "Add it to your .env file: TINYFISH_API_KEY=sk-tinyfish-...\n"
            "Get a key at https://agent.tinyfish.ai"
        )

    tg_token = os.getenv("TELEGRAM_TOKEN") if _use_env(os.getenv("TELEGRAM_TOKEN")) else None
    tg_chat_id = os.getenv("TELEGRAM_CHAT_ID") if _use_env(os.getenv("TELEGRAM_CHAT_ID")) else None
    if tg_token or tg_chat_id:
        if "telegram" not in config:
            config["telegram"] = {}
        if tg_token:
            config["telegram"]["token"] = tg_token
        if tg_chat_id:
            config["telegram"]["chat_id"] = tg_chat_id

    cand_name = os.getenv("CANDIDATE_NAME")
    cand_resume = os.getenv("RESUME_PATH")
    cand_min_score = os.getenv("MIN_SCORE")
    cand_top_n = os.getenv("TOP_N")
    if cand_name or cand_resume or cand_min_score or cand_top_n:
        if "candidate" not in config:
            config["candidate"] = {}
        if cand_name:
            config["candidate"]["name"] = cand_name
        if cand_resume:
            config["candidate"]["resume_path"] = cand_resume
        if cand_min_score:
            config["candidate"]["min_score"] = int(cand_min_score)
        if cand_top_n:
            config["candidate"]["top_n"] = int(cand_top_n)

    return config


def load_companies() -> list:
    p = Path("companies.json")
    if not p.exists():
        sys.exit("companies.json not found.\nRun 'autopilot init' to set up your working directory.")
    return json.loads(p.read_text())


def init_project() -> None:
    import importlib.resources as pkg_resources

    cwd = Path.cwd()
    data_pkg = pkg_resources.files("job_hunt.data")

    def _copy(src_name: str, dest: Path, label: str) -> None:
        if dest.exists():
            print(f"  {dest.name} already exists, skipping")
        else:
            dest.write_text(data_pkg.joinpath(src_name).read_text(encoding="utf-8"), encoding="utf-8")
            print(f"✓ {label}")

    _copy("companies.json", cwd / "companies.json", "companies.json created (companies pre-loaded)")
    _copy("config.example.json", cwd / "config.json", "config.json created — fill in your API keys and profile")
    _copy("env_example", cwd / ".env", ".env created — fill in your API keys")

    resume_dir = cwd / "resume"
    resume_dir.mkdir(exist_ok=True)
    _copy("resume_template.md", resume_dir / "YOUR_RESUME.md", "resume/YOUR_RESUME.md created — replace with your resume")

    (cwd / "state").mkdir(exist_ok=True)
    (cwd / "output").mkdir(exist_ok=True)

    print("\nNext:")
    print("  1. Edit config.json — set your name, profile, and API keys")
    print("  2. Replace resume/YOUR_RESUME.md with your actual resume")
    print("  3. Run: autopilot scan")


LAST_SCAN_FILE = Path("state/last_scan.json")
JOB_HISTORY_FILE = Path("state/job_history.json")

EXPORT_FIELDS = [
    "Company", "Role", "Location", "Application URL",
    "Score (%)", "Stack", "Region", "Reason", "Worth Applying", "Scan Date", "Source", "Source URL",
]


def _job_to_row(j: dict) -> dict:
    worth = j.get("worth_applying")
    return {
        "Company": j.get("company", ""),
        "Role": j.get("extracted_title") or j.get("title", ""),
        "Location": j.get("location_remote") or j.get("location", ""),
        "Application URL": j.get("apply_url") or j.get("url", ""),
        "Score (%)": j.get("score", ""),
        "Stack": j.get("stack", ""),
        "Region": j.get("region", ""),
        "Reason": j.get("reason", ""),
        "Worth Applying": "Yes" if worth else ("No" if worth is False else ""),
        "Scan Date": j.get("scan_date", ""),
        "Source": j.get("source", ""), "Source URL": j.get("source_url", ""),
    }


def _parse_export_args(argv: list[str]) -> tuple[int, int]:
    """Parse --min / --days flags for the export command. No API keys required."""
    min_score = 0
    days = 0
    if "--min" in argv:
        idx = argv.index("--min")
        try:
            min_score = int(argv[idx + 1])
        except (IndexError, ValueError):
            sys.exit("--min requires an integer, e.g. --min 60")
    if "--days" in argv:
        idx = argv.index("--days")
        try:
            days = int(argv[idx + 1])
        except (IndexError, ValueError):
            sys.exit("--days requires an integer, e.g. --days 7")
    return min_score, days


@exclusive_scan
def export_jobs(min_score: int = 0, days: int = 0) -> None:
    from job_hunt.scanner_storage import purge_himalayas
    purge_himalayas(LAST_SCAN_FILE, JOB_HISTORY_FILE)
    if days > 0:
        if not JOB_HISTORY_FILE.exists():
            sys.exit(
                "No history yet. Run 'autopilot scan' at least once after this update."
            )
        all_jobs: list[dict] = json.loads(JOB_HISTORY_FILE.read_text())
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        jobs = [j for j in all_jobs if j.get("scan_date", "9999") >= cutoff]
        source_label = f"last {days} days"
    else:
        if not LAST_SCAN_FILE.exists():
            sys.exit("No scan found. Run: autopilot scan")
        jobs = json.loads(LAST_SCAN_FILE.read_text())
        source_label = "last scan"

    from job_hunt.public_feeds import displayable
    filtered = [j for j in jobs if j.get("score", 0) >= min_score and j.get("source") != "himalayas" and displayable(j)]

    if not filtered:
        print(f"No jobs with score >= {min_score} in {source_label}")
        return

    date_str = datetime.now().strftime("%Y-%m-%d")
    suffix = f"_last{days}d" if days else ""
    out_path = Path("output") / f"jobs_{date_str}{suffix}.csv"
    out_path.parent.mkdir(exist_ok=True)

    from job_hunt.scanner_storage import new_csv_file
    out_path, csv_file = new_csv_file(out_path)
    with csv_file as fh:
        writer = csv.DictWriter(fh, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        for j in filtered:
            writer.writerow(_job_to_row(j))

    print(f"Exported {len(filtered)} jobs ({source_label}) → {out_path}")
    if min_score:
        print(f"Filter: score >= {min_score} (skipped {len(jobs) - len(filtered)})")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)

    cmd = sys.argv[1].lower()

    if cmd == "init":
        init_project()
        return

    # mcp starts the stdio server; it loads config lazily per tool call, so it
    # must NOT require config.json to exist just to launch.
    if cmd == "mcp":
        from job_hunt.mcp_server import mcp
        mcp.run()
        return

    if cmd == "service":
        from job_hunt.service import run_service
        run_service()
        return

    if cmd == "logs":
        from job_hunt.log_tail import tail_file
        tail_file(os.getenv("AUTOPILOT_LOG_FILE", "scan.log"))
        return

    if cmd == "ui":
        from job_hunt.ui_server import main as run_ui_server
        run_ui_server(sys.argv[2:])
        return

    if cmd == "jobspy-scan":
        from job_hunt.discovery_scan import run_jobspy_scan
        print(json.dumps(run_jobspy_scan(load_config()), indent=2))
        return

    if cmd == "research":
        from job_hunt.mcp_research import research
        if len(sys.argv) < 3:
            sys.exit("Usage: autopilot research QUERY")
        print(json.dumps(research(load_config(), " ".join(sys.argv[2:])), indent=2))
        return

    if cmd == "jobspy":
        import argparse
        from job_hunt.jobspy_source import search_jobspy
        parser = argparse.ArgumentParser(prog="autopilot jobspy")
        parser.add_argument("query")
        parser.add_argument("--location", required=True)
        parser.add_argument("--country", required=True, help="JobSpy country name, e.g. UK or USA")
        parser.add_argument("--limit", type=int, default=20)
        parser.add_argument("--save", action="store_true", help="Save unscored leads for dashboard review")
        args = parser.parse_args(sys.argv[2:])
        result = search_jobspy(args.query, args.location, args.country, args.limit)
        if args.save:
            from job_hunt.discovery_store import save_jobspy_results
            result["saved"] = save_jobspy_results(result)
        print(json.dumps(result, indent=2))
        return

    # export reads local scan state only — no API keys needed, so skip load_config()
    if cmd == "export":
        min_score, days = _parse_export_args(sys.argv)
        export_jobs(min_score=min_score, days=days)
        return

    config = load_config(require_tinyfish=False) if cmd in {"apify", "jobspy", "feeds", "openings"} else load_config()

    if cmd == "scan":
        from job_hunt.scanner import run_scan
        if run_scan(config, load_companies()) is False:
            sys.exit("Scan incomplete; check source status and logs.")

    elif cmd == "apify":
        from job_hunt.scanner import run_apify_scan
        if run_apify_scan(config) is False:
            sys.exit("Scan incomplete; check source status and logs.")

    elif cmd == "jobspy":
        from job_hunt.jobspy_discovery import run_jobspy_scan
        if run_jobspy_scan(config) is False:
            sys.exit("Scan incomplete; check source status and logs.")

    elif cmd == "feeds":
        from job_hunt.public_feed_scan import run_public_feeds
        if run_public_feeds(config) is False:
            sys.exit("Scan incomplete; check source status and logs.")

    elif cmd == "openings":
        from job_hunt.openings_discovery import run_openings_scan
        if run_openings_scan(config) is False:
            sys.exit("Scan incomplete; check source status and logs.")

    elif cmd == "draft":
        if len(sys.argv) < 3:
            sys.exit("Usage: autopilot draft #N  or  autopilot draft URL")
        from job_hunt.drafter import draft_application
        draft_application(config, sys.argv[2])

    else:
        sys.exit(f"Unknown command: {cmd}\nUse: init | scan | apify | jobspy | feeds | openings | service | logs | ui | draft | export | mcp")


if __name__ == "__main__":
    main()
