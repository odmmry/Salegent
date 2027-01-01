"""在项目开发 MySQL 中创建一次性空商城，只复制商品资料。测试后回收，模型请求全离线。"""
import asyncio
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

import httpx
from openai import AsyncOpenAI
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
JAVA = ROOT / ".tools/amazon-corretto-21.jdk/Contents/Home/bin/java"
JAR = Path(os.getenv("RANK_TEST_JAR", ROOT / "backend/salegent-server/target/salegent-server-0.1.0.jar")).resolve()
SKU = "EX-D6248EF9FE-5"
COPY = {"category", "product", "product_sku", "sku_price", "inventory", "attribute_definition",
        "catalog_generation", "product_type_attribute", "spec_template", "product_image"}


def sql(statement):
    return subprocess.check_output(["scripts/mysql-local", "sql", "-Ns"], input=statement,
                                   text=True, cwd=ROOT).strip()


@contextmanager
def sandbox():
    db = "sgrank" + secrets.token_hex(6)
    user = "rank" + secrets.token_hex(6)
    key = secrets.token_hex(18)
    if sql("SELECT @@port") != "13306" or sql("SELECT COUNT(*) FROM product_sku") != "502":
        raise RuntimeError("需要本项目 13306 端口的 502 SKU 演示库")
    sql(f"CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;")
    try:
        statements = []
        for row in sql("SHOW FULL TABLES WHERE Table_type='BASE TABLE'").splitlines():
            name = row.split()[0]
            if not name.replace("_", "").isalnum():
                raise ValueError("表名无效")
            statements.append(f"CREATE TABLE {db}.{name} LIKE salegent.{name};")
            if name in COPY:
                statements.append(f"INSERT INTO {db}.{name} SELECT * FROM salegent.{name};")
        statements.append(f"CREATE TABLE {db}.product_type_fields AS SELECT * FROM salegent.product_type_fields;")
        sql("\n".join(statements))
        sql(f"CREATE USER '{user}'@'127.0.0.1' IDENTIFIED BY '{key}';")
        try:
            sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {db}.* TO '{user}'@'127.0.0.1';")
            yield db, dict(SPRING_PROFILES_ACTIVE="mysql", SPRING_DATASOURCE_USERNAME=user,
                           SPRING_DATASOURCE_URL=f"jdbc:mysql://127.0.0.1:13306/{db}?sslMode=REQUIRED&characterEncoding=UTF-8",
                           SALEGENT_DB_PASSWORD=key, SALEGENT_JWT_KEY=secrets.token_hex(32),
                           SALEGENT_GATEWAY_KEY=secrets.token_hex(32), SALEGENT_TRACKING_KEY=secrets.token_hex(32),
                           SALEGENT_GATEWAY_WORKER="false", SALEGENT_ORDER_SWEEPSTARTMS="2592000000",
                           SALEGENT_TRACKING_INTERVAL_MS="2592000000", SALEGENT_TRACKING_URL="http://127.0.0.1:1",
                           SALEGENT_GATEWAY_URL="http://127.0.0.1:1", SERVER_ADDRESS="127.0.0.1")
        finally:
            sql(f"DROP USER '{user}'@'127.0.0.1';")
    finally:
        sql(f"DROP DATABASE {db};")
        print("已回收临时商城库", flush=True)


def model_transport(calls):
    def reply(request):
        body = json.loads(request.content)
        assert body["stream"]
        if not calls:
            name = "catalog"
            args = dict(category="desktop", budget_yuan=10000, rank_quote="按内存从大到小，同内存选便宜的",
                        preferences=[dict(field="ram_gb", direction="max"), dict(field="price", direction="min")],
                        diversity="brand", display_limit=3)
        elif len(calls) == 1:
            name = "show_products"
            data = json.loads(body["messages"][-1]["content"])["data"]
            assert data["scope"]["strategy"] == "store"
            args = dict(skus=data["display"]["ranked_skus"], focus=["brand"])
            assert args["skus"][2] == SKU
        elif len(calls) == 2:
            name, args = "prepare_purchase", dict(position=3)
        else:
            raise AssertionError("点击重新核对不应消耗模型调用")
        calls.append(name)
        tool = dict(index=0, type="function", id=f"test{len(calls)}", function=dict(name=name, arguments=json.dumps(args)))
        choice = dict(delta=dict(tool_calls=[tool]), finish_reason="tool_calls", index=0)
        data = dict(id="offline", model="offline", created=1, object="chat.completion.chunk", choices=[choice])
        return httpx.Response(200, headers={"content-type":"text/event-stream"},
                              content=("data: " + json.dumps(data) + "\n\ndata: [DONE]\n\n").encode())
    return httpx.MockTransport(reply)


