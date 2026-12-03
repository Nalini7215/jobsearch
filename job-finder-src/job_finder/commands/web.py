"""
`job-finder web`: a small local page for the approve-first flow. No login, bound to this computer only.

    job-finder web                 open http://127.0.0.1:8765
    job-finder web --port 9000

It reads and writes the same Excel files as the command line, so both can be used together:
see the scanned jobs with match scores and gaps, tick the ones you want (Approve), the tailored CV is built,
open cv.pdf / REVIEW.md, mark the documents OK, then apply yourself on the company's site and mark it Applied.
It never submits an application.
"""

import argparse
import contextlib
import io
import json
import mimetypes
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

_BUILD: dict = {}            # (search, id) -> "building" | "done" | "error: ..."
_BUILD_LOCK = threading.Lock()
_ALLOWED_EXT = {".pdf", ".md", ".txt", ".json", ".html"}

SHOW = ["ID", "Company", "Job Role", "Location", "Platform", "Posted", "Closing Date", "Status", "ATS %", "Skills %",
        "Experience %", "Role Fit %", "Matched Skills", "Missing Skills", "Fit Summary", "UK Sponsor", "Salary",
        "Job URL", "Notes"]


def _clean(v):
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return v


def _search(name):
    from backend.services import searches
    s = searches.resolve_current(name or None)
    searches.activate(s)          # packs / trackers for this search
    return s


def _trackers(name):
    from backend.services.excel_tracker import ExcelTracker
    s = _search(name)
    return s, ExcelTracker(s.scanned), ExcelTracker(s.approved)


def api_searches():
    from backend.services import searches
    cur = searches.current_name() or searches.MAIN
    return {"current": cur, "searches": [{"name": s.name, "exists": bool(s.exists)} for s in searches.list_searches()]}


def _bucket(search_name, row):
    n = (search_name or "").lower()
    for suffix, label in (("intern", "Entry level"), ("graduate", "Entry level"), ("experienced", "Experienced")):
        if n.endswith(suffix):
            return label
    lv = f"{row.get('Level') or ''} {row.get('Role Level') or ''}".lower()
    return "Entry level" if any(w in lv for w in ("intern", "graduate", "junior", "entry")) else "Experienced"


def _jobs_of(name):
    s, scanned, approved = _trackers(name)
    appr = {r.get("ID"): r for r in approved.rows()}
    out = []
    for r in scanned.rows():
        a = appr.get(r.get("ID"), {})
        row = {k: _clean(r.get(k)) for k in SHOW}
        folder = str(a.get("Pack Folder") or r.get("Pack Folder") or "")
        files = []
        if folder and os.path.isdir(folder):
            files = sorted(f for f in os.listdir(folder) if os.path.splitext(f)[1].lower() in _ALLOWED_EXT)
        with _BUILD_LOCK:
            building = _BUILD.get((s.name, r.get("ID")), "")
        row.update({
            "search": s.name,
            "level": _bucket(s.name, r),
            "approved": str(a.get("Status") or "") in ("Approved", "Applied", "Interview", "Offer") or str(r.get("Status")) == "Approved",
            "applied": str(a.get("Applied") or r.get("Applied") or "No") == "Yes",
            "docs_ok": str(a.get("Docs OK") or "No") == "Yes",
            "cv_match": _clean(a.get("CV Match %") or r.get("CV Match %")),
            "pack_files": files,
            "build": building,
        })
        out.append(row)
    return out


def api_jobs(name):
    if name == "__all__":
        from backend.services import searches
        jobs = []
        for s in searches.list_searches():
            if s.exists:
                jobs += _jobs_of(s.name)
        return {"search": "__all__", "jobs": jobs}
    return {"search": _search(name).name, "jobs": _jobs_of(name)}


def _build_packs(name, ids):
    """Build application packs for approved rows in a background thread."""
    def work():
        try:
            from backend.job_finder_mcp.tools.profile_tools import load_profile_data
            from job_finder.commands.prepare import prepare_jobs
            s, scanned, approved = _trackers(name)
            prof = load_profile_data() or {}
            candidate, prefs = prof.get("candidate", {}), prof.get("search_preferences", {})
            rows = [r for r in approved.rows() if r.get("ID") in ids and r.get("Job URL")]
            for r in rows:
                try:
                    prepare_jobs([r], scanned, approved, candidate, level=prefs.get("level"), cover_letter="auto", redo=True)
                    state = "done"
                except Exception as e:  # keep going with the others
                    state = f"error: {type(e).__name__}: {e}"
                with _BUILD_LOCK:
                    _BUILD[(s.name, r.get("ID"))] = state
        except Exception as e:
            with _BUILD_LOCK:
                for i in ids:
                    _BUILD[(name or "", i)] = f"error: {type(e).__name__}: {e}"

    s = _search(name)
    with _BUILD_LOCK:
        for i in ids:
            _BUILD[(s.name, i)] = "building"
    threading.Thread(target=work, daemon=True).start()


