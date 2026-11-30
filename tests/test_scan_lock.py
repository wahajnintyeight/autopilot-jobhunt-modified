import subprocess
import sys
from pathlib import Path

import pytest

from job_hunt import (
    jobspy_discovery,
    main,
    openings_discovery,
    public_feed_scan,
    scanner,
    ui_server,
)
from job_hunt.scanner_storage import ScanBusy, exclusive_scan


def test_scan_lock_rejects_another_process_and_releases(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = str(Path(__file__).resolve().parents[1])
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from job_hunt.scanner_storage import exclusive_scan; "
        "exclusive_scan(lambda: None)()"
    )

    @exclusive_scan
    def hold():
        return subprocess.run([sys.executable, "-c", code, root], capture_output=True, text=True)

    blocked = hold()
    assert blocked.returncode != 0 and "Another scan or state update is running" in blocked.stderr
    after = subprocess.run([sys.executable, "-c", code, root], capture_output=True, text=True)
    assert after.returncode == 0


def test_all_scan_entry_points_use_shared_lock():
    for fn in (scanner.run_scan, scanner.run_apify_scan, jobspy_discovery.run_jobspy_scan,
               openings_discovery.run_openings_scan, public_feed_scan.run_public_feeds):
        assert hasattr(fn, "__wrapped__")


def test_dashboard_reads_while_state_updates_are_locked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ui_server, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(ui_server, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "LOG_FILE", tmp_path / "scan.log")

    @exclusive_scan
    def hold():
        dashboard = ui_server.build_dashboard()
        assert "summary" in dashboard
        with pytest.raises(ScanBusy):
            ui_server._verify_candidate({})
        with pytest.raises(ScanBusy):
            ui_server._approve_candidate({})
        with pytest.raises(ScanBusy):
            main.export_jobs()

    hold()
