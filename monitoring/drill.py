"""用临时 SQLite 和独立端口验证冲突、采集、规则、通知全链路。仅本机运行。"""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import Popen
import json
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from app.session.store import ChatSessions, StaleSession
from app.session.context import ChatContext
from app.infrastructure.observability import registry, trace
from app.model.availability import BalanceGuard
from app.infrastructure.observability import last_coordination_failure
from openai import APIStatusError
import httpx
from prometheus_client import start_http_server


def run(work):
    config = ROOT / "monitoring"
    bins = ROOT / ".tools/monitor"
    db = ChatSessions(work / "demo.db")
    key = db.commit(None, "test", 0, ChatContext(), {"question":"test"})
    trace.set("0"*31+"1")
    try:
        db.commit(key, "test", 0, ChatContext(), {"question":"stale"})
        raise AssertionError("旧版本写入未被拦截")
    except StaleSession:
        assert db.load(key, ["test"])[0] == 1

    # 演练使用独立时钟和指标注册表，不碰当前商城的模型凭证或业务数据。
    last_coordination_failure.set_to_current_time()
    clock = [0]
    balance = BalanceGuard(clock=lambda: clock[0])
    model_request = httpx.Request("POST", "https://model.invalid")
    try:
        with balance.permit():
            raise APIStatusError("offline", response=httpx.Response(402, request=model_request),
                                 body={"code":"insufficient_balance_error"})
    except APIStatusError:
        assert balance.retry_after() == 60

    (work/"prometheus.yml").write_text((config/"prometheus.yml").read_text()
        .replace("18081", "19181").replace("19093", "19193").replace("5s","2s").replace("4s","1s"))
    (work/"rules.yml").write_text((config/"rules.yml").read_text())
    (work/"alertmanager.yml").write_text((config/"alertmanager.yml").read_text().replace("19094","19194"))
    with ExitStack() as stack:
        server, _ = start_http_server(19181, addr="127.0.0.1", registry=registry)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        def launch(*args, output="process.log"):
            stream = stack.enter_context((work/output).open("a"))
            proc = stack.enter_context(Popen(args, cwd=work, stdout=stream, stderr=stream))
            stack.callback(proc.terminate)
            return proc
        receiver = launch(sys.executable, config/"receiver.py","19194",output="events")
        am = launch(next(bins.glob("alertmanager-*/alertmanager")), "--config.file=alertmanager.yml",
                    "--web.listen-address=127.0.0.1:19193","--cluster.listen-address=")
        prom = launch(next(bins.glob("prometheus/*/bin/prometheus")), "--config.file=prometheus.yml",
                      "--web.listen-address=127.0.0.1:19190")
        seen = set()
        required = {("SessionRevisionConflict","firing"), ("ModelBalanceBlocked","firing"),
                    ("ModelBalanceBlocked","resolved"), ("ModelCoordinationDegraded","firing")}
        for _ in range(50):
            if any(p.poll() is not None for p in (receiver,am,prom)):
                break
            for line in (work/"events").read_text().splitlines():
                if not line.startswith("{"):
                    continue
                event = json.loads(line)
                key = event["name"], event["status"]
                if key in seen:
                    continue
                seen.add(key)
                print(line, flush=True)
                if key == ("ModelBalanceBlocked", "firing"):
                    clock[0] += 60
                    with balance.permit():
                        pass
            if required <= seen:
                return
            time.sleep(1)
        raise RuntimeError((work/"process.log").read_text()[-1400:] + (work/"events").read_text()[-300:])


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory))
