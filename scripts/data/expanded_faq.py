"""在本机知识库处理商品 FAQ。预演与日常库使用相同的分块、BGE 编码和预览校验。"""

import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "samples/catalog-v2"
sys.path.insert(0, str(ROOT / "agent"))
from app.knowledge import service_docs
from app.knowledge.store import Library
from app.knowledge.worker import process_one


def documents():
    sources = {p["id"]: p for p in map(json.loads, (DATA / "products.jsonl").read_text().splitlines())}
    for q in map(json.loads, (DATA / "faq.jsonl").read_text().splitlines()):
        source = sources.pop(q["id"])
        reviewed = source["snapshot"]
        if source["name"] not in q["body"] or source["name"] not in q["title"]:
            raise ValueError(q["id"])
        doc = service_docs.ServiceDraft(
            kind="faq",
            key="catalog-" + bytes.fromhex(q["id"][3:]).hex("x"),
            topic="product",
            title=q["title"],
            body=q["body"],
            reviewed=reviewed,
            expires=str(date.fromisoformat(reviewed) + timedelta(days=180)),
        )
        doc.check()
        yield doc
    if sources:
        raise ValueError("缺少商品问答")


def install(library, docs, isolated):
    # 日常库由现有 Worker 认领，避免运行脚本时误处理管理员自己的待审稿。
    used = library.overview()["revisions"]
    jobs = {}
    for doc in docs:
        if used.get(doc.slot, 0):
            continue
        jobs[library.submit(doc, 0, 0)] = doc
    if isolated:
        while process_one(library):
            pass
    deadline = time.monotonic() + 180
    while jobs:
        overview = library.overview()
        for row in overview["jobs"]:
            jid = row["id"]
            if jid not in jobs:
                continue
            if row["status"] in ("failed", "rejected"):
                raise RuntimeError((row["slot"], row["error"]))
            if row["status"] != "ready":
                continue
            preview = library.preview(jid)
            doc = jobs[jid]
            if len(preview) != 1 or (preview[0]["heading"], preview[0]["body"]) != (doc.title, doc.body):
                raise ValueError(doc.key)
            library.decide(jid, "publish", 0, 0)
            del jobs[jid]
        if jobs and time.monotonic() > deadline:
            raise TimeoutError("请启动本机知识 Worker，再次执行可恢复未完成的本批任务")
        if jobs:
            time.sleep(1)


def validate(docs):
    by_id = {p["id"]: p for p in map(json.loads, (DATA / "products.jsonl").read_text().splitlines())}
    products = [by_id[q["id"]] for q in map(json.loads, (DATA / "faq.jsonl").read_text().splitlines())]
    success = True
    for mode in ("原标题", "按机型提问"):
        ranks = []
        for doc, product in zip(docs, products, strict=True):
            query = doc.title
            if mode == "按机型提问":
                query = product["name"] + (
                    " 能用多久" if product["category"] == "smart_watch" else " 多重"
                )
            hits = service_docs.find(query, public=True, kind="faq", topic="product")
            ranks.append(next((i for i, hit in enumerate(hits, 1) if hit["text"] == doc.body), None))
        print(mode, "Top 1", ranks.count(1), "Top 3", len(ranks) - ranks.count(None), "/", len(ranks))
        for doc, rank in zip(docs, ranks):
            if not rank:
                success = False
                print("未命中", doc.title)
    return success


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compare", action="store_true", help="在两个临时库对比原文和大小写归一化检索")
    mode.add_argument("--apply", action="store_true", help="在默认本机知识库新增 FAQ，保留已有版本")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        docs = list(documents())
        if args.compare:
            print("保留原大小写")
            os.environ["SALEGENT_GUIDE_DB"] = str(Path(tmp) / "baseline.sqlite3")
            with patch.object(service_docs, "normalize_model_text", lambda text: text):
                install(Library(), docs, True)
                validate(docs)
            print("索引与查询统一小写")
        os.environ["SALEGENT_GUIDE_DB"] = str(
            ROOT / ".tools/knowledge/guides.sqlite3" if args.apply else Path(tmp) / "check.sqlite3"
        )
        install(Library(), docs, not args.apply)
        if not validate(docs):
            raise SystemExit("有商品未进入前 3 条，请核对上面的未命中记录。")