def api_action(action, body):
    name, ids = body.get("search"), [int(i) for i in body.get("ids", [])]
    s, scanned, approved = _trackers(name)
    if action == "approve":
        from backend.services.approval import approve_jobs
        res = approve_jobs(scanned, approved, ids=ids, min_ats=None)
        new = [r.get("ID") for r in res.get("approved", [])]
        if new:
            _build_packs(name, new)
        asked = set(ids)
        return {"approved": new, "already": [i for i in res.get("already", []) if i in asked],
                "skipped": [x for x in res.get("skipped", []) if x.get("id") in asked]}
    if action == "withdraw":
        from backend.services.approval import withdraw_jobs
        return withdraw_jobs(scanned, approved, ids)
    if action == "build":
        _build_packs(name, ids)
        return {"building": ids}
    if action == "docs_ok":
        flag = "Yes" if body.get("value", True) else "No"
        done, refused = [], []
        for r in approved.rows():
            if r.get("ID") in ids:
                folder = str(r.get("Pack Folder") or "")
                if flag == "Yes" and not os.path.isfile(os.path.join(folder, "cv.pdf")):
                    refused.append(r.get("ID"))
                else:
                    done.append(r.get("ID"))
        approved.update_many([({"row_id": i}, {"Docs OK": flag}, None) for i in done])
        return {"done": done, "refused": refused}
    if action == "applied":
        approved.update_many([({"row_id": i}, {"Status": "Applied"}, "applied manually") for i in ids])
        scanned.update_many([({"row_id": i}, {"Status": "Applied"}, None) for i in ids])
        return {"applied": ids}
    if action == "skip":
        scanned.update_many([({"row_id": i}, {"Status": "Skipped"}, None) for i in ids])
        return {"skipped": ids}
    raise ValueError("unknown action")


KEYS = ["GEMINI_API_KEY", "REED_API_KEY", "ADZUNA_APP_ID", "ADZUNA_APP_KEY"]
_JOB: dict = {"kind": "", "running": False, "log": "", "rc": None}
_JOB_LOCK = threading.Lock()


def _workspace():
    from backend.config.constants import resolve_workspace_root
    return resolve_workspace_root()


def _profile_path():
    from backend.job_finder_mcp.tools.profile_tools import get_profile_config_path
    return get_profile_config_path()


def _count_jobs():
    try:
        from backend.services import searches
        from backend.services.excel_tracker import ExcelTracker
        return sum(len(ExcelTracker(s.scanned).rows()) for s in searches.list_searches() if s.exists)
    except Exception:
        return 0


def api_clear():
    """Archive the scanned sheets (rename, never delete) so the next scan starts clean, e.g. after fixing the profile.
    A search that already has approved jobs is left alone."""
    import time
    from backend.services import searches
    from backend.services.excel_tracker import ExcelTracker
    stamp = time.strftime("%Y%m%d-%H%M%S")
    archived, kept = [], []
    for s in searches.list_searches():
        if not s.exists:
            continue
        if any(str(r.get("Status")) in ("Approved", "Applied", "Interview", "Offer") for r in ExcelTracker(s.approved).rows()):
            kept.append(s.name)
            continue
        for path in (s.scanned, s.approved):
            if os.path.isfile(path):
                os.replace(path, f"{path}.old-{stamp}")
        archived.append(s.name)
    return {"archived": archived, "kept": kept}


def api_status():
    from backend.services import searches
    path = _profile_path()
    prof = {}
    if os.path.isfile(path):
        try:
            prof = json.load(open(path, encoding="utf-8"))
        except Exception:
            prof = {"_error": True}
    cand = prof.get("candidate", prof) if isinstance(prof, dict) else {}
    idx = os.path.join(_workspace(), "data", "board_index.db")
    return {
        "profile_found": os.path.isfile(path) and "candidate_profile.json" in os.path.basename(path) and "example" not in path,
        "profile_path": path,
        "profile_name": cand.get("full_name") or cand.get("name") or "",
        "keys": {k: bool(os.getenv(k)) for k in KEYS},
        "board_index": os.path.isfile(idx),
        "searches": [s.name for s in searches.list_searches() if s.exists],
        "workspace": _workspace(),
        "job_count": _count_jobs(),
    }


