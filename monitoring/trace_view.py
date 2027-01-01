"""仅开发机使用。只读聚合 Python 和 Java 日志，不向商城注册任何调试路由。"""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / ".tools/dev-assistant.log"
HOST = "127.0.0.1"
PORT = 19095
DEV_ORIGINS = {"http://127.0.0.1:5173", "http://localhost:5173"}

# 新的日志字段必须明确加入白名单，不能把任意日志原样发给浏览器。
FIELDS = {
    "chat_started": "",
    "turn_lease": "outcome",
    "salegent_account_read_seconds": "part outcome",
    "read_batch": "count failed parallel",
    "read_checkpoint": "count",
    "read_resumed": "count pending",
    "read_resume_result": "count remaining outcome",
    "read_conflict": "count",
    "calls_grouped": "count",
    "token_budget": "outcome spent reserved limit",
    "catalog_source": "source",
    "salegent_lock_wait_seconds": "outcome",
    "session_loaded": "revision history_turns has_summary recent_count seen_count",
    "history_compacted": "removed",
    "summary_fallback": "removed",
    "receipt_hit": "",
    "model_coordination": "outcome",
    "model_availability": "outcome retry_after",
    "model_http_error": "status reason",
    "skill_loaded": "skill source",
    "skill_unavailable": "skill source",
    "stream_latency": "stage",
    "model_first_text": "",
    "model_input": "round history_turns dropped_turns available_tools",
    "salegent_llm_seconds": "stage outcome input_tokens output_tokens cached_input_tokens",
    "model_reply": "kind",
    "tool_feedback": "tool reason",
    "tool_selected": "round tool",
    "tool_rejected": "reason tool field",
    "salegent_tool_seconds": "tool outcome result_status round",
    "store_request": "route status",
    "catalog_filtered": "attribute_count alternatives inspect_only budget_active excluded candidates before_software software_check",
    "guide_scope": "topics releases platforms inherited",
    "purchase_target": "source position",
    "purchase_revision": "changed_fields",
    "preview_refresh": "outcome",
    "guide_unavailable": "reason",
    "guide_batch": "retry groups reads added tokens",
    "guide_coverage": "groups covered gaps reads more restored",
    "guide_search": "part retry mode revision candidates pool topics supplements reordered before_coverage coverage",
    "guide_cited": "cited reason",
    "software_checked": "verdict cited field",
    "category_check": "outcome",
    "output_check": "outcome reason round stage remaining",
    "repair_result": "outcome reason round count",
    "selection_options": "options width max_width priority",
    "store_ranking": "outcome matched retained",
    "candidates_ranked": "matched comparable retained pages preferences models brands diversity",
    "catalog_incomplete": "matched",
    "inspection_bound": "products",
    "inference_retry": "reason",
    "budget_rechecked": "outcome",
    "plan_restored": "fields",
    "plan_memory": "operation outcome inherited changed removed",
    "joint_checked": "requirements remaining gaps",
    "payment_checked": "verdict has_ticket has_refunds",
    "facts_resolved": "outcome references requested products",
    "selection_rejected": "cause diversity",
    "display_selected": "proposed display_limit distinct_models diversity shown",
    "rendered": "source reason final_reason",
    "turn_finished": "reason cards action",
    "session_revision_conflict": "expected_revision actual_revision operation",
    "session_saved": "revision",
    "salegent_request_seconds": "endpoint outcome status",
}


def recent(path=LOG):
    """按请求聚合交错日志。限制尾部读取量，同时支持旧版没有开始标记的已完成请求。"""
    groups = {}
    try:
        with path.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 2**20))
            lines = f.read(2**20).splitlines()
    except FileNotFoundError:
        return []
    for line in lines:
        if b'"trace_id"' not in line:
            continue
        try:
            e = json.loads(line[line.index(b'{'):])
        except (ValueError, RecursionError):
            continue
        if not isinstance(e, dict):
            continue
        key, name = e.get("trace_id"), e.get("event")
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
            continue
        if not isinstance(name, str) or name not in FIELDS:
            continue
        fields = ["time", "event", "elapsed_ms", *FIELDS[name].split()]
        groups.setdefault(key, []).append({k: e[k] for k in fields if k in e and
            isinstance(e[k], (str, int, float)) and len(str(e[k])) <= 160})
    result = []
    for key, events in reversed(groups.items()):
        if any(e["event"] == "chat_started" or e.get("endpoint") == "chat" for e in events):
            result.append(dict(id=key, steps=events))
            if len(result) == 80:
                break
    return result


class Viewer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != f"{HOST}:{PORT}":
            return self.send_error(403)
        origin = self.headers.get("Origin")
        single = re.fullmatch(r"/traces/([a-f0-9]{32})", self.path)
        if single:
            # 开发商城只能按本次响应的编号读取一条，不能跨域拉取列表。
            if origin not in DEV_ORIGINS:
                return self.send_error(403)
            row = next((r for r in recent() if r["id"] == single[1]), None)
            data = json.dumps(row).encode()
            mime = "application/json"
        elif self.path == "/":
            data = Path(__file__).with_name("trace.html").read_bytes()
            mime = "text/html"
        elif self.path == "/traces":
            if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
                return self.send_error(403)
            data = json.dumps(recent()).encode()
            mime = "application/json"
        else:
            return self.send_error(404)
        self.send_response(200)
        if single:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"Salegent Trace  http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Viewer).serve_forever()
