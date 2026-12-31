"""Windows and macOS Codex model guard. Timer and hooks share small per-thread records."""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime
import functools
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import uuid

# pythonw has no console. nerfed_win checks stdout.isatty() at import time.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

HERE = Path(__file__).resolve()
HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
ROOT = HOME / "model-guard"
# The installed legacy hook path must stay fixed. Its detector is a private,
# versioned copy, separate from the user's standalone codex-nerfed-win checkout.
NERF = (ROOT / "detector-v6" if HERE.parents[2] == HOME / "skills"
        else HERE.parents[2] / "codex-nerfed-win")
HOOKS = HOME / "hooks.json"
NOTICES = ROOT / "notices"
INTERVAL = 1800
PAUSED_INTERVAL = 600
FAMILY_RULE = "either-50"
RETRY_MINUTES = (2, 5, 10)
RECENT_SECONDS = 3600
# A single runner makes the decision. Hooks only wait, never start an inference.
# Leave time for the CLI's WebSocket retries and HTTP fallback, including slow turn lists.
SAMPLE_TIMEOUT = 300
PROBE_TIMEOUT = SAMPLE_TIMEOUT + 300
PREFLIGHT_TIMEOUT = 80
INFLIGHT_LIMIT = PROBE_TIMEOUT + PREFLIGHT_TIMEOUT + 40
WAIT_LIMIT = 6 * 3600
HOOK_TIMEOUT = WAIT_LIMIT + 120
EVENTS = ("PreModelRequest", "PreToolUse")
FAMILY = re.compile(r"(?:gpt-\d+(?:\.\d+)*-)?(sol|astra)\Z", re.I)


def family(name):
    match = FAMILY.fullmatch(str(name or "").strip().split("/")[-1])
    return match.group(1).lower() if match else None


def valid_id(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def stamp():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def read(path, default=None):
    # A Windows reader can briefly lose access while another process replaces the file.
    # Preserve real access failures. They must not be interpreted as a missing hold.
    for attempt in range(6):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return default
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.025)


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_bytes(content)
        for i in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == 9:
                    raise
                time.sleep(0.05)
    finally:
        tmp.unlink(missing_ok=True)


def save(path, data):
    atomic(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def emit(data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


def notice_text(job, decision):
    title = job_name(job) or "当前对话"
    if decision.get("change") == "RESUME":
        status = "复查正常，已解除自动暂停" if decision.get("was_waiting") else "复查正常，已撤回暂停请求"
    elif decision.get("change") in ("PAUSE", "WAIT") and decision.get("held"):
        status = "已暂停" if decision.get("was_waiting") else "已请求暂停，等待确认"
        status += " · 需手动继续" if decision.get("manual") else " · 检测正常后自动继续"
        status += f" · {decision.get('retry_minutes') or settings()['paused']} 分钟后复查"
    else:
        return ""
    def score(key):
        value = decision.get(key)
        if not isinstance(value,(int,float)):
            return "暂无结果"
        return "<50%" if value < .5 and f"{value:.2%}" == "50.00%" else f"{value:.2%}"
    return f"{title} · {status} · Sol {score('sol')} · Astra {score('astra')}"


def publish_notice(job, decision):
    """Persist a transition for the HTML dashboard and local logs.

    The scheduler owns a separate app-server process, so it cannot safely append
    an assistant message to a Desktop thread that already has an active writer.
    The dashboard and notice files are the non-intrusive user-visible fallback.
    """
    text = notice_text(job, decision)
    if not text:
        return None
    payload = {**decision, "title": job.get("title"), "text": text, "noticed": stamp()}
    try:
        save(NOTICES / f"{job['id']}.json", payload)
        with (ROOT / "notifications.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return text


def dashboard_path():
    return ROOT / "dashboard.html"


# User settings and manual controls share a short lock with probe commits, never with inference.
DASHBOARD_URL = "http://127.0.0.1:18427/"
PREFS = ROOT / "settings.json"
CHOICES = [5, 10, 15, 20, 30, 45, 60, 90, 120]


def write_dashboard():
    # Keep the original file link useful. The scheduled job never rewrites the live UI.
    body = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Codex 模型守护</title>'
            '<meta http-equiv="refresh" content="0;url=' + DASHBOARD_URL + '">'
            '<a href="' + DASHBOARD_URL + '">打开实时看板</a></html>')
    atomic(dashboard_path(), body.encode("utf-8"))
    return dashboard_path()


def settings():
    return {"normal": INTERVAL // 60, "paused": PAUSED_INTERVAL // 60,
            "auto": True, "overrides": {}, "version": 0, **read(PREFS, {})}


def automatic(cfg, tid):
    return cfg["overrides"].get(tid, cfg["auto"])


def generation_id():
    return read(ROOT / "enabled.json", {}).get("generation")


def current(job, gen, raw=None):
    if raw is None:
        raw = read(statefile(job["id"]), {})
    return raw if gen and raw.get("generation") == gen and identity(raw) == identity(job) else {}


def has_heartbeat(job, now=None):
    gen = generation_id()
    state = current(job, gen)
    if not state.get("held"):
        return False
    beat = read(waiting(job["id"]), {})
    age = (time.time() if now is None else now) - beat.get("time", 0)
    return (beat.get("generation") == gen and not beat.get("timed_out")
            and beat.get("turn") == job["turn"] and 0 <= age <= 90
            and beat.get("time", 0) >= state.get("hold_since", 0))


def deadline(job, gen, cfg):
    raw = read(statefile(job["id"]), {})
    if not gen or raw.get("generation") != gen or raw.get("model") != job["model"] or raw.get("provider") != job["provider"]:
        return 0
    state = current(job, gen, raw)
    held = state.get("held")
    if state.get("retries"):
        return (state.get("at") or state.get("started") or 0) + retry_minutes(state, cfg)*60
    # Keep cadence per conversation, including after a new turn. Never transfer its verdict.
    return (raw.get("started") or 0) + cfg["paused" if held else "normal"] * 60


def retry_minutes(state, cfg):
    count = int(state.get("retries",0))
    if not count:
        return 0
    return min(RETRY_MINUTES[min(count,len(RETRY_MINUTES))-1],cfg["paused" if state.get("held") else "normal"])


def job_name(job):
    return " ".join((job.get("name") or "").split())[:100]


def inflight(job):
    return ROOT / "inflight" / (job["id"] + ".json")


def _file_lock(stream, release=False):
    """Lock a separate file description in both threads and other processes."""
    if os.name == "nt":
        import msvcrt
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_UN if release else (fcntl.LOCK_EX | fcntl.LOCK_NB))


@contextlib.contextmanager
def control_lock():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "control.lock").open("a+b") as f:
        stop = time.monotonic() + 6
        while True:
            try:
                _file_lock(f)
                break
            except OSError:
                if time.monotonic() > stop:
                    raise TimeoutError("control busy")
                time.sleep(.04)
        try:
            yield
        finally:
            _file_lock(f, release=True)