def api_profile_get():
    path = _profile_path()
    real = api_status()["profile_found"]
    return {"path": path, "real": real, "text": open(path, encoding="utf-8").read() if real and os.path.isfile(path) else ""}


def api_profile_save(body):
    data = json.loads(body.get("text") or "")
    if not isinstance(data, dict):
        raise ValueError("The profile must be a JSON object { ... }")
    from backend.job_finder_mcp.tools.profile_tools import save_profile_data
    return {"saved": save_profile_data(data)}


def api_keys_save(body):
    """Write the keys the user typed into .env (blank = leave as is). Values are never sent back to the page."""
    path = os.path.join(_workspace(), ".env")
    lines = open(path, encoding="utf-8").read().splitlines() if os.path.isfile(path) else []
    changed = []
    for k in KEYS:
        v = str(body.get(k) or "").strip()
        if not v or any(c in v for c in "\r\n\"'"):
            continue
        lines = [ln for ln in lines if not ln.startswith(k + "=")] + [f"{k}={v}"]
        os.environ[k] = v
        changed.append(k)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return {"saved": changed}


_NOISE = None


def _tidy(log):
    """Hide Python-on-Windows shutdown noise (closed pipe warnings) so the real error is visible."""
    import re
    global _NOISE
    if _NOISE is None:
        _NOISE = re.compile(r"Exception ignored (?:while|in)[^\n]*\n(?:[ \t]+[^\n]*\n|Traceback[^\n]*\n)*?(?:ValueError|ResourceWarning|OSError)[^\n]*\n?", re.M)
    log = _NOISE.sub("", log)
    return re.sub(r"--- Logging error ---\n.*?Arguments: \(\)\n?", "", log, flags=re.S)


def _hint(log):
    import re
    low = log.lower()
    if re.search(r"429|quota|resource_exhausted|rate.?limit|too many requests", low):
        return ("The AI (Gemini) limit was hit: free keys allow only so many requests per minute/day. Wait and run again, "
                "tick 'quick (no AI scoring)', or add more keys separated by commas in GEMINI_API_KEYS.")
    if "api key" in low and ("invalid" in low or "not set" in low or "missing" in low):
        return "The Gemini key is missing or invalid. Open 3. Setup and save it."
    return ""


