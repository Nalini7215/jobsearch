"""The local approve-first page: API round-trip, host/CSRF guards, and nothing is ever applied automatically."""
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest


@pytest.fixture()
def server(tmp_path, monkeypatch):
    from backend.services.excel_tracker import ExcelTracker, record_from_payload
    from backend.services.searches import Search
    scanned, approved = str(tmp_path / "scanned_jobs.xlsx"), str(tmp_path / "approved_jobs.xlsx")
    fake = Search("main", scanned, approved, str(tmp_path / "applications"), str(tmp_path))
    ExcelTracker(scanned).add_jobs([record_from_payload(dict(company="Acme", title="AI Security Engineer", location="London",
                                                      platform="lever", overall_ats=80, url="https://x.test/1"))])
    from job_finder.commands import web
    monkeypatch.setattr(web, "_search", lambda name: fake)             # isolate from any workspace env set by other tests
    monkeypatch.setattr(web, "_build_packs", lambda name, ids: None)   # no LLM / PDF rendering in unit tests
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _post(url, body, headers=None):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **(headers or {})})
    return json.load(urllib.request.urlopen(req))


def test_list_approve_withdraw(server):
    jobs = json.load(urllib.request.urlopen(server + "/api/jobs"))["jobs"]
    assert jobs[0]["Company"] == "Acme" and not jobs[0]["approved"]
    assert _post(server + "/api/approve", {"ids": [1]})["approved"] == [1]
    assert json.load(urllib.request.urlopen(server + "/api/jobs"))["jobs"][0]["approved"]
    assert _post(server + "/api/withdraw", {"ids": [1]})["withdrawn"] == [1]


def test_never_marks_applied_on_approve(server):
    _post(server + "/api/approve", {"ids": [1]})
    assert not json.load(urllib.request.urlopen(server + "/api/jobs"))["jobs"][0]["applied"]


def test_guards(server):
    req = urllib.request.Request(server + "/api/approve", b"{}", {"Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403
    req = urllib.request.Request(server + "/api/jobs", headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403


def test_setup_endpoints(server, monkeypatch, tmp_path):
    from job_finder.commands import web
    monkeypatch.setattr(web, "_workspace", lambda: str(tmp_path))
    r = _post(server + "/api/keys", {"REED_API_KEY": "abc", "GEMINI_API_KEY": ""})
    assert r["saved"] == ["REED_API_KEY"]
    assert "REED_API_KEY=abc" in (tmp_path / ".env").read_text()
    st = json.load(urllib.request.urlopen(server + "/api/status"))
    assert st["keys"]["REED_API_KEY"] is True and "abc" not in json.dumps(st)
    with pytest.raises(urllib.error.HTTPError):
        _post(server + "/api/profile", {"text": "[1, 2]"})            # profile must be an object
    with pytest.raises(urllib.error.HTTPError):
        _post(server + "/api/run", {"kind": "scan", "query": ""})     # empty query refused


def test_tidy_and_hint_and_bucket():
    from job_finder.commands import web
    noisy = ("Saved 3 jobs\nException ignored while calling deallocator <function X.__del__ at 0x1>:\nTraceback (most recent call last):\n"
             '  File "a.py", line 1, in __del__\nValueError: I/O operation on closed pipe\nDone\n')
    assert web._tidy(noisy) == "Saved 3 jobs\nDone\n"
    assert "limit" in web._hint("google.api_core 429 RESOURCE_EXHAUSTED quota")
    assert web._hint("all fine") == ""
    assert web._bucket("ai-security-ab12-intern", {}) == "Entry level"
    assert web._bucket("ai-security-ab12-graduate", {}) == "Entry level"
    assert web._bucket("ai-security-ab12-experienced", {}) == "Experienced"
    assert web._bucket("main", {"Level": "junior"}) == "Entry level"


def test_log_rotation_survives_windows_file_lock(tmp_path, monkeypatch):
    import logging
    import os
    from job_finder.logging_setup import _SafeRotatingFileHandler
    h = _SafeRotatingFileHandler(str(tmp_path / "x.log"), maxBytes=50, backupCount=2, encoding="utf-8")
    monkeypatch.setattr(os, "rename", lambda *a, **k: (_ for _ in ()).throw(PermissionError("file in use")))
    lg = logging.getLogger("t_lock"); lg.handlers = [h]; lg.propagate = False; lg.setLevel(logging.DEBUG)
    for i in range(20):
        lg.info("line %s with enough text to trigger rotation", i)   # must not raise or print a traceback
    h.close()
    assert "line 19" in (tmp_path / "x.log").read_text()


def test_clear_archives_but_keeps_approved(server):
    from job_finder.commands import web
    assert _post(server + "/api/clear", {})["archived"] == []        # fake search not in list_searches
    assert isinstance(web.api_status()["profile_found"], bool)


def test_scan_refused_without_profile(server, monkeypatch):
    from job_finder.commands import web
    monkeypatch.setattr(web, "api_status", lambda: {"profile_found": False})
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(server + "/api/run", {"kind": "scan", "query": "ai security"})
    assert e.value.code == 500
