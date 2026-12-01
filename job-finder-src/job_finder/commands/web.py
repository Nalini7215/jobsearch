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


def api_jobs(name):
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
            "approved": str(a.get("Status") or "") in ("Approved", "Applied", "Interview", "Offer") or str(r.get("Status")) == "Approved",
            "applied": str(a.get("Applied") or r.get("Applied") or "No") == "Yes",
            "docs_ok": str(a.get("Docs OK") or "No") == "Yes",
            "cv_match": _clean(a.get("CV Match %") or r.get("CV Match %")),
            "pack_files": files,
            "build": building,
        })
        out.append(row)
    return {"search": s.name, "jobs": out}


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


def api_gaps(name):
    from job_finder.commands import gaps
    s = _search(name)
    args = argparse.Namespace(all=False, top=25, status="all", out=None, json=False, search=s.name)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            gaps.run(args)
        except SystemExit:
            pass
    path = os.path.join(s.folder, "gaps_report.md")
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
            if u.path == "/api/searches":
                return self._send(200, api_searches())
            if u.path == "/api/jobs":
                return self._send(200, api_jobs(q.get("search")))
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
a{color:var(--ac);text-decoration:none}a:hover{text-decoration:underline}.sm{font-size:12px;color:#57606a}
</style></head><body>
<header><h1>Job board</h1>
<select id="search"></select>
<input id="q" placeholder="filter text" size="18"><select id="st"><option value="">All</option><option>New</option><option>Approved</option><option>Applied</option><option>Skipped</option></select>
<label class="sm">min ATS <input id="min" type="number" value="0" style="width:60px"></label>
<span style="flex:1"></span>
<button class="p" id="bApprove">Approve selected</button>
<button id="bWith">Withdraw</button><button id="bSkip">Skip</button><button id="bGaps">Gap report</button><button id="bRef">Refresh</button></header>
<div id="msg"></div><div class="sm" id="pdfnote" style="padding:0 16px"></div><div id="gaps"></div>
<table><thead><tr><th><input type="checkbox" id="all"></th>
<th data-k="ID">ID</th><th data-k="Company">Company</th><th data-k="Job Role">Role</th><th data-k="Location">Location</th>
<th data-k="Platform">Source</th><th data-k="ATS %">ATS %</th><th data-k="cv_match">CV match</th><th data-k="Status">Status</th><th>Files / actions</th></tr></thead>
<tbody id="rows"></tbody></table>
<script>
let JOBS=[],SORT=["ATS %",-1],OPEN=new Set(),search="";
const $=s=>document.querySelector(s);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const cls=v=>v==null||v===""?"":v>=75?"good":v>=50?"mid":"low";
function msg(t,bad){const m=$("#msg");m.textContent=t;m.style.display=t?"block":"none";m.style.background=bad?"#ffebe9":"#ddf4ff"}
async function api(path,body){const r=await fetch(path,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({search,...body})}:{});
 const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j}
async function loadSearches(){const j=await api("/api/searches");const s=$("#search");
 s.innerHTML=j.searches.filter(x=>x.exists).map(x=>`<option ${x.name===j.current?"selected":""}>${esc(x.name)}</option>`).join("")||"<option>(no scans yet)</option>";
 search=s.value}
async function load(){try{const j=await api("/api/jobs?search="+encodeURIComponent(search));JOBS=j.jobs;render();
 if(JOBS.some(x=>x.build==="building"))setTimeout(load,3000)}catch(e){msg("Could not load: "+e.message,1)}}
function visible(){const q=$("#q").value.toLowerCase(),st=$("#st").value,mn=+$("#min").value||0;
 return JOBS.filter(j=>(!st||j.Status===st||(st==="Approved"&&j.approved))&&(j["ATS %"]||0)>=mn&&(!q||JSON.stringify(j).toLowerCase().includes(q)))
 .sort((a,b)=>{const k=SORT[0],x=a[k]??-1,y=b[k]??-1;return (x>y?1:x<y?-1:0)*SORT[1]})}
function links(j){let h=j.pack_files.map(f=>`<a target="_blank" href="/pack/${j.ID}/${encodeURIComponent(f)}?search=${encodeURIComponent(search)}">${esc(f)}</a>`).join(" · ");
 if(j.build!=="building"&&j.approved&&!j.applied&&j.pack_files.includes("cv.html")&&!j.pack_files.includes("cv.pdf"))h+=' <span class="gap" title="Run once:  playwright install chromium   then press Rebuild CV">cv.pdf not made yet - see note below</span>';
 if(j.build==="building")h+=' <span class="pill">building CV…</span>';else if(j.build.startsWith("error"))h+=` <span class="gap">${esc(j.build)}</span>`;return h}