def api_run(body):
    """Run `scan ...` or `boards refresh` as a child process and keep its output for the page to show."""
    import shlex
    import subprocess
    import sys
    kind = body.get("kind")
    with _JOB_LOCK:
        if _JOB["running"]:
            raise ValueError("Something is already running. Wait for it to finish.")
        if kind == "scan":
            if not api_status()["profile_found"]:
                raise ValueError("Your profile is not saved yet. Open 3. Setup, upload candidate_profile.json and press Save profile first. "
                                 "(Otherwise jobs would be scored against the sample 'Jane Doe' profile.)")
            words = shlex.split(str(body.get("query") or "").strip())
            if not words:
                raise ValueError("Type what to look for, e.g. ai security engineer")
            cmd = ["scan", *words]
            if body.get("quick"):
                cmd.append("--no-ai-score")
            if body.get("level") in ("all", "intern", "graduate", "experienced"):
                cmd += ["--level", body["level"]]
        elif kind == "boards":
            cmd = ["boards", "refresh"]
        else:
            raise ValueError("unknown job")
        _JOB.update(kind=kind, running=True, log="$ job-finder " + " ".join(cmd) + "\n", rc=None)

    def work():
        try:
            env = dict(os.environ, JOB_FINDER_ROOT=_workspace(), JOB_FINDER_NO_UPDATE_CHECK="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            p = subprocess.Popen([sys.executable, "-m", "job_finder.cli", *cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, env=env, text=True, encoding="utf-8", errors="replace")
            raw = []
            for line in p.stdout:
                raw.append(line)
                with _JOB_LOCK:
                    _JOB["log"] = (_JOB["log"] + line)[-20000:]
            try:
                os.makedirs(os.path.join(_workspace(), "data"), exist_ok=True)
                with open(os.path.join(_workspace(), "data", "last_run.log"), "w", encoding="utf-8") as f:
                    f.write("".join(raw))
            except OSError:
                pass
            p.wait()
            rc = p.returncode
        except Exception as e:
            rc = -1
            with _JOB_LOCK:
                _JOB["log"] += f"\n{type(e).__name__}: {e}\n"
        with _JOB_LOCK:
            _JOB.update(running=False, rc=rc)

    threading.Thread(target=work, daemon=True).start()
    return {"started": kind}


def api_gaps(name):
    from job_finder.commands import gaps
    every = name == "__all__"
    s = _search(None if every else name)
    args = argparse.Namespace(all=every, top=25, status="all", out=None, json=False, search=None if every else s.name)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            gaps.run(args)
        except SystemExit:
            pass
    from backend.services import searches as _sr
    path = os.path.join(_sr.tracker_dir() if every else s.folder, "gaps_report.md")
    return {"markdown": open(path, encoding="utf-8").read() if os.path.isfile(path) else "No gap report yet. Scan some jobs first."}


class Handler(BaseHTTPRequestHandler):
    server_version = "jf-web"

    def log_message(self, *a):
        pass

    def _ok_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body, default=str)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._ok_host():
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if u.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if u.path == "/api/searches":
                return self._send(200, api_searches())
            if u.path == "/api/jobs":
                return self._send(200, api_jobs(q.get("search")))
            if u.path == "/api/status":
                return self._send(200, api_status())
            if u.path == "/api/profile":
                return self._send(200, api_profile_get())
            if u.path == "/api/job_status":
                with _JOB_LOCK:
                    j = dict(_JOB)
                j["log"] = _tidy(j["log"])
                j["hint"] = _hint(j["log"])
                return self._send(200, j)
            if u.path == "/api/excel":
                sr = _search(q.get("search"))
                path = sr.approved if q.get("kind") == "approved" else sr.scanned
                if not os.path.isfile(path):
                    return self._send(404, {"error": "no file yet"})
                with open(path, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", f'attachment; filename="{os.path.basename(path)}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if u.path == "/api/gaps":
                return self._send(200, api_gaps(q.get("search")))
            if u.path.startswith("/pack/"):
                _, _, rid, fname = u.path.split("/", 3)
                fname = os.path.basename(unquote(fname))
                if os.path.splitext(fname)[1].lower() not in _ALLOWED_EXT:
                    return self._send(404, {"error": "not found"})
                _, scanned, approved = _trackers(q.get("search"))
                row = next((r for r in approved.rows() + scanned.rows() if str(r.get("ID")) == rid and r.get("Pack Folder")), None)
                path = os.path.join(str(row["Pack Folder"]), fname) if row else ""
                if not row or not os.path.isfile(path):
                    return self._send(404, {"error": "not found"})
                ctype = mimetypes.guess_type(path)[0] or "text/plain"
                if fname.endswith(".md"):
                    ctype = "text/plain; charset=utf-8"
                with open(path, "rb") as f:
                    return self._send(200, f.read(), ctype)
            return self._send(404, {"error": "not found"})
        except Exception as e:
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        if not self._ok_host() or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            action = urlparse(self.path).path.rsplit("/", 1)[-1]
            if action == "profile":
                return self._send(200, api_profile_save(body))
            if action == "keys":
                return self._send(200, api_keys_save(body))
            if action == "clear":
                return self._send(200, api_clear())
            if action == "run":
                return self._send(200, api_run(body))
            return self._send(200, api_action(action, body))
        except Exception as e:
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})


def run(args: argparse.Namespace):
    port = getattr(args, "port", 8765) or 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"Job board running at {url}   (Ctrl+C to stop). Nothing is ever applied automatically.")
    if not getattr(args, "no_browser", False):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Job board</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--b:#d0d7de;--bg:#f6f8fa;--ac:#1f6feb;--ok:#1a7f37;--bad:#cf222e;--warn:#9a6700}
