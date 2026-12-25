"""只检查脚本建立的本地独立容器环境。默认不写交易，--restart 会短暂重建 Agent 容器。"""
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
import httpx

ROOT=Path(__file__).resolve().parents[2]
os.chdir(ROOT)
URL="http://127.0.0.1:"+str(int(os.getenv("SALEGENT_WEB_PORT","15173")))
env=dict(line.split("=",1) for line in Path(".tools/stack/local.env").read_text().splitlines())
with httpx.Client(base_url=URL,timeout=52,trust_env=False) as browser:
    assert "html" in browser.get("/").raise_for_status().headers["content-type"]
    assert browser.get("/api/user/product/candidates").raise_for_status().json()["data"]["groups"]
    assert browser.get("/api/admin/knowledge/research").status_code==401
    login=browser.post("/api/admin/employees/login",headers={"X-Staff-Client":"web"},
                       json=dict(username="admin",password=os.getenv("SALEGENT_TEST_STAFF_PASS") or env["ADMIN_INITIAL"],remember=False))
    login.raise_for_status()
    headers={"X-Staff-Session":login.json()["data"]["token"]}
    try:
        records=browser.get("/api/admin/knowledge/research",headers=headers).raise_for_status().json()
        assert {r["topic"] for r in records}=={"battery","vendor","cyberpunk","pharaoh","course"}
        assert browser.get("/api/admin/knowledge",headers=headers).raise_for_status().json()["jobs"] is not None
    finally:
        browser.post("/api/admin/employees/logout",headers=headers,json={}).raise_for_status()
    print("PASS 商城目录、身份隔离、员工鉴权、资料管理")
    chat="/api/user/agent/chat"
    req=dict(question="预算8000元推荐一款笔记本",client_request_id=uuid4().hex)
    answer=browser.post(chat,json=req).raise_for_status().json()
    assert len(answer["products"])==1 and "catalog" in answer["tools"],answer.get("stop_reason")
    print("PASS 容器内模型选品、查价与商品卡")
    if "--restart" in sys.argv:
        subprocess.run(["scripts/stack","up","-d","--no-deps","--force-recreate","agent"],check=True)
    body=dict(continuation=answer["continuation"])
    for _ in range(30):
        history=browser.post("/api/user/agent/history",json=body)
        if history.status_code not in (502,503,504):
            break
        time.sleep(1)
    assert history.raise_for_status().json()["turns"][-1]["answer"]==answer["answer"]
    with httpx.Client(base_url=URL,trust_env=False) as other:
        assert other.post("/api/user/agent/history",json=body).status_code==409
    print("PASS 同身份会话恢复、跨游客拒绝")
    data=browser.post(chat,json=dict(body,question="Revit 2026 的最低内存要求是多少？",client_request_id=uuid4().hex)).raise_for_status().json()
    assert data["evidence"] and "cite_guide" in data["tools"],data.get("stop_reason")
    print("PASS 跨服务检索和厂商引用")
