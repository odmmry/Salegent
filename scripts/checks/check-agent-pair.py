"""本机双实例验收。只操作本次随机生成的 Compose 项目，始终清理临时卷。"""
import asyncio
from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]
CHAT = "/api/user/agent/chat"
PAIRS = 8
GUEST = secrets.token_urlsafe(24)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def body(session=None):
    payload = dict(question="你好", client_request_id=secrets.token_hex(12))
    if session:
        payload.update(continuation=session["continuation"], expected_revision=session["revision"])
    return payload


class Lab:
    def __init__(self, enabled):
        self.project = "salegent-agent-test-" + secrets.token_hex(6)
        self.enabled = enabled

    def compose(self, *args, check=True):
        cmd = ["docker", "compose", "-p", self.project, "-f", "infra/agent-lab/compose.yaml", *args]
        proc = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, LAB_REDIS=str(self.enabled).lower()),
                              text=True, capture_output=True, timeout=90)
        if check and proc.returncode:
            raise RuntimeError(f"{args}: {proc.stderr[-1200:]}")
        return proc.stdout.strip()

    async def start(self):
        self.compose("up", "-d")
        origin = "http://" + self.compose("port", "proxy", "80")
        self.client = httpx.AsyncClient(base_url=origin, trust_env=False, timeout=55)
        for _ in range(60):
            try:
                urls = ["/a/health", "/b/health", "/probe/stats"]
                replies = await asyncio.gather(*(self.client.get(u, timeout=2) for u in urls))
                if all(r.status_code == 200 for r in replies):
                    self.nodes = {r.headers["x-lab-upstream"]: name
                                  for r, name in zip(replies, ("a", "b"))}
                    require(len(self.nodes) == 2, "Nginx 必须实际连接两个不同的进程")
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(.25)
        raise RuntimeError("实验容器未就绪")

    async def send(self, node, payload, guest=GUEST):
        path = f"/{node}" + CHAT if node else CHAT
        return await self.client.post(path, json=payload, headers={"Cookie": f"SALEGENT_CHAT={guest}"})

    async def seed(self):
        result = (await self.send("a", body())).raise_for_status().json()
        require(result["revision"] == 1, "首轮版本不符")
        return result

    async def stats(self):
        return (await self.client.get("/probe/stats")).raise_for_status().json()

    async def control(self, **params):
        (await self.client.post("/probe/control", params=params)).raise_for_status()

    async def delta(self, before, turns, chats=0):
        after = await self.stats()
        diff = {key: after[key] - before[key] for key in ("calls", "turns", "receipts", "chats")}
        require(diff["turns"] == diff["receipts"] == turns and diff["chats"] == chats,
                f"落库不符合预期 {diff}")
        return diff

    async def metric(self, node, prefix):
        r = (await self.client.get(f"/{node}/metrics")).raise_for_status()
        return sum(float(line.split()[-1]) for line in r.text.splitlines() if line.startswith(prefix))

    async def wait_blocked(self):
        for _ in range(150):
            if (await self.stats())["blocked"]:
                return
            await asyncio.sleep(.025)
        raise RuntimeError("慢请求未进入模拟模型")

    async def compete(self, duplicate):
        """两个实例同时使用同一版。区分同一请求的重试与两条不同消息。"""
        sessions = [await self.seed() for _ in range(PAIRS)]
        await self.control(slow=True)
        before = await self.stats()
        replays = sum([await self.metric(n, "salegent_receipt_hits_total ") for n in "ab"])
        writes = sum([await self.metric(n, "salegent_revision_conflicts_total ") for n in "ab"])

        async def pair(session):
            x = body(session)
            y = x if duplicate else dict(body(session), question="请介绍一下你自己")
            rs = await asyncio.gather(self.send("a", x), self.send("b", y))
            codes = sorted(r.status_code for r in rs)
            if duplicate and self.enabled:
                require(codes == [200, 200], f"重复请求返回 {codes}")
                first, second = (r.json() for r in rs)
                changed = [k for k in first.keys() | second.keys() if first.get(k) != second.get(k)]
                require(first == second, f"回执不一致的字段 {changed}")
            else:
                require(codes == [200, 409], f"并发返回异常 {codes}")
            for r in rs:
                if r.is_success:
                    require(r.json()["revision"] == 2 and r.json()["continuation"] == session["continuation"],
                            "会话错配或版本重复递增")
            return codes

        # 逐组发两条并发请求，隔离同一会话竞争与机器整体负载。
        results = [await pair(session) for session in sessions]
        await self.control()
        diff = await self.delta(before, PAIRS)
        diff["replays"] = int(sum([await self.metric(n, "salegent_receipt_hits_total ")
                                    for n in "ab"]) - replays)
        require(diff["replays"] == (PAIRS if duplicate and self.enabled else 0), f"回执重放计数异常 {diff}")
        diff["statuses"] = dict(Counter(str(code) for pair in results for code in pair))
        diff["stale_writes"] = int(sum([await self.metric(n, "salegent_revision_conflicts_total ")
                                        for n in "ab"]) - writes)
        require(diff["calls"] == PAIRS + diff["stale_writes"], f"模型调用与并发提交不一致 {diff}")
        if self.enabled:
            require(diff["stale_writes"] == 0, f"租约未串行化 {diff}")
        else:
            require(diff["stale_writes"] > 0, "未形成跨进程竞争，本轮结果无效")
        return diff

    async def benchmark(self, target):
        """同样的 8 路并发。单实例组固定走 A，双实例组走 Nginx 轮询。"""
        async def timed():
            start = time.perf_counter()
            result = (await self.send(target, body(), secrets.token_urlsafe(24))).raise_for_status()
            elapsed = (time.perf_counter() - start) * 1000
            require(result.json()["revision"] == 1, "独立请求出现非初始版本")
            return elapsed, self.nodes[result.headers["x-lab-upstream"]]

        before = await self.stats()
        start = time.perf_counter()
        async def worker():
            return [await timed() for _ in range(6)]
        batches = await asyncio.gather(*(worker() for _ in range(8)))
        elapsed = time.perf_counter() - start
        times, nodes = zip(*(row for batch in batches for row in batch))
        require(len(set(nodes)) == (1 if target else 2), "流量未按计划分配")
        diff = await self.delta(before, len(nodes), len(nodes))
        require(diff["calls"] == len(nodes), "独立请求调用计数异常")
        return dict(hits=dict(Counter(nodes)), requests_per_second=round(len(times)/elapsed, 2),
                    median_ms=round(statistics.median(times), 2),
                    p95_ms=round(sorted(times)[math.ceil(.95*len(times))-1], 2))

    async def expiry(self):
        """只加速本例的租约到期。B 写入后放行 A，确保迟到结果不能覆盖新状态。"""
        session = await self.seed()
        before = await self.stats()
        lost = 'salegent_turn_leases_total{outcome="lost"}'
        initial = await self.metric("a", lost)
        await self.control(hold=True)
        old = asyncio.create_task(self.send("a", body(session)))
        try:
            await self.wait_blocked()
            name = "salegent:turn:v1:" + sha256(session["continuation"].encode()).hexdigest()
            result = self.compose("exec", "-T", "redis", "redis-cli", "PEXPIRE", name, "1")
            require(result == "1", "未找到本轮租约")
            new = body(session)
            winner = (await self.send("b", new)).raise_for_status()
        finally:
            await self.control()
            late = await old
        require(late.status_code == 409 and winner.json()["revision"] == 2, "过期持有者写入未被拦截")
        require(await self.metric("a", lost) > initial, "缺少租约丢失记录")
        replay = await self.send("a", new)
        require(replay.json() == winner.json() and replay.status_code == 200, "B 的结果未保留")
        return dict(await self.delta(before, 1), late_status=late.status_code)

    async def redis_outage(self):
        session = await self.seed()
        before = await self.stats()
        fallback = 'salegent_turn_leases_total{outcome="fallback"}'
        initial = await self.metric("a", fallback)
        self.compose("pause", "redis")
        try:
            await self.control(hold=True)
            old = asyncio.create_task(self.send("a", body(session)))
            await self.wait_blocked()
            winner = (await self.send("b", body(session))).raise_for_status()
            await self.control()
            late = await old
            require(late.status_code == 409 and await self.metric("a", fallback) > initial,
                    "Redis 超时后未观察到回退与版本保护")
        finally:
            self.compose("unpause", "redis")
            await self.control()
        await asyncio.sleep(3.2)
        acquired = 'salegent_turn_leases_total{outcome="acquired"}'
        previous = await self.metric("a", acquired)
        start = time.perf_counter()
        fresh = (await asyncio.wait_for(self.send("a", body(winner.json())), 8)).raise_for_status()
        latency = round(time.perf_counter() - start, 2)
        reclaimed = sum([await self.metric(n, 'salegent_turn_leases_total{outcome="reclaimed"}') for n in "ab"])
        require(fresh.json()["revision"] == 3 and await self.metric("a", acquired) > previous,
                "Redis 恢复后未重新获取租约")
        return dict(await self.delta(before, 2), late_status=late.status_code, recovered_revision=3,
                    reclaimed=int(reclaimed), recovery_request_seconds=latency)

    async def crash(self):
        """真实杀掉在途实例，不删租约。探测默认等待上限和自然过期后重新提交。"""
        session = await self.seed()
        before = await self.stats()
        request = body(session)
        await self.control(hold=True)
        task = asyncio.create_task(self.send("a", request))
        await self.wait_blocked()
        key = "salegent:turn:v1:" + sha256(session["continuation"].encode()).hexdigest()
        ttl = int(self.compose("exec", "-T", "redis", "redis-cli", "PTTL", key))
        require(ttl > 45000, f"故障注入前 A 没有足够长的租约 {ttl}")
        start = time.perf_counter()
        self.compose("kill", "-s", "SIGKILL", "agent-a")
        await self.control()
        failed = await task
        require(failed.status_code == 502, f"预期在途 HTTP 请求中断，实际 {failed.status_code}")
        fallback = 'salegent_turn_leases_total{outcome="fallback"}'
        initial = await self.metric("b", fallback)
        wait_error = 'salegent_turn_leases_total{outcome="wait_error"}'
        previous_errors = await self.metric("b", wait_error)
        busy = await self.send("b", request)
        waited = round(time.perf_counter()-start, 2)
        fallback_count = await self.metric("b", fallback) - initial
        print("First retry", busy.status_code, "after", waited, "s, Redis fallbacks", fallback_count, flush=True)
        require(busy.status_code == 503 and "Retry-After" in busy.headers and waited >= 45,
                f"等待租约期间返回 {busy.status_code}，耗时 {waited} 秒，Redis 降级 {fallback_count} 次")
        recovered = (await self.send("", request)).raise_for_status()
        elapsed = round(time.perf_counter()-start, 2)
        require(self.nodes[recovered.headers["x-lab-upstream"]] == "b"
                and recovered.json()["revision"] == 2, "未通过存活节点恢复")
        diff = await self.delta(before, 1)
        require(diff["calls"] == 2, "故障切换调用次数异常")
        errors = int(await self.metric("b", wait_error) - previous_errors)
        return dict(diff, interrupted=failed.status_code, busy=busy.status_code, wait_errors=errors,
                    initial_ttl_ms=ttl, first_retry_seconds=waited, recovery_seconds=elapsed, survivor="b")

    async def run(self):
        print("Starting", self.project, "redis =", self.enabled, flush=True)
        report = {}
        try:
            await self.start()
            session = await self.seed()
            check = body(session)
            ok = (await self.send("b", check)).raise_for_status()
            require(ok.json()["revision"] == 2, "A 到 B 无法续聊")
            require((await self.send("a", check, guest=secrets.token_urlsafe(24))).status_code == 409,
                    "另一位访客不应能接管会话")
            require((await self.send("a", dict(check, question="换一个问题"))).status_code == 409,
                    "同一编号不能复用到其他问题")
            for node in "ab":
                count = await self.metric(node, 'salegent_turn_leases_total{outcome="acquired"}')
                require(bool(count) == self.enabled, f"{node} 实际取租约情况与实验分组不符")
            report["cross_node_and_identity"] = "passed"
            cases = [("duplicate", self.compete, (True,)), ("different", self.compete, (False,))]
            if self.enabled:
                cases.extend([("single", self.benchmark, ("a",)), ("balanced", self.benchmark, ("",)),
                              ("expired", self.expiry, ()), ("redis_pause", self.redis_outage, ()),
                              ("kill_a", self.crash, ())])
            last_fallbacks = 0
            for name, func, args in cases:
                if self.enabled:
                    fallbacks = sum([await self.metric(n, 'salegent_turn_leases_total{outcome="fallback"}')
                                     for n in "ab"])
                    if fallbacks > last_fallbacks:
                        print("Redis fallback count", fallbacks, "waiting for cooldown", flush=True)
                        await asyncio.sleep(3.2)
                    last_fallbacks = fallbacks
                print("Running", name, flush=True)
                report[name] = await func(*args)
                print(name, report[name], flush=True)
            return report
        except Exception:
            logs = self.compose("logs", "--no-color", "agent-a", "agent-b", check=False)
            print("\n".join(row for row in logs.splitlines() if any(
                text in row for text in ["Error", "Exception", 'File "/srv/', '500 Internal', 'sqlite3.', '"outcome": "fallback"'] ))[-3500:])
            raise
        finally:
            if hasattr(self, "client"):
                await self.client.aclose()
            self.compose("down", "-v", "--timeout", "2")


async def main():
    report = {"pairs_per_case": PAIRS, "independent_concurrency": 8, "simulation_ms": 120,
              "collision_ms": 350, "backend": "local OpenAI-compatible fixture"}
    for enabled in (False, True):
        report["redis_on" if enabled else "redis_off"] = await Lab(enabled).run()
    output = ROOT / ".tools/agent-pair/results.json"
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
    print("PASS", output)


if __name__ == "__main__":
    asyncio.run(main())
