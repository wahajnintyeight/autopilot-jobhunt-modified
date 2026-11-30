import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from job_hunt import ui_server


@pytest.fixture
def dashboard_server(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    static = tmp_path / "ui"
    static.mkdir()
    (static / "index.html").write_text("<html>dashboard</html>")
    monkeypatch.setattr(ui_server, "STATIC_DIR", static)
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "build_dashboard", lambda: {"summary": {"new_jobs": 2}})
    server = ui_server.ThreadingHTTPServer(("127.0.0.1", 0), ui_server.DashboardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


def test_dashboard_serves_api_static_and_fallback(dashboard_server):
    with urlopen(dashboard_server + "/api/dashboard") as response:
        assert json.load(response)["summary"]["new_jobs"] == 2
        assert response.headers["Cache-Control"] == "no-store"
    for path in ("/", "/history"):
        with urlopen(dashboard_server + path) as response:
            assert b"dashboard" in response.read()
    with pytest.raises(HTTPError) as error:
        urlopen(dashboard_server + "/%2e%2e/secret")
    assert error.value.code == 404


def test_dashboard_rejects_invalid_writes_and_preserves_watchlist(dashboard_server):
    def post(path, body, headers=None):
        request = Request(dashboard_server + path, data=body, headers=headers or {}, method="POST")
        return urlopen(request)
    with pytest.raises(HTTPError) as error:
        post("/api/companies", b"{}", {"Origin": "https://other.example"})
    assert error.value.code == 403
    with pytest.raises(HTTPError) as error:
        post("/api/companies", b"invalid")
    assert error.value.code == 400
    payload = json.dumps({"name": "Acme", "careers_url": "https://acme.example/careers"}).encode()
    with post("/api/companies", payload) as response:
        assert json.load(response)["company"]["name"] == "Acme"
    with pytest.raises(HTTPError) as error:
        post("/api/companies", payload)
    assert error.value.code == 409
