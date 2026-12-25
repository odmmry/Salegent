"""有界的公开资料核对。网页只用于提取登记字段，绝不进入提示词。事实变动后停用旧值，等待管理员复核。"""
import asyncio
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import re
from time import time
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import ConfigDict, BaseModel

from app.knowledge.api import staff
from app.knowledge.store import connection, location

router = APIRouter()
NB = "https://www.notebookcheck.net/The-passively-cooled-M4-SoC-makes-the-competition-look-old-Apple-MacBook-Air-13-M4-base-model-review.1002534.0.html"
SCHOOL = "https://jdxy.sjzc.edu.cn/columns/7b1cd4bc-2f8d-45a1-9fa9-c983454da700/202507/30/9072d72d-b131-4052-80bf-517946cf2c2f.html"
APPLE = "https://support.apple.com/zh-cn/122209"
SOURCES = {
    "battery": ("Notebookcheck · 网页续航", NB, "16:13/7:05"),
    "vendor": ("Apple · 标称续航", APPLE, "15/18"),
    "cyberpunk": ("Notebookcheck · 赛博朋克 2077", NB, "25.9/20.3/17/14.3"),
    "pharaoh": ("Notebookcheck · 全面战争 法老", NB, "53.2/46.3/40.7/28.7"),
    "course": ("石家庄学院 · 机械设计制造及其自动化专业 2025 版", SCHOOL, "5.1"),
}
BASE = "13 英寸 MacBook Air M4 基础款（8 核 GPU，16GB+256GB）"
STANDARD = "2026-12-21"
REVIEW_DAYS = 90
Topic = Literal["battery","vendor","cyberpunk","pharaoh","course"]


def describe(key, value):
    if key == "course":
        return ("石家庄学院该专业 2025 版培养方案第 5.1 项涉及工程建模、仿真和优化。"
                "仅凭这条无法确认当前班级指定的软件、版本或是否要求自备 Windows 电脑。")
    if key == "vendor":
        wifi, video = value.split("/")
        return f"Apple 标称 13 英寸 MacBook Air M4 无线上网最长 {wifi} 小时、流媒体视频最长 {video} 小时。测试条件不同，不能推算剪辑或游戏时长。"
    if key == "battery":
        dim, bright = value.split("/")
        return f"{BASE}在 Wi-Fi 浏览测试中，150 cd/m² 为 {dim}，最高亮度为 {bright}（时:分）。不代表高负载续航。"
    return (f"{BASE}在《{SOURCES[key][0].split(' · ')[1]}》历史测试中，1080p 低、中、高、极高画质依次为 "
            + "、".join(value.split("/")) + " FPS。测试版本和运行环境有限，不能保证新版本或其他配置的表现。")


class Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script","style","noscript","template","svg"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script","style","noscript","template","svg"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def extract(key, html):
    parser = Visible()
    parser.feed(html)
    text = " ".join(" ".join(parser.parts).split())
    if key == "course":
        if "机械设计制造及其自动化专业人才培养方案（2025版）" in text and re.search(r"5\.1.{0,250}建模、仿真和优化", text):
            return "5.1"
        return None
    if not all(s in text for s in ("M4", "MacBook Air", "13")):
        return None
    if key == "vendor":
        if re.search(r"15\s*小时.{0,10}无线上网",text) and re.search(r"18\s*小时.{0,10}流媒体",text):
            return "15/18"
        return None
    if "8-core GPU" not in text or "256 GB" not in text:
        return None
    if key == "battery":
        matches = re.findall(r"WiFi Websurfing (\d{1,2})h ([0-5]\d)min WiFi Websurfing max\. Brightness (\d{1,2})h ([0-5]\d)min", text)
        if len(matches) == 1:
            a,b,c,d = matches[0]
            return f"{a}:{b}/{c}:{d}"
        return None
    game = "Cyberpunk 2077" if key == "cyberpunk" else "Total War Pharaoh"
    matches = re.findall(game + r" \(2023\)" + r" (\d{1,3}(?:\.\d{1,2})?)" * 4 + r"(?= [A-Za-z])", text)
    return "/".join(matches[0]) if len(matches) == 1 else None


async def fetch(url):
    if url not in {s[1] for s in SOURCES.values()}:
        raise ValueError("unregistered")
    async with httpx.AsyncClient(trust_env=False, timeout=5, follow_redirects=False) as client:
        async with client.stream("GET", url, headers={"Accept":"text/html"}) as res:
            res.raise_for_status()
            if "text/html" not in res.headers.get("content-type",""):
                raise ValueError("unexpected content")
            raw = bytearray()
            async for chunk in res.aiter_bytes(32768):
                raw.extend(chunk)
                if len(raw) > 2_500_000:
                    raise ValueError("size limit")
            return raw.decode("utf-8")


