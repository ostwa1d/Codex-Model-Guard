"""Read-only stdio MCP adapter for the local guard. No sampling or polling loop."""
from __future__ import annotations

import argparse
import http.client
import json
import math
import sys
import time

URL = "http://127.0.0.1:18427/"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LIMIT = 4 * 1024 * 1024
PHASE = {"running": "运行中", "ended": "已停止", "disabled": "守护已关闭", "paused": "已暂停",
         "requested": "已请求暂停", "timeout": "等待超时", "unconfirmed": "暂停未确认"}
VERDICT = {"match": "正常", "mismatch": "异常", "unscanned": "未检测", "retry": "等待重试", "skipped": "已跳过"}
ACTION = {"MANUAL_PAUSE": "手动请求暂停", "MANUAL_RESUME": "手动继续", "PAUSED": "已确认暂停",
          "PAUSE": "已请求暂停", "WAIT": "保留暂停请求", "WAIT_TIMEOUT": "等待超时", "RESUME": "解除自动暂停",
          "SETTINGS": "设置更新", "POLICY": "策略更新", "ERROR": "等待重试", "STALE": "已跳过",
          "MEASURE": "手动重新检测", "SCAN": "检测中", "PASS": "检测完成"}
REASONS = {'SAMPLE_TIMEOUT': '采样超时', 'HISTORY_TIMEOUT': '读取对话超时', 'REJECTED': '服务端拒绝请求', 'RATE_LIMIT': '额度或速率受限', 'AUTH_REQUIRED': '需要重新登录', 'CONNECTION': '网络连接失败', 'TOOL_REQUEST': '采样触发工具调用', 'EMPTY_REPLY': '没有收到文本', 'MULTIPLE_FAILURES': '多个采样分支失败',
           "SCORER_ERROR":"评分器暂时不可用", "NO_HISTORY": "缺少可用历史轮次", "NO_SAMPLE": "没有有效样本", "NO_SCORES": "缺少有效分数",
           "TIMEOUT": "探测超时", "PROBE_FAILED": "探测未完成", "PROBE_ERROR": "采样出错",
           "STALE": "轮次已变更", "WRONG_TARGET": "检测目标已变更", "PROVIDER_CHANGED": "供应商已变更",
           "DOCTOR_FAILED": "环境自检未通过"}