def local_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def ready(url, process):
    with httpx.Client(trust_env=False, timeout=2) as client:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("测试进程意外退出")
            try:
                if client.get(url).is_success and process.poll() is None:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.15)
    raise TimeoutError("本地测试服务未就绪")


def run():
    if not JAR.is_file():
        raise RuntimeError("请先构建商城 JAR")
    with sandbox() as (db, env), ExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        port = local_port()
        origin = "http://127.0.0.1:" + port
        java = subprocess.Popen([str(JAVA) if JAVA.exists() else "java", "-Xmx512m", "-jar", str(JAR)], cwd=work,
                                env=dict(PATH=os.environ["PATH"], HOME=os.environ["HOME"], SERVER_PORT=port, **env),
                                stdout=stack.enter_context((work/"server.log").open("w")), stderr=subprocess.STDOUT)
        stack.callback(stop, java)
        ready(origin + "/api/user/product/schema", java)
        os.environ.update(OPENAI_API_KEY="offline", OPENAI_MODEL_ID="offline", OPENAI_BASE_URL="http://127.0.0.1:1/v1",
                          SALEGENT_REDIS_ENABLED="false", SALEGENT_STORE_URL=origin, SALEGENT_CATALOG_RANKING="true",
                          SALEGENT_BOUNDED_CATALOG="true", SALEGENT_MODEL_STREAM="true")
        sys.path[:0] = [str(ROOT/"agent"), str(ROOT/"scripts/bench")]
        from app.api import chat
        from app.main import app
        from check_ranked_catalog import run as check_ranks

        asyncio.run(check_ranks(origin))
        calls = []
        chat.AsyncOpenAI = lambda **kw: AsyncOpenAI(**kw, http_client=httpx.AsyncClient(transport=model_transport(calls)))
        chat.sessions = chat.ChatSessions(work/"agent.db")
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        agent = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        stack.callback(thread.join, 5)
        stack.callback(setattr, server, "should_exit", True)
        port = local_port()
        web = "http://127.0.0.1:" + port
        vite = subprocess.Popen(["node", "node_modules/vite/bin/vite.js", "--port", port, "--strictPort"],
                                cwd=ROOT/"frontend", env=dict(os.environ, AGENT_URL=agent), stdout=subprocess.DEVNULL)
        stack.callback(stop, vite)
        ready(web, vite)
        browser = subprocess.Popen(["node", "scripts/browser/check-ranking-purchase.cjs"], cwd=ROOT,
                                   env=dict(os.environ, STREAM_WEB=web, RANK_FIXTURE=str(work)))
        stack.callback(stop, browser)
        for _ in range(350):
            if browser.poll() is not None:
                raise RuntimeError("浏览器未生成确认卡")
            if (work/"preview").exists():
                break
            time.sleep(.1)
        else:
            raise TimeoutError("未收到加购预览")
        # 仅在独立数据库中模拟两次页面操作之间的编辑。售价不变。
        assert sql(f"SELECT attributes->>'$.ram_gb' FROM {db}.product_sku WHERE sku_id='{SKU}'") == "32"
        sql(f"""START TRANSACTION;
            UPDATE {db}.product SET content_version=content_version+1 WHERE spu_id='EX-D6248EF9FE';
            UPDATE {db}.product_sku SET attributes=JSON_SET(attributes,'$.ram_gb','16') WHERE sku_id='{SKU}';
            COMMIT;""")
        (work/"updated").touch()
        if browser.wait(timeout=35):
            raise RuntimeError("确认卡联调失败")
        assert calls == ["catalog", "show_products", "prepare_purchase"]
        assert sql(f"SELECT sku_id, quantity FROM {db}.cart_item") == SKU + "\t1"
        print("PASS 购物车终态已核对，复核时模型调用 0 次")


if __name__ == "__main__":
    run()
