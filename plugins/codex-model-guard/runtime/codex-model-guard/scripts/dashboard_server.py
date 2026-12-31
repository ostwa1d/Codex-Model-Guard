"""Local-only monitor. No generic filesystem, shell, probe or model endpoints."""
from __future__ import annotations

import contextlib
import datetime
import functools
import re
import json
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import guard as g

LOCATION = urlsplit(g.DASHBOARD_URL)
TOKEN = secrets.token_urlsafe(32)
LOCK = threading.Lock()
CACHE = {}
EXPIRY = 0


def records(path, limit=400):
    try:
        with path.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - 1_000_000))
            lines = f.read().splitlines()[-limit:]
    except OSError:
        return
    for line in lines:
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                yield item
        except ValueError:
            continue


def title_text(text, tid, limit=90):
    title = " ".join(str(text or "").split())
    if not title or title.lower() in {tid.lower(),tid[:8].lower()} or g.valid_id(title):
        return ""
    return title if len(title) <= limit else title[:limit-1].rstrip() + "…"


def lookup_threads(ids):
    # Only use sidebar metadata. No rollout content, message body or transcript path.
    if not ids:
        return {}
    path = g.detector().state_db()
    if not path:
        return {}
    with contextlib.closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        fields = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
        title = "substr(title,1,80)" if "title" in fields else "null"
        sql = "SELECT id,name," + title + ",created_at FROM threads WHERE id IN (" + ",".join("?"*len(ids)) + ")"
        return {key:(name,subtitle,created) for key,name,subtitle,created in db.execute(sql,ids)}


def name_conversations(active, events):
    rows = [*active,*events]
    names = {}
    ids = list(dict.fromkeys(r["id"] for r in rows if r.get("id")))
    try:
        index = lookup_threads(ids)
    except (sqlite3.Error, OSError):
        index = {}
    dates = {}
    for r in rows:
        key = r.get("id")
        if not key:
            r["id"] = ""
            r["name"] = "守护服务"
            continue
        if key not in dates:
            created = index.get(key,(None,None,None))[2]
            if not created:
                try:
                    created = int(key.replace("-","")[:12],16)/1000
                except ValueError:
                    created = 0
            dates[key] = time.strftime("%m/%d %H:%M:%S",time.localtime(created)) if 0 < created < 4102444800 else ""
        name = title_text(r.get("name"),key)
        if name:
            names.setdefault(key,name)
    for key in ids:
        name, title, _ = index.get(key,(None,None,None))
        names[key] = (title_text(name,key) or names.get(key) or title_text(title,key,44)
                      or ("对话 · "+dates[key] if dates[key] else "历史对话"))
    labels = list(names.values())
    for key,name in names.items():
        if labels.count(name)>1 and dates[key]:
            names[key]=name+" · "+dates[key]
    for r in rows:
        if r.get("id"):
            r["name"]=names[r["id"]]


@functools.lru_cache(maxsize=400)
def previous_scores(probe, tid, model):
    # Recompute the display only. Do not write to old probes or change decisions.
    if not (isinstance(probe,str) and re.fullmatch(r"[a-fA-F0-9]{10}",probe) and g.valid_id(tid)):
        return {}
    try:
        sample = g.read(Path(g.detector().PROBES_DIR)/(probe+".json"),{})
        if sample.get("id") != probe:
            return {}
        decision = g.classify(sample,tid,model)
        return {key:decision.get(key) for key in ("sol","astra","samples","top","p","unknown","bank")} if "sol" in decision else {}
    except (ValueError,OSError,TypeError,KeyError,AttributeError):
        return {}


@functools.lru_cache(maxsize=300)
def previous_failure(probe, tid, model):
    # Recover the specific cause of old NO_SAMPLE results without changing any records.
    if not (isinstance(probe,str) and re.fullmatch(r"[a-fA-F0-9]{10}",probe) and g.valid_id(tid)):
        return {}
    try:
        sample = g.read(Path(g.detector().PROBES_DIR)/(probe+".json"),{})
        if sample.get("id") != probe:
            return {}
        decision = g.classify(sample,tid,model)
        if decision.get("issues"):
            return {k:decision[k] for k in ("issues","attempts","elapsed_s","reason") if k in decision}
    except (ValueError,OSError,TypeError,KeyError,AttributeError):
        pass
    return {}