def database():
    path = location().with_suffix(".research.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    with connection(path, True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS evidence(
            topic TEXT PRIMARY KEY, value TEXT, active INTEGER, checked TEXT,
            candidate TEXT, state TEXT, fetched INTEGER, digest TEXT, revision INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS decisions(
            topic TEXT, revision INTEGER, value TEXT, action TEXT, actor INTEGER, at INTEGER, digest TEXT)""")
        for key, (_, _, value) in SOURCES.items():
            db.execute("INSERT OR IGNORE INTO evidence VALUES (?,?,1,?,NULL,'seed',0,'',0)", (key,value,STANDARD))
    return path


def snapshot(key):
    title, url, _ = SOURCES[key]
    with connection(database()) as db:
        row = dict(db.execute("SELECT * FROM evidence WHERE topic=?", (key,)).fetchone())
    row["expired"] = (date.today()-date.fromisoformat(row["checked"])).days >= REVIEW_DAYS
    return dict(row, title=title, url=url, text=describe(key,row["value"]),
                proposal=describe(key,row["candidate"]) if row["candidate"] else None)


async def refresh(key):
    # 先持久化短租约，再访问公网。所有会话共享冷却时间，旧网络响应不能覆盖新的审核。
    now = int(time())
    path = database()
    with connection(path, True) as db:
        if db.execute("UPDATE evidence SET fetched=? WHERE topic=? AND fetched<=?", (now,key,now-120)).rowcount == 0:
            return
        row = db.execute("SELECT * FROM evidence WHERE topic=?", (key,)).fetchone()
    try:
        html = await asyncio.wait_for(fetch(SOURCES[key][1]), 7)
        candidate = extract(key, html)
        digest = sha256(html.encode()).hexdigest()
        state = "pending" if candidate else "unmatched"
        if candidate == row["value"] and row["active"] and (date.today()-date.fromisoformat(row["checked"])).days < REVIEW_DAYS:
            state = "same"
    except (ValueError, httpx.HTTPError, TimeoutError):
        candidate, digest, state = None, "", "offline"
    with connection(path, True) as db:
        db.execute("""UPDATE evidence SET state=?,candidate=?,digest=?,revision=revision+1,
            active=CASE WHEN ? IN ('pending','unmatched') THEN 0 ELSE active END
            WHERE topic=? AND revision=? AND fetched=?""",
            (state,candidate if state=="pending" else None,digest,state,key,row["revision"],now))


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    topic: Topic
    online: bool = False


@router.post("/internal/v1/research")
async def research(req: Lookup):
    row = snapshot(req.topic)
    if (row["state"] != "pending" or time()-row["fetched"] > 86400) and (
            req.online or row["expired"] or time()-row["fetched"] >= 86400):
        await refresh(req.topic)
        row = snapshot(req.topic)
    fact = None
    if row["active"] and not row["expired"]:
        fact = dict(id="research_"+req.topic, url=row["url"], text=row["text"],
                    title=row["title"], reviewed=row["checked"], status="MEASURED" if row["url"]==NB else "DOCUMENTED")
    return {"fact":fact, "state":row["state"], "checked_online":row["state"]=="same"}


@router.get("/api/admin/knowledge/research")
def overview(person=Depends(staff)):
    return [snapshot(key) for key in SOURCES]


class Review(BaseModel):
    action: Literal["refresh","publish","reject","withdraw"]
    revision: int


@router.post("/api/admin/knowledge/research/{key}")
async def review(key: Topic, body: Review, person=Depends(staff)):
    action = body.action
    if action == "refresh":
        await refresh(key)
        return snapshot(key)
    if person["role"] != "ADMIN":
        raise HTTPException(403, "需管理员复核")
    with connection(database(), True) as db:
        row = db.execute("SELECT * FROM evidence WHERE topic=?", (key,)).fetchone()
        if (row["revision"] != body.revision or
                (action == "withdraw" and not row["active"]) or
                (action != "withdraw" and (not row["candidate"] or time()-row["fetched"] > 86400))):
            raise HTTPException(409, "版本已改变或候选过期，请重新核对")
        value = row["candidate"] if action=="publish" else row["value"]
        checked = date.today().isoformat() if action=="publish" else row["checked"]
        db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
                   (key,body.revision,row["candidate"] or value,action,person["id"],int(time()),row["digest"]))
        db.execute("""UPDATE evidence SET active=?,value=?,checked=?,candidate=NULL,state=?,
                   revision=revision+1 WHERE topic=?""", (action=="publish",value,checked,action,key))
    return snapshot(key)