QUERY = {"type": "string", "maxLength": 120, "description": "按对话标题包含的文字过滤，留空显示全部"}
COUNT = {"type": "integer", "minimum": 1, "maximum": 50, "default": 10, "description": "返回最近的记录条数"}
SPECS = {
    "guard_status": ("查询本机模型守护看板、各类对话数量、扫描间隔和上次调度。只读，不触发模型探测。", {}),
    "guard_conversations": ("查询本机守护的活跃对话及一小时内测过的已停止对话，分别返回执行状态和指纹结果。只读。", {"query": QUERY}),
    "guard_log": ("按时间从新到旧查询本机模型守护日志。包含指纹结果、暂停与恢复等事件。只读，不采样。", {"query": QUERY, "limit": COUNT})
}
TOOLS = [{"name": name, "description": desc,
          "inputSchema": {"type": "object", "properties": props, "additionalProperties": False},
          "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}}
         for name, (desc, props) in SPECS.items()]


def read_panel():
    # Direct loopback only. No proxy, redirects, page tokens, cookies or arbitrary requests.
    conn = http.client.HTTPConnection("127.0.0.1", 18427, timeout=5)
    try:
        conn.request("GET", "/api/status")
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("unavailable")
        data = response.read(LIMIT+1)
        if len(data) > LIMIT:
            raise ValueError("oversized")
        obj = json.loads(data)
        if not (isinstance(obj, dict) and isinstance(obj.get("settings"), dict)
                and all(isinstance(obj.get(k), list) for k in ("active", "recent", "events"))):
            raise ValueError("unexpected response")
        return obj
    finally:
        conn.close()


def title(row):
    return " ".join(str(row.get("name") or "守护任务").split())[:100]


def result(row):
    out = {"对话": title(row), "检测状态": VERDICT.get(row.get("verdict"), "未检测")}
    if row.get("verdict")=="retry" and (row.get("phase")=="ended" or row.get("recent")):
        out["检测状态"]="可手动重试"
    for label, key in (("指定模型", "model"), ("检测时间", "checked")):
        if isinstance(row.get(key), str):
            out[label] = row[key][:80]
    if row.get("verdict") in ("match", "mismatch") and not row.get("scanning"):
        prob, unknown, model = row.get("p"), row.get("unknown"), row.get("top")
        if isinstance(model, str) and model.strip() and type(prob) in (float, int) and 0 < prob <= 1:
            out["库内最像"] = model[:80]
            out["单个模型置信度"] = f"{100*prob:.4f}%"
            if type(unknown) in (float, int) and prob < unknown <= 1:
                out["提示"] = "库外概率更高"
    for label, key in (("Sol", "sol"), ("Astra", "astra"), ("库外概率","unknown")):
        n = row.get(key)
        if type(n) in (float, int) and 0 <= n <= 1:
            out[label] = "<50%" if n<.5 and f"{100*n:.4f}"=="50.0000" else f"{100*n:.4f}%"
    if type(row.get("samples")) is int:
        out["有效样本数"] = row["samples"]
    if type(row.get("attempts")) is int:
        out["采样分支数"] = row["attempts"]
    if type(row.get("elapsed_s")) in (int,float):
        out["检测耗时（秒）"] = row["elapsed_s"]
    if isinstance(row.get("issues"),dict):
        out["分支问题"] = {REASONS[key]:n for key,n in row["issues"].items()
                           if key in REASONS and type(n) is int and n>0}
    if row.get("reason") in REASONS:
        out["原因"] = REASONS[row["reason"]]
    if row.get("manual") and row.get("held"):
        out["暂停方式"] = "手动，需手动继续"
    if row.get("by_user"):
        out["触发方式"] = "手动重新检测"
    return out


def render(name, args, data):
    live, recent, cfg = data["active"], data["recent"], data["settings"]
    if name == "guard_status":
        return {"看板": URL, "可访问": True, "已启用扫描": bool(data.get("generation")),
                "上次调度": data.get("last"), "调度结果": data.get("health"),
                "常规检测间隔（分钟）": cfg["normal"], "暂停后复查间隔（分钟）": cfg["paused"],
                "全局异常处理": "自动暂停" if cfg["auto"] else "仅记录",
                "活跃": len(live), "近一小时检测后已停止": len(recent),
                "活跃中异常": sum(r.get("verdict") == "mismatch" for r in live),
                "已确认暂停": sum(r.get("phase") == "paused" for r in live),
                "暂停待确认": sum(r.get("phase") in ("requested", "unconfirmed") for r in live)}
    query = args.get("query", "").strip().casefold()
    if name == "guard_conversations":
        rows = []
        for r in live + recent:
            if query not in title(r).casefold():
                continue
            item = result(r)
            item["对话状态"] = PHASE.get(r.get("phase"), "未知")
            item["正在检测"] = bool(r.get("scanning"))
            if r.get("phase") != "ended":
                item["异常处理"] = ("跟随全局" if r.get("policy") == "default" else "单独设置") + (" · 自动暂停" if r.get("auto") else " · 仅记录")
            due = r.get("due")
            if r.get("phase") != "ended" and isinstance(due, (int, float)) and math.isfinite(due) and due > 0:
                item["预计下次检测"] = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(due))
            rows.append(item)
        return {"匹配数": len(rows), "对话": rows[:100]}
    rows = []
    for r in data["events"]:
        if query not in title(r).casefold():
            continue
        item = result(r)
        item["时间"] = r.get("when")
        item["事件"] = ACTION.get(r.get("kind"), "检测记录")
        if r.get("kind")=="RESUME" and r.get("was_waiting") is False:
            item["事件"]="撤回尚未确认的暂停请求"
        if r.get("kind")=="WAIT" and r.get("was_waiting"):
            item["事件"]="保持暂停"
        if r.get("kind")=="MANUAL_RESUME" and r.get("detail")=="已撤回暂停请求":
            item["事件"]="手动撤回暂停请求"
        if r.get("kind") in ("SETTINGS","POLICY","MANUAL_PAUSE","MANUAL_RESUME","PAUSED","WAIT_TIMEOUT"):
            item.pop("检测状态",None)
        if r.get("legacy"):
            item["历史记录"] = "指纹按当前规则展示，动作保留当时记录"
        rows.append(item)
        if len(rows) >= args.get("limit", 10):
            break
    return {"记录": rows}


def invoke(name, args):
    if not isinstance(name, str) or name not in SPECS or not isinstance(args, dict) or args.keys() - SPECS[name][1].keys():
        raise ValueError
    query, limit = args.get("query", ""), args.get("limit", 10)
    if not isinstance(query, str) or len(query) > 120 or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError
    try:
        return render(name, args, read_panel()), False
    except (OSError, ValueError, http.client.HTTPException, KeyError, TypeError, AttributeError, OverflowError):
        return {"看板": URL, "可访问": False, "说明": "无法读取看板。请检查本地服务状态，未触发模型探测。"}, True


def handle(msg):
    if not isinstance(msg, dict) or "id" not in msg:
        return None
    reply = {"jsonrpc": "2.0", "id": msg["id"]}
    method, params = msg.get("method"), msg.get("params", {})
    try:
        if not isinstance(params, dict):
            raise ValueError
        if method == "initialize":
            version = params.get("protocolVersion")
            payload = {"protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "model-guard", "version": "1.3.1"}}
        elif method == "ping":
            payload = {}
        elif method == "tools/list":
            payload = {"tools": TOOLS}
        elif method == "tools/call":
            value, error = invoke(params.get("name"), params.get("arguments", {}))
            payload = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": error}
        else:
            return dict(reply, error={"code": -32601, "message": "Method not found"})
        return dict(reply, result=payload)
    except ValueError:
        return dict(reply, error={"code": -32602, "message": "Invalid parameters"})


def main():
    if len(sys.argv) > 1:
        parser = argparse.ArgumentParser()
        parser.add_argument("tool", choices=["status", "log", "conversations"])
        parser.add_argument("--query")
        parser.add_argument("--limit", type=int)
        args = parser.parse_args()
        try:
            data, error = invoke("guard_"+args.tool, {k: v for k, v in vars(args).items() if k != "tool" and v is not None})
        except ValueError:
            parser.error("invalid filter or limit")
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return int(error)
    for line in sys.stdin:
        try:
            reply = handle(json.loads(line))
        except (ValueError, RecursionError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            print(json.dumps(reply, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
