"""固定语料对照本地检索与独立 HTTP 服务，最后验证停机和原地址恢复。无需模型 API。"""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))


@contextmanager
def service():
    process = subprocess.Popen([ROOT / "scripts/knowledge"], cwd=ROOT, stdout=subprocess.DEVNULL)
    try:
        with httpx.Client(trust_env=False, timeout=1) as http:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("知识服务启动失败")
                try:
                    if http.get(os.environ["SALEGENT_KNOWLEDGE_URL"] + "/health").is_success:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(.1)
            else:
                raise RuntimeError("知识服务启动超时")
        yield
    finally:
        process.terminate()
        process.wait(timeout=10)


async def compare():
    from app.rag.consult import GuideRequest, mentioned, versions
    from app.rag.guide_groups import GroupedConsultation, Plan, Need

    async def search(question, args, online):
        turn = GroupedConsultation(question, [], include_supplements=online)
        packet = await turn.start(args if isinstance(args, Plan) else Plan.model_validate(args.model_dump()))
        return list(turn.offered), turn.offered, packet if isinstance(packet, dict) else packet.code

    total = hits = 0
    probe = None
    with service():
        for group in ("blind", "engine_cases", "challenge", "holdout"):
            cases = ROOT / "samples/software-guides-v1" / (group + ".json")
            for key, question, _ in json.loads(cases.read_text()):
                products, releases = mentioned(question), versions(question)
                if len(products) != 1 or len(releases) != 1:
                    continue
                args = GuideRequest(product=next(iter(products)), release=next(iter(releases)), query=question)
                expected = await search(question, args, False)
                actual = await search(question, args, True)
                if actual != expected or actual[2] == "guide_unavailable":
                    raise AssertionError(f"{group}/{key} 候选顺序、来源或证据包不匹配")
                total += 1
                if expected[0]:
                    hits += 1
                    probe = question, args, expected
        query = "Inventor 2026 处理器、内存和安装空间？"
        plan = Plan(product="Inventor", release="2026",
                    parts=[Need(quote=s, query=s) for s in ("处理器","内存","安装空间")])
        grouped = await search(query, plan, True)
        if grouped != await search(query, plan, False) or len(grouped[2]["tasks"]) != 3:
            raise AssertionError("分组检索候选或组号不匹配")
    if (total, hits) != (108, 102) or not probe:
        raise AssertionError(f"请复核固定语料覆盖范围，当前 {total} 条，有候选 {hits} 条")
    print(f"本地与 HTTP 一致 {total}/{total}，其中 {hits} 条有候选")
    question, args, expected = probe
    if (await search(question, args, True))[2] != "guide_unavailable":
        raise AssertionError("停机时出现非预期回退")
    with service():
        if await search(question, args, True) != expected:
            raise AssertionError("重启后检索未恢复")
    print("服务停机、同地址重启与新轮次检索恢复通过")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
        sock.close()
        os.environ.update(SALEGENT_GUIDE_DB=str(Path(tmp) / "isolated.sqlite3"),
                          SALEGENT_KNOWLEDGE_PORT=port,
                          SALEGENT_KNOWLEDGE_URL="http://127.0.0.1:" + port)
        asyncio.run(compare())