*{box-sizing:border-box}body{font:14px system-ui,Segoe UI,sans-serif;margin:0;color:#1f2328;background:#fff}
header{padding:12px 16px;border-bottom:1px solid var(--b);display:flex;gap:10px;flex-wrap:wrap;align-items:center;position:sticky;top:0;background:#fff;z-index:5}
h1{font-size:16px;margin:0 8px 0 0}button,select,input{font:inherit;padding:5px 9px;border:1px solid var(--b);border-radius:6px;background:#fff}
button{cursor:pointer}button.p{background:var(--ac);color:#fff;border-color:var(--ac)}button:disabled{opacity:.5;cursor:default}
table{border-collapse:collapse;width:100%}th,td{padding:6px 8px;border-bottom:1px solid var(--b);text-align:left;vertical-align:top}
th{background:var(--bg);cursor:pointer;position:sticky;top:53px;white-space:nowrap}tr.job:hover{background:#f6f8fa}
.pill{padding:1px 8px;border-radius:10px;font-size:12px;background:var(--bg);border:1px solid var(--b)}
.good{color:var(--ok);font-weight:600}.mid{color:var(--warn);font-weight:600}.low{color:var(--bad);font-weight:600}
.detail td{background:var(--bg)}.gap{display:inline-block;margin:2px;padding:1px 7px;border-radius:10px;background:#ffebe9;color:var(--bad);font-size:12px}
.have{display:inline-block;margin:2px;padding:1px 7px;border-radius:10px;background:#dafbe1;color:var(--ok);font-size:12px}
#msg{padding:8px 16px;background:#ddf4ff;display:none}#gaps{padding:16px;white-space:pre-wrap;font:13px ui-monospace,Consolas,monospace;display:none;border-bottom:1px solid var(--b)}
a{color:var(--ac);text-decoration:none}a:hover{text-decoration:underline}.sm{font-size:12px;color:#57606a}nav{display:flex;gap:8px;align-items:center;padding:10px 16px;border-bottom:1px solid var(--b);background:var(--bg)}
.tab.on{background:var(--ac);color:#fff;border-color:var(--ac)}.row{display:flex;gap:8px;align-items:center;margin:4px 0}.row label{width:150px}h3{margin:18px 0 4px}
.ok{color:var(--ok)}.no{color:var(--bad)}
</style></head><body>
<div id="warn" style="display:none;background:#ffebe9;color:#82071e;padding:8px 16px;border-bottom:1px solid #ff8182"></div>
<nav><h1>Job board</h1><button class="tab on" data-v="jobsView">1. Jobs</button><button class="tab" data-v="scanView">2. Scan for jobs</button><button class="tab" data-v="setupView">3. Setup (profile &amp; keys)</button><span class="sm" id="job_badge"></span></nav>
<section id="setupView" style="display:none;padding:16px;max-width:980px">
<h2>Setup</h2><div id="checks" class="sm" style="line-height:1.9"></div>
<h3>Your profile (candidate_profile.json)</h3>
<p class="sm">Upload your profile file, or edit it here and press Save. This is what jobs are scored against and what CVs are tailored from.</p>
<input type="file" id="pfile" accept=".json,application/json"> <button class="p" id="bPSave">Save profile</button> <span id="pmsg" class="sm"></span>
<textarea id="ptext" style="width:100%;height:300px;font:12px ui-monospace,Consolas,monospace;margin-top:8px" spellcheck="false"></textarea>
<h3>Keys</h3><p class="sm">Saved to the <code>.env</code> file next to your profile. They are never shown again; leave a box empty to keep what you have.
Gemini is needed for AI scoring and CV tailoring (free key from Google AI Studio). Reed / Adzuna are optional extra job sources.</p>
<div id="keys"></div><button class="p" id="bKeys">Save keys</button> <span id="kmsg" class="sm"></span></section>
<section id="scanView" style="display:none;padding:16px;max-width:980px">
<h2>Scan for jobs</h2><p class="sm">Type what you want in plain words. The scan searches the company boards, LinkedIn, Indeed, Reed etc., scores every job against your profile, and
saves them to the sheet. Nothing is applied. When it finishes, go to <b>1. Jobs</b>.</p>
<input id="sq" placeholder="e.g. ai security engineer" size="38"> <select id="sl"><option value="all">any level</option><option>graduate</option><option>experienced</option><option>intern</option></select>
<label class="sm"><input type="checkbox" id="sqk"> quick (no AI scoring)</label> <button class="p" id="bScan">Scan</button>
<button id="bBoards">Refresh company-board index (weekly)</button>
<button id="bClear" title="Moves the old sheets aside (nothing is deleted)">Clear old results</button>
<pre id="log" style="background:#0d1117;color:#e6edf3;padding:12px;border-radius:6px;max-height:420px;overflow:auto;margin-top:12px;white-space:pre-wrap">Nothing running.</pre></section>
<div id="jobsView"><header>
<select id="search"></select>
<input id="q" placeholder="filter text" size="18"><select id="lv"><option value="">All levels</option><option>Entry level</option><option>Experienced</option></select><select id="st"><option value="">All</option><option>New</option><option>Approved</option><option>Applied</option><option>Skipped</option></select>
<label class="sm">min ATS <input id="min" type="number" value="0" style="width:60px"></label>
<span style="flex:1"></span>
<button class="p" id="bApprove">Approve selected</button>
<button id="bWith">Withdraw</button><button id="bSkip">Skip</button><button id="bGaps">Gap report</button><button id="bRef">Refresh</button>
<button id="bXs">Download Excel</button><button id="bXa">Approved Excel</button></header>
<div id="msg"></div><div class="sm" id="pdfnote" style="padding:0 16px"></div><div id="gaps"></div>
<table><thead><tr><th><input type="checkbox" id="all"></th>
<th data-k="ID">ID</th><th data-k="Company">Company</th><th data-k="Job Role">Role</th><th data-k="Location">Location</th>
<th data-k="level">Level</th><th data-k="Platform">Source</th><th data-k="ATS %">ATS %</th><th data-k="cv_match">CV match</th><th data-k="Status">Status</th><th>Files / actions</th></tr></thead>
<tbody id="rows"></tbody></table>
<div id="empty" class="sm" style="padding:24px;display:none">No jobs yet. Go to <b>2. Scan for jobs</b> (and check <b>3. Setup</b> first).</div></div>
<script>
let JOBS=[],SORT=["ATS %",-1],OPEN=new Set(),search="";
const $=s=>document.querySelector(s);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const cls=v=>v==null||v===""?"":v>=75?"good":v>=50?"mid":"low";
function msg(t,bad){const m=$("#msg");m.textContent=t;m.style.display=t?"block":"none";m.style.background=bad?"#ffebe9":"#ddf4ff"}
async function api(path,body){const r=await fetch(path,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({search,...body})}:{});
 const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j}
async function loadSearches(){const j=await api("/api/searches");const s=$("#search");
 const keep=search;s.innerHTML='<option value="__all__">All searches (merged)</option>'+j.searches.filter(x=>x.exists).map(x=>`<option>${esc(x.name)}</option>`).join("");
 s.value=[...s.options].some(o=>o.value===keep)?keep:"__all__";search=s.value}
async function load(){try{const j=await api("/api/jobs?search="+encodeURIComponent(search));JOBS=j.jobs;render();
 if(JOBS.some(x=>x.build==="building"))setTimeout(load,3000)}catch(e){msg("Could not load: "+e.message,1)}}
function visible(){const q=$("#q").value.toLowerCase(),st=$("#st").value,mn=+$("#min").value||0;
 return JOBS.filter(j=>(!$("#lv").value||j.level===$("#lv").value)&&(!st||j.Status===st||(st==="Approved"&&j.approved))&&(j["ATS %"]||0)>=mn&&(!q||JSON.stringify(j).toLowerCase().includes(q)))
 .sort((a,b)=>{const k=SORT[0],x=a[k]??-1,y=b[k]??-1;return (x>y?1:x<y?-1:0)*SORT[1]})}
function links(j){let h=j.pack_files.map(f=>`<a target="_blank" href="/pack/${j.ID}/${encodeURIComponent(f)}?search=${encodeURIComponent(j.search)}">${esc(f)}</a>`).join(" · ");
 if(j.build!=="building"&&j.approved&&!j.applied&&j.pack_files.includes("cv.html")&&!j.pack_files.includes("cv.pdf"))h+=' <span class="gap" title="Run once:  playwright install chromium   then press Rebuild CV">cv.pdf not made yet - see note below</span>';
 if(j.build==="building")h+=' <span class="pill">building CV…</span>';else if(j.build.startsWith("error"))h+=` <span class="gap">${esc(j.build)}</span>`;return h}
function render(){const body=$("#rows");body.innerHTML="";$("#empty").style.display=JOBS.length?"none":"block";
 $("#pdfnote").textContent=JOBS.some(j=>j.approved&&!j.applied&&j.pack_files.includes("cv.html")&&!j.pack_files.includes("cv.pdf"))?"cv.pdf could not be created. Run this once in PowerShell:  playwright install chromium  - then press Rebuild CV. (You can open cv.html meanwhile.)":"";
 for(const j of visible()){const tr=document.createElement("tr");tr.className="job";
  const st=j.applied?"Applied":j.approved?"Approved":j.Status||"New";
  tr.innerHTML=`<td><input type="checkbox" class="sel" value="${esc(K(j))}"></td><td>${j.ID}</td><td>${esc(j.Company)}</td>
  <td><a href="#" class="tog" data-id="${esc(K(j))}">${esc(j["Job Role"])}</a></td><td>${esc(j.Location)}</td><td><span class="pill">${esc(j.level)}</span></td><td>${esc(j.Platform)}</td>
  <td class="${cls(j["ATS %"])}">${j["ATS %"]??""}</td><td class="${cls(j.cv_match)}">${j.cv_match??""}</td><td><span class="pill">${esc(st)}</span>${j.docs_ok?' <span class="pill">docs OK</span>':""}</td>
  <td>${links(j)} ${j.approved&&!j.applied&&j.pack_files.includes("cv.pdf")?` <button data-a="docs_ok" data-id="${esc(K(j))}">${j.docs_ok?"Undo docs OK":"Docs OK"}</button>`:""}
  ${j.approved&&!j.applied?` <button data-a="build" data-id="${esc(K(j))}">Rebuild CV</button>`:""}
  ${j.approved&&!j.applied?` <button data-a="applied" data-id="${esc(K(j))}">Mark applied</button>`:""}</td>`;
  body.appendChild(tr);
  if(OPEN.has(K(j))){const d=document.createElement("tr");d.className="detail";
   const sk=(s,c)=>String(s||"").split(/[,;]/).map(x=>x.trim()).filter(Boolean).map(x=>`<span class="${c}">${esc(x)}</span>`).join("");
   d.innerHTML=`<td></td><td colspan="10"><div>${esc(j["Fit Summary"])}</div><div class="sm" style="margin:6px 0">Matched: ${sk(j["Matched Skills"],"have")||"-"}</div>
   <div class="sm">Gaps: ${sk(j["Missing Skills"],"gap")||"-"}</div>
   <div class="sm" style="margin-top:6px">${j.Salary?esc(j.Salary)+" · ":""}${j["UK Sponsor"]?"Sponsor: "+esc(j["UK Sponsor"])+" · ":""}${j["Closing Date"]?"Closes "+esc(j["Closing Date"])+" · ":""}
   ${j["Job URL"]?`<a target="_blank" rel="noopener" href="${esc(j["Job URL"])}">Open job posting ↗</a>`:""}</div></td>`;body.appendChild(d)}}
}
const K=j=>j.search+"|"+j.ID;
function ids(){return [...document.querySelectorAll(".sel:checked")].map(x=>x.value)}
async function act(a,list,extra){if(!list.length){msg("Tick at least one job first.",1);return}
 try{const by={};for(const k of list){const i=k.lastIndexOf("|");(by[k.slice(0,i)]??=[]).push(+k.slice(i+1))}
  const r={approved:[],skipped:[],refused:[]};
  for(const [sr,li] of Object.entries(by)){const x=await api("/api/"+a,{search:sr,ids:li,...extra});for(const f of ["approved","skipped","refused"])r[f]=r[f].concat(x[f]||[])}
  const k=(r.approved||[]).length;const n=a==="approve"?(k?`Approved ${k}; CV packs are being built.`:"Nothing new approved.")+((r.skipped||[]).length?" Skipped: "+r.skipped.map(s=>s.reason).join("; "):""):`${a} done.`;
  msg(n+((r.refused||[]).length?" Refused: "+r.refused.join(", "):""));await load()}catch(e){msg(e.message,1)}}
$("#bApprove").onclick=()=>act("approve",ids());$("#bWith").onclick=()=>act("withdraw",ids());$("#bSkip").onclick=()=>act("skip",ids());
$("#bRef").onclick=async()=>{msg("Refreshing…");await load();msg("Refreshed at "+new Date().toLocaleTimeString()+" - "+JOBS.length+" job(s) in the list.")};$("#bGaps").onclick=async()=>{const g=$("#gaps");if(g.style.display==="block"){g.style.display="none";return}
 g.textContent="Working…";g.style.display="block";try{g.textContent=(await api("/api/gaps?search="+encodeURIComponent(search))).markdown}catch(e){g.textContent=e.message}};
$("#all").onchange=e=>document.querySelectorAll(".sel").forEach(c=>c.checked=e.target.checked);
for(const s of ["#q","#st","#min","#lv"])$(s).oninput=render;
$("#search").onchange=e=>{search=e.target.value;load()};
document.querySelector("thead").onclick=e=>{const k=e.target.dataset.k;if(!k)return;SORT=[k,SORT[0]===k?-SORT[1]:1];render()};
$("#rows").onclick=e=>{const t=e.target;if(t.classList.contains("tog")){e.preventDefault();const i=t.dataset.id;OPEN.has(i)?OPEN.delete(i):OPEN.add(i);render()}
 else if(t.dataset.a){const v=t.dataset.a==="docs_ok"?{value:t.textContent==="Docs OK"}:{};act(t.dataset.a,[t.dataset.id],v)}};
document.querySelectorAll(".tab").forEach(b=>b.onclick=()=>show(b.dataset.v));
function show(v){for(const id of ["jobsView","scanView","setupView"])$("#"+id).style.display=id===v?"block":"none";
 document.querySelectorAll(".tab").forEach(b=>b.classList.toggle("on",b.dataset.v===v));if(v==="setupView")loadSetup();if(v==="jobsView"){loadSearches().then(load)}}
async function checkProfile(){try{const s=await api("/api/status");const w=$("#warn");
 w.style.display=s.profile_found?"none":"block";w.innerHTML='Your own profile is not saved yet, so jobs would be scored against a sample "Jane Doe" profile. Open <b>3. Setup</b>, upload <b>candidate_profile.json</b> and press <b>Save profile</b>.';return s}catch(e){}}
async function loadSetup(){const s=await checkProfile();
 const c=(ok,t,h)=>`<div><span class="${ok?"ok":"no"}">${ok?"✔":"✘"}</span> ${t}${ok?"":' <span class="sm">- '+h+"</span>"}</div>`;
 $("#checks").innerHTML=c(s.profile_found,"Profile file"+(s.profile_name?" ("+esc(s.profile_name)+")":""),"upload or paste it below and press Save")+
  c(s.keys.GEMINI_API_KEY,"Gemini key (AI scoring + CV tailoring)","add it below")+c(s.keys.REED_API_KEY,"Reed key (optional)","add it below or skip")+
  c(s.board_index,"Company-board index","go to Scan and press Refresh company-board index")+`<div class="sm">Files live in: ${esc(s.workspace)}</div>`;
 $("#keys").innerHTML=["GEMINI_API_KEY","REED_API_KEY","ADZUNA_APP_ID","ADZUNA_APP_KEY"].map(k=>`<div class="row"><label>${k}</label><input type="password" id="k_${k}" size="44" autocomplete="off" placeholder="${s.keys[k]?"already set":"not set"}"></div>`).join("");
 const p=await api("/api/profile");$("#ptext").value=p.text;$("#ptext").placeholder="No profile saved yet - choose your candidate_profile.json above, then press Save profile"}
$("#pfile").onchange=async e=>{const f=e.target.files[0];if(f)$("#ptext").value=await f.text()};
$("#bPSave").onclick=async()=>{try{const r=await api("/api/profile",{text:$("#ptext").value});const n=(await api("/api/status")).job_count;$("#pmsg").textContent="Saved to "+r.saved+(n?`. You already have ${n} scanned job(s) scored with the old profile: go to 2. Scan and press "Clear old results", then scan again.`:". Now go to 2. Scan.");loadSetup()}catch(e){$("#pmsg").textContent="Not saved: "+e.message}};
$("#bKeys").onclick=async()=>{const b={};for(const k of ["GEMINI_API_KEY","REED_API_KEY","ADZUNA_APP_ID","ADZUNA_APP_KEY"])b[k]=$("#k_"+k).value;
 try{const r=await api("/api/keys",b);$("#kmsg").textContent=r.saved.length?"Saved: "+r.saved.join(", "):"Nothing typed.";loadSetup()}catch(e){$("#kmsg").textContent=e.message}};
async function startRun(b){try{await api("/api/run",b);pollJob()}catch(e){$("#log").textContent=e.message}}
$("#bScan").onclick=()=>startRun({kind:"scan",query:$("#sq").value,level:$("#sl").value,quick:$("#sqk").checked});
$("#bClear").onclick=async()=>{if(!confirm("Move the current job sheets aside and start clean? (Searches that have approved jobs are kept. Nothing is deleted.)"))return;
 try{const r=await api("/api/clear",{});$("#log").textContent="Archived: "+(r.archived.join(", ")||"nothing")+(r.kept.length?"\nKept (they have approved jobs): "+r.kept.join(", "):"")}catch(e){$("#log").textContent=e.message}};
$("#bBoards").onclick=()=>startRun({kind:"boards"});
async function pollJob(){const j=await api("/api/job_status");const l=$("#log");l.textContent=(j.log||"Nothing running.")+(j.hint?"\n\n>>> "+j.hint:"");l.scrollTop=l.scrollHeight;
 $("#job_badge").textContent=j.running?"⏳ "+j.kind+" running…":(j.kind?(j.rc===0?"✔ "+j.kind+" finished":"✘ "+j.kind+" ended with errors"):"");
 if(j.running)setTimeout(pollJob,1500);else if(j.kind==="scan"&&j.rc===0){$("#job_badge").textContent="✔ scan finished - open 1. Jobs"}}
$("#bXs").onclick=()=>search==="__all__"?msg("Pick one search in the first dropdown to download its Excel.",1):location="/api/excel?kind=scanned&search="+encodeURIComponent(search);
$("#bXa").onclick=()=>search==="__all__"?msg("Pick one search in the first dropdown to download its Excel.",1):location="/api/excel?kind=approved&search="+encodeURIComponent(search);
loadSearches().then(load);pollJob();checkProfile();
</script></body></html>
"""