def audit(kind, job=None, detail=""):
    job = job or {}
    event = {"time": stamp(), "at":time.time(), "kind": kind, "detail": detail, "id": job.get("id"),
             "name": job_name(job) if job else "守护设置"}
    with (ROOT / "controls.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def apply_control(body):
    if not isinstance(body, dict):
        raise ValueError("请求无效")
    with control_lock():
        cfg = settings()
        gen = generation_id()
        if (not gen or body.get("generation") != gen or type(body.get("version")) is not int
                or cfg["version"] != body["version"]):
            raise ValueError("守护状态已变化，请刷新后重试")
        kind = body.get("op")
        if kind == "settings":
            for key in ("normal", "paused"):
                if type(body.get(key)) is not int or body[key] not in CHOICES:
                    raise ValueError("请选择可用的分钟数")
            if type(body.get("auto")) is not bool:
                raise ValueError("自动暂停设置无效")
            if all(cfg[k] == body[k] for k in ("normal", "paused", "auto")):
                return
            cfg.update({k: body[k] for k in ("normal", "paused", "auto")})
            cfg["version"] += 1
            save(PREFS, cfg)
            audit("SETTINGS", detail="常规检测每 %s 分钟 · 暂停后每 %s 分钟复查 · %s" % (
                cfg["normal"], cfg["paused"], "异常暂停" if cfg["auto"] else "只记录"))
            return
        tid = body.get("id")
        if kind == "measure" and valid_id(tid):
            if type(body.get("recent",False)) is not bool:
                raise ValueError("对话状态无效")
            idle = body.get("recent") is True
            job = (recent_jobs(tid) if idle else discover(tid)).get(tid)
            if not job or identity(job)!=identity(body) or (idle and job["last_active"]!=body.get("last_active")):
                raise ValueError("对话状态已经变化，请刷新后再测")
            state = recent_state(job) if idle else current(job,gen)
            if state.get("revision")!=body.get("revision"):
                raise ValueError("对话已有更新，请核对后再测")
            if busy_probe(job):
                raise ValueError("该对话正在测量，请等待结果")
            request = {**job,"generation":gen,"started":time.time(),"by_user":True,"request":uuid.uuid4().hex}
            save(inflight(job),request)
            return request
        if not valid_id(tid) or kind not in ("pause", "resume", "policy"):
            raise ValueError("操作无效")
        job = discover(tid).get(tid)
        if not job or identity(body) != identity(job):
            raise ValueError("对话已经结束或切换了轮次")
        prev = current(job, gen)
        if kind == "policy":
            mode = body.get("policy")
            if mode not in ("default", "on", "off"):
                raise ValueError("策略无效")
            if mode == ("on" if cfg["overrides"].get(tid) else "off" if tid in cfg["overrides"] else "default"):
                return
            if mode == "default":
                cfg["overrides"].pop(tid, None)
            else:
                cfg["overrides"][tid] = mode == "on"
            cfg["version"] += 1
            save(PREFS, cfg)
            audit("POLICY", job, {"default":"沿用全局", "on":"异常时自动暂停", "off":"只记录"}[mode])
            return
        if bool(prev.get("held")) == (kind == "pause") or body.get("revision") != prev.get("revision"):
            raise ValueError("暂停状态已变化，请重新选择")
        pause = kind == "pause"
        acknowledged = not pause and has_heartbeat(job)
        state = {**prev, **job, "generation":gen, "held":pause, "manual":pause,
                 "revision": uuid.uuid4().hex, "controlled":time.time(), "hold_since":time.time() if pause else 0,
                 "change":"MANUAL_PAUSE" if pause else "MANUAL_RESUME"}
        if not prev:
            old = read(statefile(tid), {})
            if old.get("generation") == gen and old.get("provider") == job["provider"] and old.get("model") == job["model"]:
                state["started"] = old.get("started", 0)
        save(statefile(tid), state)
        audit(state["change"], job, "本轮等待手动继续" if pause else "已解除等待" if acknowledged else "已撤回暂停请求")


def detector():
    if not (NERF / "nerfed_win.py").is_file():
        raise FileNotFoundError("codex-nerfed-win")
    if str(NERF) not in sys.path:
        sys.path.insert(0, str(NERF))
    import nerfed_win
    return nerfed_win


def family_scores(analysis):
    """Use calibrated global probabilities, not the top non-target or a conditional score."""
    if not isinstance(analysis,dict):
        return {}
    rows = analysis.get("results")
    used = analysis.get("used_outputs")
    if not isinstance(rows,list) or not rows or type(used) is not int or used<1:
        return {}
    families = {"sol":[], "astra":[]}
    seen = set()
    # V6 has an explicit outside-the-library class. Never renormalize it away.
    unknown = analysis.get("unknown_probability",0)
    if type(unknown) not in (int,float) or not 0 <= unknown <= 1:
        return {}
    values = [unknown]
    for row in rows:
        if not isinstance(row,dict):
            return {}
        prob,model = row.get("probability"),row.get("model")
        if (not isinstance(model,str) or not model or model in seen or type(prob) not in (int,float)
                or not math.isfinite(prob) or not 0 <= prob <= 1):
            return {}
        seen.add(model)
        values.append(prob)
        key = family(model)
        if key:
            families[key].append(prob)
    if not all(families.values()) or not math.isclose(math.fsum(values),1.0,abs_tol=1e-6):
        return {}
    return {key:math.fsum(scores) for key,scores in families.items()}


def family_action(scores):
    return "IN_FAMILY" if max(scores["sol"],scores["astra"]) >= 0.5 else "OUTSIDE"


def failure_code(error):
    """Report a bounded category only. Provider messages may include private data."""
    text = str(error or "").lower()
    if any(t in text for t in ("no finished turn", "no turns yet", "in-progress turn",
                               "thread is busy", "in progress turn", "no persisted history")):
        return "NO_HISTORY"
    if any(t in text for t in ("timed out", "timeout", "time out")):
        return "HISTORY_TIMEOUT" if any(k in text for k in ("thread/turns/list","thread/read")) else "SAMPLE_TIMEOUT"
    if any(t in text for t in ("invalid prompt", "usage policy", "content_policy", "content filter")):
        return "REJECTED"
    if any(t in text for t in ("rate limit","rate_limit","usage limit","quota","429 too many")):
        return "RATE_LIMIT"
    if any(t in text for t in ("unauthorized", "authentication failed", "not logged in", "401 unauthorized")):
        return "AUTH_REQUIRED"
    if any(t in text for t in ("websocket", "connection reset", "connection refused", "stream disconnected",
                               "error sending request", "network error", "dns error")):
        return "CONNECTION"
    if "attempted a tool" in text or "requested " in text and "refused" in text:
        return "TOOL_REQUEST"
    if "did not return a final text" in text:
        return "EMPTY_REPLY"
    return "PROBE_ERROR"


def diagnostics(record):
    details = {}
    elapsed = record.get("elapsed_s")
    if type(elapsed) in (float,int) and math.isfinite(elapsed) and elapsed >= 0:
        details["elapsed_s"] = round(elapsed,1)
    forks = record.get("forks")
    if isinstance(forks,list) and forks and all(isinstance(f,dict) for f in forks):
        details["attempts"] = len(forks)
        issues = {}
        for fork in forks:
            if fork.get("error"):
                code = failure_code(fork["error"])
                issues[code] = issues.get(code,0)+1
        if issues:
            details["issues"] = issues
    return details


def classify(result, tid, model):
    """Preserve the detector verdict and apply the user's guard policy separately."""
    verdict = result.get("assess") or {}
    record = (result.get("record") or {}).get("thread") or {}
    data = {"action":"UNKNOWN", "rule":FAMILY_RULE, "raw":verdict.get("verdict"), "probe":result.get("id")}
    if result.get("error")=="SCORER_ERROR":
        return dict(data,reason="SCORER_ERROR")
    if result.get("error"):
        data["reason"] = failure_code(result["error"])
        return data
    if not family(model) or record.get("id") != tid or record.get("model") != model:
        return dict(data,reason="WRONG_TARGET")
    data.update(diagnostics(result.get("record") or {}))
    analysis = result.get("analysis") or {}
    if not isinstance(analysis,dict):
        return dict(data,reason="NO_SCORES")
    used = analysis.get("used_outputs")
    data["samples"] = used if type(used) is int and used>0 else 0
    if result.get("analysis_error") in ("SCORER_ERROR","SCORE_INVALID"):
        return dict(data,reason="SCORER_ERROR")
    scores = family_scores(analysis)
    if not scores:
        issues = data.get("issues",{})
        if not data["samples"] and issues and sum(issues.values()) == data.get("attempts"):
            return dict(data,reason=next(iter(issues)) if len(issues)==1 else "MULTIPLE_FAILURES")
        return dict(data,reason="NO_SAMPLE" if not data["samples"] else "NO_SCORES")
    # Rank individual models using the same validated global probabilities as the family totals.
    best = max(analysis["results"], key=lambda row: row["probability"])
    if best["probability"] > 0:
        data.update(top=best["model"], p=best["probability"])
    return dict(data,**scores,action=family_action(scores),unknown=analysis.get("unknown_probability"),
                bank=analysis.get("bank_built_at"))


def replay():
    from collections import Counter
    n = detector()
    stats = Counter()
    for path in Path(n.PROBES_DIR).glob("*.json"):
        try:
            r = read(path)
            thread = r["record"]["thread"]
            if family(thread.get("model")) and valid_id(thread["id"]):
                stats[classify(r, thread["id"], thread["model"])["action"]] += 1
        except (ValueError, KeyError, TypeError, OSError):
            stats["UNREADABLE"] += 1
    return dict(stats)


def recent_events(path):
    """Read only the tail, back to the most recent lifecycle event, including long tool turns."""
    with path.open("rb") as f:
        end = f.seek(0, 2)
        rest = b""
        while end:
            size = min(end, 256 * 1024)
            end -= size
            f.seek(end)
            lines = (f.read(size) + rest).split(b"\n")
            rest = lines.pop(0) if end else b""
            for line in reversed(lines):
                head = line[:512]
                if not any(t in head for t in (b'"task_started"', b'"turn_aborted"', b'"task_complete"',
                                              b'"turn_context"', b'"turn_cancelled"')):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                    continue
                payload = row["payload"]
                if row.get("type") == "turn_context":
                    yield "context", payload
                elif row.get("type") == "event_msg" and payload.get("type") in (
                        "task_started", "task_complete", "turn_aborted", "turn_cancelled"):
                    yield payload["type"], payload
                    return


@functools.lru_cache(maxsize=128)
def lifecycle(path, size, modified_ns):
    """Reuse only lifecycle metadata while the transcript is unchanged."""
    return tuple((kind, {"turn_id": data.get("turn_id"), "model": data.get("model")})
                 for kind, data in recent_events(path))


def statefile(tid):
    return ROOT / "threads" / (tid + ".json")


def waiting(tid):
    return ROOT / "waiting" / (tid + ".json")


def identity(job):
    return tuple(job.get(k) for k in ("id", "turn", "model", "provider"))


def active(row, now):
    tid = row["id"]
    if not valid_id(tid) or not family(row["model"]) or row["thread_source"] != "user" or row["archived"]:
        return None
    path = Path(row["rollout_path"])
    if not path.name.endswith(tid + ".jsonl"):
        return None
    stat = path.stat()
    latest = max(row["updated_at"], stat.st_mtime)
    # Only a current, confirmed hold can keep an otherwise stale transcript active.
    stale = now - latest > 2 * INTERVAL
    if stale:
        beat = read(waiting(tid), {})
        if not has_heartbeat({"id":tid, "turn":beat.get("turn"), "model":row["model"],
                              "provider":row["model_provider"]}, now):
            return None
    ctx = None
    for kind, d in lifecycle(path, stat.st_size, stat.st_mtime_ns):
        if kind == "context":
            ctx = ctx or d
            continue
        if kind != "task_started" or not valid_id(d.get("turn_id")):
            return None
        if ctx and (ctx.get("turn_id") != d["turn_id"] or ctx.get("model") != row["model"]):
            return None
        if stale and beat.get("turn") != d["turn_id"]:
            return None
        return {"id": tid, "turn": d["turn_id"], "model": row["model"],
                "provider": row["model_provider"], "name": row["name"]}
    return None


def discover(only=None):
    db = detector().state_db()
    if not db:
        raise RuntimeError("no Codex state database")
    query = """SELECT id,model,model_provider,name,thread_source,archived,rollout_path,updated_at
               FROM threads WHERE archived=0 AND thread_source='user'
               AND (model LIKE '%sol' OR model LIKE '%astra')"""
    args = ()
    if only:
        query += " AND id=?"
        args = (only,)
    with contextlib.closing(sqlite3.connect(Path(db).as_uri()+"?mode=ro", uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(query, args).fetchall()
    result = {}
    now = time.time()
    for row in rows:
        try:
            job = active(row, now)
            if job:
                result[job["id"]] = job
        except (OSError, ValueError, TypeError):
            continue
    return result


def measured_at(state):
    """Only a completed attempt counts. Never use thread, file or control activity."""
    if state.get("action") not in ("IN_FAMILY","OUTSIDE","UNKNOWN") or not state.get("checked"):
        return 0
    try:
        return float(state.get("at") or datetime.datetime.fromisoformat(state["checked"]).timestamp())
    except (ValueError,TypeError,OverflowError,OSError):
        return 0


@functools.lru_cache(maxsize=8)
def logged_measurements(path,size,mtime):
    # A subsequent manual pause on a new turn may have replaced the thread state.
    latest = {}
    with path.open("rb") as stream:
        for line in stream:
            try:
                report = json.loads(line)
            except ValueError:
                continue
            if not isinstance(report,dict) or not isinstance(report.get("results"),list):
                continue
            for row in report["results"]:
                if not isinstance(row,dict) or not valid_id(row.get("id")):
                    continue
                key = (row.get("id"),row.get("model"),row.get("provider"))
                if measured_at(row)>measured_at(latest.get(key,{})):
                    latest[key] = {k:v for k,v in row.items() if k not in ("title","notice")}
    return latest


def recent_state(job):
    key = (job["id"],job["model"],job["provider"])
    states = [read(statefile(job["id"]),{}),read(ROOT/"measurements"/(job["id"]+".json"),{})]
    for name in ("events.jsonl","manual_results.jsonl","previous.jsonl","manual_previous.jsonl"):
        path = ROOT/name
        try:
            stat = path.stat()
            states.append(logged_measurements(path,stat.st_size,stat.st_mtime_ns).get(key,{}))
        except OSError:
            continue
    return max((s for s in states if (s.get("id"),s.get("model"),s.get("provider"))==key
                and measured_at(s)>0),key=measured_at,default={})


def recent_jobs(only=None, check_window=True):
    """Show stopped conversations for one hour from their last actual measurement."""
    now = time.time()
    query = """SELECT id,model,model_provider,name,rollout_path,updated_at
               FROM threads WHERE archived=0 AND thread_source='user'
               AND (model LIKE '%sol' OR model LIKE '%astra')"""
    args = []
    if only:
        query += " AND id=?"
        args.append(only)
    with contextlib.closing(sqlite3.connect(Path(detector().state_db()).as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(query,args).fetchall()
    result = {}
    for row in rows:
        try:
            tid = row["id"]
            if not valid_id(tid) or not family(row["model"]):
                continue
            job = {"id":tid,"model":row["model"],"provider":row["model_provider"],"name":row["name"]}
            checked = measured_at(recent_state(job))
            if check_window and not (checked and 0 <= now-checked < RECENT_SECONDS):
                continue
            path = Path(row["rollout_path"])
            if not path.name.endswith(tid+".jsonl"):
                continue
            stat = path.stat()
            events = lifecycle(path,stat.st_size,stat.st_mtime_ns)
            if not events:
                continue
            kind,meta = events[-1]
            if kind not in ("task_complete","turn_aborted","turn_cancelled") or not valid_id(meta.get("turn_id")):
                continue
            result[tid] = {**job,"turn":meta["turn_id"],"recent":True,"last_active":row["updated_at"],"ended":True}
        except (OSError,ValueError,TypeError):
            continue
    return result


def busy_probe(job):
    state = read(inflight(job),{})
    if state and state.get("generation")==generation_id() and 0 <= time.time()-state.get("started",0) < INFLIGHT_LIMIT:
        return state
    return {}


def same(job):
    if job.get("recent"):
        # A request accepted just before expiry may finish if the turn is still stopped.
        latest = recent_jobs(job["id"],False).get(job["id"],{})
        return (identity(latest)==identity(job) and latest.get("last_active")==job.get("last_active")
                and latest.get("ended")==job.get("ended"))
    return identity(discover(job["id"]).get(job["id"], {})) == identity(job)


def python_command():
    return str(Path(sys.executable).with_name("python.exe")) if os.name == "nt" else sys.executable


def run_child(args, timeout):
    return subprocess.run([python_command(),
                           "-I", "-B", "-X", "utf8", *map(str, args)],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                          cwd=str(HERE.parent), encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def windows_loopback_proxy():
    """Only reuse the user's explicit Windows proxy. Do not discover endpoints or change OS settings."""
    if sys.platform != "win32":
        return None
    import urllib.request
    try:
        # Keep PAC, remote proxies, credentialed URLs, split routes and bypass rules with the client.
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            try:
                if winreg.QueryValueEx(key,"AutoConfigURL")[0]:
                    return None
            except FileNotFoundError:
                pass
        proxies = urllib.request.getproxies_registry()
        proxy = proxies.get("https","")
        if (proxies.get("http", proxy) != proxy
                or not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}/?",proxy,re.I)
                or not 1 <= int(proxy.rstrip("/").rsplit(":",1)[1]) <= 65535
                or urllib.request.proxy_bypass_registry("chatgpt.com")
                or urllib.request.proxy_bypass_registry("api.openai.com")):
            return None
        return proxy
    except (OSError,ValueError,TypeError,AttributeError):
        return None


def sample_environment(provider, env):
    """Build the private sampler environment without modifying the parent process."""
    source = dict(env)
    if provider != "openai":
        return source,"default"
    keys = {k.upper():v for k,v in env.items()}
    if any(k in keys for k in ("HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","WS_PROXY","WSS_PROXY")):
        return source,"inherited"
    from urllib.request import proxy_bypass_environment
    bypass = keys.get("NO_PROXY","")
    if bypass and any(proxy_bypass_environment(host,{"no":bypass})
                      for host in ("chatgpt.com","api.openai.com")):
        return source,"default"
    proxy = windows_loopback_proxy()
    if not proxy:
        return source,"default"
    source["HTTP_PROXY"] = source["HTTPS_PROXY"] = proxy
    source["NO_PROXY"] = ",".join(filter(None,[bypass,"localhost","127.0.0.1","[::1]","::1"]))
    return source,"system"


def sample(job):
    # The detector uses separate ephemeral forks, with hooks disabled. Never use --fresh.
    n = detector()
    if not same(job):
        return {"action": "UNKNOWN", "reason": "STALE"}
    env, route = sample_environment(job["provider"], os.environ)
    started = time.monotonic()
    r = n.run_probe(thread_id=job["id"], queries=3, timeout=SAMPLE_TIMEOUT,
                    trigger="codex-model-guard", env=env)
    meta = (r.get("record") or {}).get("thread") or {}
    if not r.get("error") and meta.get("provider") != job["provider"]:
        return {"action": "UNKNOWN", "reason": "PROVIDER_CHANGED"}
    return dict(classify(r, job["id"], job["model"]), route=route,
                elapsed_s=round(time.monotonic()-started,1))


def probe(job):
    try:
        p = run_child([HERE, "_sample", json.dumps(job)], PROBE_TIMEOUT)
        if p.returncode == 0:
            result=json.loads(p.stdout.strip().splitlines()[-1])
            if isinstance(result,dict) and result.get("action") in ("IN_FAMILY","OUTSIDE","UNKNOWN","STALE"):
                return result
    except subprocess.TimeoutExpired:
        return {"action": "UNKNOWN", "reason": "TIMEOUT"}
    except (OSError, ValueError, IndexError):
        pass
    return {"action": "UNKNOWN", "reason": "PROBE_FAILED"}


def transition(previous, job, result, cfg=None, start=None):
    cfg = cfg or settings()
    prev = previous if identity(previous) == identity(job) else {}
    was = bool(prev.get("held"))
    manual = was and bool(prev.get("manual"))
    action = result["action"]
    # New policies apply prospectively. A manual hold requires manual release.
    outside = action == "OUTSIDE" and automatic(cfg, job["id"])
    held = manual or (was and action != "IN_FAMILY") or outside
    superseded = start is not None and prev.get("controlled", 0) > start
    if superseded:
        held = was  # A newer click wins over a sample already in progress.
    change = "PAUSE" if held and not was else "RESUME" if was and not held else "WAIT" if held else "PASS"
    retries = (prev.get("retries",0)+1) if action=="UNKNOWN" else 0
    retry = retry_minutes({"retries":retries,"held":held},cfg)
    return {**job, **result, "held":held, "manual":manual, "auto":automatic(cfg,job["id"]),
            "rule":FAMILY_RULE, "retries":retries, "retry_minutes":retry,
            "change":change, "superseded":superseded, "checked":stamp(), "at":time.time(), "revision":uuid.uuid4().hex,
            "controlled":prev.get("controlled", 0),
            "hold_since":(prev.get("hold_since", 0) if was else time.time()) if held else 0}


def preflight():
    try:
        doctor = run_child([NERF / "nerfed_win.py","doctor"],PREFLIGHT_TIMEOUT)
        return not doctor.returncode and "[FAIL]" not in doctor.stdout
    except (OSError,subprocess.TimeoutExpired):
        return False


def manual_measurement(request):
    """Run on a background worker. The request has already reserved this thread."""
    job = {key:request[key] for key in ("id","name","model","provider","turn","recent","last_active","ended") if key in request}
    try:
        if not enabled(request["generation"]) or not same(job):
            result={**job,"action":"STALE"}
        else:
            result = check(job,request["generation"],None if preflight() else "DOCTOR_FAILED",request)
    except Exception as exc:
        result = {**job,"action":"ERROR","reason":type(exc).__name__}
    with control_lock():
        result.update(by_user=True)
        report = {"finished":stamp(),"results":[result]}
        log = ROOT/"manual_results.jsonl"
        try:
            if log.exists() and log.stat().st_size>2_000_000:
                os.replace(log,ROOT/"manual_previous.jsonl")
            with log.open("a",encoding="utf-8") as f:
                f.write(json.dumps(report,ensure_ascii=False)+"\n")
        finally:
            if read(inflight(job),{}).get("request")==request["request"]:
                inflight(job).unlink(missing_ok=True)
    return result


def check(job, generation, unavailable=None, request=None):
    tid = job["id"]
    path = statefile(tid)
    with control_lock():
        if request is None:
            if time.time() < deadline(job,generation,settings()) or busy_probe(job):
                return {**job,"action":"COOLDOWN"}
        elif read(inflight(job),{}).get("request")!=request["request"]:
            return {**job,"action":"STALE"}
        if not enabled(generation) or not same(job):
            return {**job,"action":"STALE"}
        start = request["started"] if request else time.time()
        ticket = request or {**job,"generation":generation,"started":start,"request":uuid.uuid4().hex}
        if not request:
            save(inflight(job),ticket)
    try:
        try:
            result = probe(job) if unavailable is None else dict(action="UNKNOWN",reason=unavailable)
        except Exception:
            result = dict(action="UNKNOWN",reason="PROBE_FAILED")
        with control_lock():
            if (not enabled(generation) or result.get("reason")=="STALE" or result.get("action")=="STALE"
                    or read(inflight(job),{}).get("request")!=ticket["request"]):
                return {**job,"action":"STALE"}
            if not same(job):
                # If the user moved on during sampling, keep telemetry but never act on the next turn.
                return {**job,"action":"STALE",**{k:result[k] for k in
                        ("samples","attempts","issues","elapsed_s","route") if k in result}}
            if job.get("recent"):
                decision={**job,**result,"change":"MEASURE","rule":FAMILY_RULE,"by_user":True,
                          "checked":stamp(),"at":time.time(),"revision":uuid.uuid4().hex}
                save(ROOT/"measurements"/(tid+".json"),decision)
                return decision
            previous = current(job,generation)
            decision = transition(previous, job, result, settings(), ticket["started"])
            decision["was_waiting"] = bool(previous.get("held") and has_heartbeat(job))
            decision.update(generation=generation,started=start,by_user=bool(request))
            save(path, decision)
            if decision["change"] in ("PAUSE","WAIT","RESUME"):
                decision["notice"] = publish_notice(job,decision)
            return decision
    finally:
        if not request:
            with control_lock():
                if read(inflight(job),{}).get("request")==ticket["request"]:
                    inflight(job).unlink(missing_ok=True)


def enabled(generation):
    return bool(generation) and read(ROOT / "enabled.json", {}).get("generation") == generation


@contextlib.contextmanager
def lock():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "tick.lock").open("a+b") as f:
        try:
            _file_lock(f)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            _file_lock(f, release=True)


def tick():
    generation = read(ROOT / "enabled.json", {}).get("generation")
    if not generation:
        return {"status": "DISABLED"}
    with lock() as acquired:
        if not acquired:
            return {"status": "ALREADY_RUNNING"}
        report = {"started": stamp(), "status": "OK", "results": []}
        try:
            jobs = list(discover().values())
            report["active"] = len(jobs)
            cfg = settings()
            jobs = [j for j in jobs if deadline(j,generation,cfg) <= time.time() and not busy_probe(j)]
            report["due"] = len(jobs)
            if not jobs:
                save(ROOT / "heartbeat.json", {**report, "finished":stamp()})
                return report
            if jobs:
                ready = preflight()
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    futures = {pool.submit(check,job,generation,None if ready else "DOCTOR_FAILED"):job for job in jobs}
                    for future in concurrent.futures.as_completed(futures):
                        try:
                            result = future.result()
                            if result.get("reason") == "DOCTOR_FAILED":
                                report["status"] = "PARTIAL"
                        except Exception as exc:
                            result = {**futures[future], "action": "ERROR", "reason": type(exc).__name__}
                            report["status"] = "PARTIAL"
                        report["results"].append(result)
        except Exception as exc:
            report.update(status="ERROR", error="DOCTOR_FAILED" if str(exc) == "DOCTOR_FAILED" else type(exc).__name__)
        report["finished"] = stamp()
        save(ROOT / "last.json", report)
        save(ROOT / "heartbeat.json", {"finished":report["finished"], "status":report["status"]})
        log = ROOT / "events.jsonl"
        if log.exists() and log.stat().st_size > 2_000_000:
            os.replace(log, ROOT / "previous.jsonl")
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(report, ensure_ascii=False) + "\n")
        return report


def matching_hold(event, state, generation):
    # PreToolUse can omit model. Never relax the exact conversation, turn or generation match.
    model = event.get("model")
    if model is None and event.get("hook_event_name") == "PreToolUse":
        model = state.get("model")
    return bool(generation and state.get("generation") == generation and state.get("held")
                and state.get("turn") == event.get("turn_id") and family(model)
                and state.get("model") == model and state.get("id") == event.get("session_id"))


def deny(event, state=None):
    state = state or {}
    title = str(state.get("name") or state.get("title") or "当前对话")
    title = " ".join(title.replace("\r", " ").replace("\n", " ").split())[:120]
    top = state.get("top") or "unknown"
    probability = state.get("p")
    percent = f"{float(probability):.2%}" if isinstance(probability, (int, float)) else "unknown"
    reason = (f"Codex Model Guard is holding '{title}'. "
              f"Selected model={state.get('model', 'unknown')}, fingerprint={top} ({percent}). "
              f"守护等待已超时。暂停后每 {settings()['paused']} 分钟复查一次，请查看模型守护看板。")
    if event == "PreToolUse":
        return {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                "permissionDecisionReason": reason}}
    if event == "PreModelRequest":
        return {"systemMessage": reason}
    return {}


def confirm_wait(tid, event, gen):
    # A decision is not evidence that a hook actually reached the gate.
    with control_lock():
        state = read(statefile(tid), {})
        if not enabled(gen) or not matching_hold(event, state, gen):
            return False
        previous = read(waiting(tid), {})
        since = state.get("hold_since", 0)
        first = (previous.get("turn") != state["turn"] or previous.get("time", 0) < since
                 or previous.get("generation") != gen or previous.get("timed_out"))
        save(waiting(tid), {"turn":state["turn"], "time":time.time(), "generation":gen,
                            "hook":event.get("hook_event_name")})
        if first:
            with contextlib.suppress(OSError):
                audit("PAUSED", state, "手动暂停已生效" if state.get("manual") else "自动暂停已生效")
        return True


def gate(event):
    tid = event.get("session_id")
    name = event.get("hook_event_name")
    if (os.environ.get("NERFED_PROBE_PROCESS") or name not in EVENTS
            or not valid_id(tid) or not valid_id(event.get("turn_id"))
            or event.get("thread_id", tid) != tid or event.get("agent_id")):
        return {}
    gen = read(ROOT / "enabled.json", {}).get("generation")
    if not gen:
        return {}
    end = time.monotonic() + WAIT_LIMIT
    next_beat = 0
    while enabled(gen) and matching_hold(event, read(statefile(tid), {}), gen):
        now = time.monotonic()
        if now >= end:
            with control_lock():
                state = read(statefile(tid), {})
                if not enabled(gen) or not matching_hold(event, state, gen):
                    return {}
                save(ROOT / "timeout.json", {"time": stamp(), "id": tid, "event": name})
                save(waiting(tid), {"turn":state["turn"], "generation":gen, "time":time.time(), "timed_out":True})
                with contextlib.suppress(OSError):
                    audit("WAIT_TIMEOUT", state, "本次等待已超时，仍保留暂停请求")
            return deny(name, state)
        if now >= next_beat:
            if not confirm_wait(tid, event, gen):
                return {}
            next_beat = now + 20
        time.sleep(2)
    return {}


def command():
    exe = python_command()
    if os.name != "nt":
        import shlex
        return shlex.join([exe, "-I", "-B", "-X", "utf8", str(HERE), "hook"])
    if not re.fullmatch(r"[a-zA-Z]:[\\\w.\-]+", exe) or any(t in str(HERE) for t in '"$\x60%!\n\r'):
        raise RuntimeError("Unsupported shell characters in Python or script path")
    return f'{exe} -I -B -X utf8 "{HERE}" hook'


def definition():
    return {"hooks": [{"type": "command", "command": command(), "timeout": HOOK_TIMEOUT,
                       "statusMessage": "检查 Sol / Astra 指纹守护状态"}]}


def configure(remove=False):
    """Merge only our groups. Never write trust hashes or the user's config.toml."""
    before = HOOKS.read_bytes() if HOOKS.exists() else None
    if remove and before is None:
        return "absent"
    data = json.loads(before.decode("utf-8-sig")) if before is not None else {}
    groups = data.setdefault("hooks", {})
    changed = False
    for name in EVENTS:
        seq = groups.setdefault(name, [])
        if not isinstance(seq, list):
            raise ValueError("Malformed hooks.json")
        entry = definition()
        if remove:
            if entry in seq:
                seq.remove(entry)
                changed = True
                if not seq:
                    del groups[name]
        elif entry not in seq:
            if any(str(HERE).lower() in json.dumps(g).replace("\\\\", "\\").lower() for g in seq):
                raise ValueError("Review the existing guard hook first")
            seq.append(entry)
            changed = True
    if changed:
        if before is not None:
            atomic(ROOT / ("hooks-" + str(time.time_ns()) + ".bak"), before)
        if (HOOKS.read_bytes() if HOOKS.exists() else None) != before:
            raise RuntimeError("hooks.json changed during setup")
        if remove and data == {"hooks": {}}:
            HOOKS.unlink()
        else:
            save(HOOKS, data)
    return "updated" if changed else "unchanged"


def hook_info():
    n = detector()
    a = n.appserver.AppServer(n.find_codex_bin(), hooks_enabled=True)
    try:
        a.initialize()
        groups = a.request("hooks/list", {}, 30)["data"]
        result = {}
        for group in groups:
            for h in group.get("hooks", []):
                if (h.get("command") == command() and Path(h.get("sourcePath") or "") == HOOKS
                        and h.get("source") == "user"):
                    result[h["eventName"]] = {"trust": h.get("trustStatus"), "enabled": h.get("enabled"),
                                              "timeout": h.get("timeoutSec"), "async": h.get("async")}
        return result
    finally:
        a.close()


def status():
    gen = read(ROOT / "enabled.json", {}).get("generation")
    jobs = list(discover().values())
    for job in jobs:
        s = read(statefile(job["id"]), {})
        job["held"] = bool(gen and gen == s.get("generation") and identity(job) == identity(s) and s.get("held"))
        job["waiting"] = job["held"] and has_heartbeat(job)
    try:
        info = hook_info()
    except Exception as exc:
        info = {"error": type(exc).__name__}
    return {"enabled": bool(gen), "interval_minutes": settings()["normal"],
            "paused_interval_minutes": settings()["paused"], "url": DASHBOARD_URL, "hooks": info, "active": jobs,
            "dashboard": str(dashboard_path()), "last": read(ROOT / "last.json"),
            "last_wait_timeout": read(ROOT / "timeout.json")}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("op", choices=["status", "preview", "replay", "dashboard", "tick", "hook", "prepare",
                                         "remove", "enable", "disable", "_sample"])
    parser.add_argument("job", nargs="?")
    args = parser.parse_args()
    if os.name != "nt":
        os.umask(0o077)
    if args.op == "hook":
        event = json.load(sys.stdin)
        out = gate(event)
        if out:
            emit(out)
        return 0
    if args.op == "status":
        emit(status())
    elif args.op == "preview":
        emit({"active": list(discover().values()), "hooks": {e: [definition()] for e in EVENTS}})
    elif args.op == "replay":
        emit(replay())
    elif args.op == "dashboard":
        emit({"path": str(write_dashboard())})
    elif args.op == "tick":
        report = tick()
        emit(report)
        return 1 if report["status"] in ("ERROR", "PARTIAL") else 0
    elif args.op == "_sample":
        job = json.loads(args.job)
        if not valid_id(job["id"]) or not valid_id(job["turn"]) or not family(job["model"]):
            raise ValueError("invalid job")
        emit(sample(job))
    elif args.op == "enable":
        with control_lock():
            if not generation_id():
                save(ROOT / "enabled.json", {"generation": uuid.uuid4().hex, "since": stamp()})
        emit("enabled")
    elif args.op in ("disable", "remove"):
        with control_lock():
            (ROOT / "enabled.json").unlink(missing_ok=True)
        emit(configure(remove=True) if args.op == "remove" else "disabled")
    elif args.op == "prepare":
        emit(configure())


if __name__ == "__main__":
    sys.exit(main())
