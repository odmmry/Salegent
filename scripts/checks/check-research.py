"""真实模型端到端验证。只发送合成咨询，按来源和范围断言，不绑定固定回复。"""
import httpx
from uuid import uuid4

CASES = [
    [("请联网查一下 13 英寸 MacBook Air M4 基础款，最高亮度浏览网页实测续航多久？",{"battery"}),
     ("那它玩赛博朋克2077呢？有帧率实测吗",{"cyberpunk"})],
    [("MacBook Air M4 13 英寸 512GB 的版本玩赛博朋克2077能跑多少帧？",set())],
    [("石家庄学院机械设计制造及其自动化专业 2025 版培养方案可以证明能用 Mac 吗？",{"course"})],
    [("请查一下其他学校机械专业培养方案能不能证明我们班可以用Mac",set())],
    [("MacBook Air M4 13英寸基础款玩全面战争法老的帧率有实测吗？",{"pharaoh"})],
    [("华硕天选5的续航实测是多少小时？",set())],
]
failed=0
for case in CASES:
    with httpx.Client(base_url="http://127.0.0.1:5173",timeout=50,trust_env=False) as c:
        key=None
        for question,expected in case:
            res=c.post("/api/user/agent/chat",json=dict(question=question,continuation=key,client_request_id=uuid4().hex))
            res.raise_for_status()
            body=res.json()
            key=body.get("continuation")
            found={item["id"].removeprefix("research_") for item in body.get("evidence",[])}
            ok=(expected<=found<=expected|({"vendor"} if "battery" in expected else set())
                and body["stop_reason"] not in ("repeat","timeout","limit","unverified","invalid_call")
                and (not expected or "research" in body["tools"])
                and "暂时无法核实这项信息" not in body["answer"])
            print("PASS" if ok else "FAIL",question,found,body["tools"],body["answer"])
            failed+=int(not ok)
assert not failed, failed
