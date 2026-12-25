"""本机通知接收器独立于 Agent 运行，Agent 停机时仍能收告警。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone
import json
import sys
import os


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/alerts" or not 0 < size < 1048576:
            return self.send_error(400)
        for alert in json.loads(self.rfile.read(size))["alerts"]:
            print(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(),
                                  status=alert["status"], name=alert["labels"]["alertname"],
                                  summary=alert["annotations"].get("summary")), ensure_ascii=False), flush=True)
        self.send_response(200)
        self.end_headers()


if __name__ == "__main__":
    host = os.getenv("SALEGENT_RECEIVER_BIND", "127.0.0.1")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 19094
    HTTPServer((host, port), Receiver).serve_forever()