def project(r):
    row = dict(r)
    partial = type(row.get("samples")) is int and 0 < row["samples"] < 3
    if (row.get("reason")=="NO_SAMPLE" or partial) and not row.get("attempts") and row.get("probe"):
        extra = previous_failure(row["probe"],row.get("id"),row.get("model"))
        row.update({k:v for k,v in extra.items() if k!="reason" or row.get("reason")=="NO_SAMPLE"})
    if row.get("rule")!=g.FAMILY_RULE and row.get("action") in ("IN_FAMILY","OUTSIDE","UNKNOWN"):
        old = previous_scores(row.get("probe"),row.get("id"),row.get("model"))
        row["legacy"]=True
        if old:
            row.update(**old,reason=None)
            row["previous_action"]=row["action"]
            row["action"]=g.family_action(old)
        elif row["action"] in ("OUTSIDE","IN_FAMILY"):
            row.update(action="UNKNOWN",reason="NO_SCORES")
    row["verdict"]=fingerprint(row)
    if row["verdict"] not in ("match", "mismatch"):
        for key in ("top", "p", "sol", "astra", "unknown"):
            row.pop(key, None)
    return row


def fingerprint(r):
    action = r.get("action")
    if action == "IN_FAMILY":
        return "match"
    if action == "OUTSIDE":
        return "mismatch"
    if action == "STALE" or r.get("reason") == "STALE":
        return "skipped"
    if action in ("ERROR","UNKNOWN") or r.get("kind") == "ERROR":
        return "retry"
    return "unscanned"


def execution(job, state, gen):
    if not gen:
        return "disabled"
    if not state.get("held"):
        return "running"
    if g.has_heartbeat(job):
        return "paused"
    beat = g.read(g.waiting(job["id"]), {})
    if beat.get("generation")==gen and beat.get("turn")==job["turn"] and beat.get("time",0)>=state.get("hold_since",0):
        return "timeout" if beat.get("timed_out") else "unconfirmed"
    return "requested"


def event_time(r):
    try:
        return r.get("at") or datetime.datetime.fromisoformat(r["when"]).timestamp()
    except (ValueError,TypeError,KeyError):
        return 0


def scan_event(r, dt=None):
    return dict(when=r.get("checked") or dt,kind=r.get("change") or r.get("action"),
                **{k:r.get(k) for k in ("id","name","model","provider","top","p","probe","action","reason","raw","manual","samples","attempts","issues","elapsed_s","route","auto","held","at","was_waiting","superseded","sol","astra","rule","retries","retry_minutes","by_user","recent","unknown","bank")})


def collect_events(recent=(),active=()):
    items = []
    for path in ("previous.jsonl","events.jsonl","manual_previous.jsonl","manual_results.jsonl"):
        for report in records(g.ROOT / path):
            dt = report.get("finished") or report.get("started")
            if report.get("status") == "ERROR":
                items.append(dict(when=dt,kind="ERROR",detail=report.get("error","检查失败")))
            for r in (report.get("results") if isinstance(report.get("results"),list) else []):
                if not isinstance(r,dict):
                    continue
                if r.get("action") == "COOLDOWN":
                    continue
                items.append(scan_event(r,dt))
    # Completed results are written per thread first. A batch can take several
    # minutes to finish. Show those decisions now, then use the durable batch log.
    seen = {(r.get("id"), r.get("when")) for r in items}
    for state in recent:
        if (state["id"],state["checked"]) not in seen:
            items.append(scan_event(state))
    for r in records(g.ROOT / "controls.jsonl"):
        items.append(dict(when=r.get("time"),**{k:r.get(k) for k in ("id","kind","detail","name","at")}))
    for r in items:
        r["timestamp"]=int(event_time(r)*1000)
    # The last record written wins ties for legacy data with whole-second times.
    items.reverse()
    items.sort(key=lambda r:r["timestamp"],reverse=True)
    items=[project(row) for row in items[:300]]
    name_conversations(active, items)
    return items


def snapshot():
    gen = g.generation_id()
    cfg = g.settings()
    active = []
    inactive = []
    recent = []
    now = time.time()
    live = g.discover()
    past = g.recent_jobs()
    for job in [*live.values(),*(j for key,j in past.items() if key not in live)]:
        is_recent = bool(job.get("recent"))
        state = g.recent_state(job) if is_recent else g.current(job,gen)
        detected_at=g.measured_at(state) if is_recent else None
        if is_recent and not (job.get("ended") and detected_at and 0 <= now-detected_at < g.RECENT_SECONDS):
            continue
        if not is_recent and state.get("checked") and state.get("change") in ("PAUSE","RESUME","WAIT","PASS"):
            recent.append(state)
        probe = g.current(job,gen,g.busy_probe(job))
        scanning = bool(probe)
        held = not is_recent and bool(state.get("held"))
        due = None if is_recent else g.deadline(job,gen,cfg)
        mode = cfg["overrides"].get(job["id"])
        phase="ended" if is_recent else execution(job,state,gen)
        state=project(state)
        target = inactive if is_recent else active
        target.append({**job, "detected_at":detected_at, "expires_at":detected_at+g.RECENT_SECONDS if is_recent else None,
                       "held":held,"measuring":bool(probe.get("by_user")), "waiting":phase=="paused", "phase":phase, "verdict":state["verdict"], "retry_minutes":g.retry_minutes(state,cfg),
                       "scanning":scanning, "due":due if gen else None,
                       "scanTime":probe.get("started",0)*1000 if scanning else None,
                       "policy":"default" if mode is None else "on" if mode else "off",
                       "auto":g.automatic(cfg,job["id"]),
                       **{k:state.get(k) for k in ("top","p","action","reason","checked","raw","manual","revision","probe","samples","attempts","issues","elapsed_s","route","sol","astra","legacy","retries","unknown","bank","by_user")}})
    events = collect_events(recent,active+inactive)
    inactive.sort(key=lambda r:r["detected_at"],reverse=True)
    active.sort(key=lambda r:(not r["held"],r["name"]))
    heartbeat=g.read(g.ROOT/"heartbeat.json",None) or g.read(g.ROOT/"last.json",{})
    return {"updated":now,"panel_version":"1.3.1","generation":gen,"active":active,"recent":inactive,"events":events,
            "settings":{k:cfg[k] for k in ("normal","paused","auto","version")},"choices":g.CHOICES,
            "last":heartbeat.get("finished"), "health":heartbeat.get("status")}