function render(){const body=$("#rows");body.innerHTML="";
 $("#pdfnote").textContent=JOBS.some(j=>j.approved&&!j.applied&&j.pack_files.includes("cv.html")&&!j.pack_files.includes("cv.pdf"))?"cv.pdf could not be created. Run this once in PowerShell:  playwright install chromium  - then press Rebuild CV. (You can open cv.html meanwhile.)":"";
 for(const j of visible()){const tr=document.createElement("tr");tr.className="job";
  const st=j.applied?"Applied":j.approved?"Approved":j.Status||"New";
  tr.innerHTML=`<td><input type="checkbox" class="sel" value="${j.ID}"></td><td>${j.ID}</td><td>${esc(j.Company)}</td>
  <td><a href="#" class="tog" data-id="${j.ID}">${esc(j["Job Role"])}</a></td><td>${esc(j.Location)}</td><td>${esc(j.Platform)}</td>
  <td class="${cls(j["ATS %"])}">${j["ATS %"]??""}</td><td class="${cls(j.cv_match)}">${j.cv_match??""}</td><td><span class="pill">${esc(st)}</span>${j.docs_ok?' <span class="pill">docs OK</span>':""}</td>
  <td>${links(j)} ${j.approved&&!j.applied&&j.pack_files.includes("cv.pdf")?` <button data-a="docs_ok" data-id="${j.ID}">${j.docs_ok?"Undo docs OK":"Docs OK"}</button>`:""}
  ${j.approved&&!j.applied?` <button data-a="build" data-id="${j.ID}">Rebuild CV</button>`:""}
  ${j.approved&&!j.applied?` <button data-a="applied" data-id="${j.ID}">Mark applied</button>`:""}</td>`;
  body.appendChild(tr);
  if(OPEN.has(j.ID)){const d=document.createElement("tr");d.className="detail";
   const sk=(s,c)=>String(s||"").split(/[,;]/).map(x=>x.trim()).filter(Boolean).map(x=>`<span class="${c}">${esc(x)}</span>`).join("");
   d.innerHTML=`<td></td><td colspan="9"><div>${esc(j["Fit Summary"])}</div><div class="sm" style="margin:6px 0">Matched: ${sk(j["Matched Skills"],"have")||"-"}</div>
   <div class="sm">Gaps: ${sk(j["Missing Skills"],"gap")||"-"}</div>
   <div class="sm" style="margin-top:6px">${j.Salary?esc(j.Salary)+" · ":""}${j["UK Sponsor"]?"Sponsor: "+esc(j["UK Sponsor"])+" · ":""}${j["Closing Date"]?"Closes "+esc(j["Closing Date"])+" · ":""}
   ${j["Job URL"]?`<a target="_blank" rel="noopener" href="${esc(j["Job URL"])}">Open job posting ↗</a>`:""}</div></td>`;body.appendChild(d)}}
}
function ids(){return [...document.querySelectorAll(".sel:checked")].map(x=>+x.value)}
async function act(a,list,extra){if(!list.length){msg("Tick at least one job first.",1);return}
 try{const r=await api("/api/"+a,{ids:list,...extra});
  const n=a==="approve"?`Approved ${(r.approved||[]).length}; CV packs are being built.${(r.skipped||[]).length?" Skipped: "+r.skipped.map(s=>s.reason).join("; "):""}`:`${a} done.`;
  msg(n+((r.refused||[]).length?" Refused: "+r.refused.join(", "):""));await load()}catch(e){msg(e.message,1)}}
$("#bApprove").onclick=()=>act("approve",ids());$("#bWith").onclick=()=>act("withdraw",ids());$("#bSkip").onclick=()=>act("skip",ids());
$("#bRef").onclick=load;$("#bGaps").onclick=async()=>{const g=$("#gaps");if(g.style.display==="block"){g.style.display="none";return}
 g.textContent="Working…";g.style.display="block";try{g.textContent=(await api("/api/gaps?search="+encodeURIComponent(search))).markdown}catch(e){g.textContent=e.message}};
$("#all").onchange=e=>document.querySelectorAll(".sel").forEach(c=>c.checked=e.target.checked);
for(const s of ["#q","#st","#min"])$(s).oninput=render;
$("#search").onchange=e=>{search=e.target.value;load()};
document.querySelector("thead").onclick=e=>{const k=e.target.dataset.k;if(!k)return;SORT=[k,SORT[0]===k?-SORT[1]:1];render()};
$("#rows").onclick=e=>{const t=e.target;if(t.classList.contains("tog")){e.preventDefault();const i=+t.dataset.id;OPEN.has(i)?OPEN.delete(i):OPEN.add(i);render()}
 else if(t.dataset.a){const v=t.dataset.a==="docs_ok"?{value:t.textContent==="Docs OK"}:{};act(t.dataset.a,[+t.dataset.id],v)}};
loadSearches().then(load);
</script></body></html>
"""