def get_data():
    global CACHE,EXPIRY
    with LOCK:
        # A service stop or restart must be visible to MCP and the dashboard immediately.
        if time.monotonic() >= EXPIRY or CACHE.get("generation") != g.generation_id():
            CACHE = snapshot()
            EXPIRY = time.monotonic()+1
        return CACHE


class Handler(BaseHTTPRequestHandler):
    server_version = "ModelGuard"
    sys_version = ""

    def log_message(self, *_):
        pass

    def send(self, value, code=200, page=False):
        data = value if page else json.dumps(value,ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ("text/html" if page else "application/json")+"; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Referrer-Policy","no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get("Host")==LOCATION.netloc

    def do_GET(self):
        if not self.valid_host():
            return self.send({},403)
        if self.path in ("/","/dashboard.html","/index.html"):
            page = (HERE / "panel.html").read_bytes().replace(b"__LOCAL_KEY__",TOKEN.encode())
            return self.send(page,page=True)
        if self.path=="/api/status":
            if self.headers.get("Sec-Fetch-Site") not in (None,"same-origin","none"):
                return self.send({},403)
            try:
                return self.send(get_data())
            except Exception:
                return self.send({"error":"本机检测记录暂时不可用"},503)
        self.send({},404)

    def do_POST(self):
        global EXPIRY
        if not (self.valid_host() and self.headers.get("Origin")==g.DASHBOARD_URL.rstrip("/")
                and self.headers.get_content_type()=="application/json"
                and secrets.compare_digest(self.headers.get("X-Panel-Key",""),TOKEN)):
            return self.send({"error":"请刷新当前面板再操作"},403)
        if self.path!="/api/control":
            return self.send({},404)
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 < size <= 2048:
                return self.send({},413)
            data = json.loads(self.rfile.read(size))
            with LOCK:
                request=g.apply_control(data)
                if request:
                    try:
                        threading.Thread(target=g.manual_measurement,args=(request,),daemon=True).start()
                    except RuntimeError:
                        with g.control_lock():
                            path=g.inflight(request)
                            if g.read(path,{}).get("request")==request["request"]:
                                path.unlink(missing_ok=True)
                        raise
                EXPIRY = 0
            return self.send({"ok":True})
        except (json.JSONDecodeError,UnicodeError,TypeError):
            return self.send({"error":"请求格式无效"},400)
        except ValueError as exc:
            return self.send({"error":str(exc)[:80]},409)
        except Exception:
            return self.send({"error":"操作未确认，请核对当前状态"},503)


class LocalServer(ThreadingHTTPServer):
    # macOS must be able to rebind after launchd restarts a panel with TIME_WAIT clients.
    # Do not enable SO_REUSEPORT or loosen Windows binding semantics.
    allow_reuse_address = sys.platform == "darwin"
    allow_reuse_port = False

    def get_request(self):
        conn,addr = super().get_request()
        conn.settimeout(8)
        return conn,addr

    def handle_error(self, request, client_address):
        pass


def open_local(address, timeout=70.0, delay=.5):
    # The previous pythonw process can still own the socket after Task Scheduler
    # reports it stopped. Keep exclusive binding and wait only for transient errors.
    deadline=time.monotonic()+timeout
    while True:
        try:
            return LocalServer(address,Handler)
        except OSError as exc:
            if (getattr(exc,"winerror",None) not in (10048,10013)
                    and exc.errno not in (10048,10013,98,48)) or time.monotonic()>=deadline:
                raise
            time.sleep(delay)


if __name__=="__main__":
    if sys.platform == "darwin":
        import os
        os.umask(0o077)
    if sys.argv[1:] != ["serve"]:
        raise SystemExit("usage: dashboard_server.py serve")
    with open_local((LOCATION.hostname, LOCATION.port)) as server:
        server.serve_forever()
