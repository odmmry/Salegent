"""只让本轮查询看到同一次读取中的已审核、未失效资料。版本更替不修改运行中请求的候选。"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
import json
import logging
import sqlite3

from app.knowledge.store import location, connection
from app.rag.retrieval import terms

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Supplement:
    docs: dict
    topics: dict
    platforms: dict
    counts: dict
    vectors: dict
    jobs: tuple


def snapshot(product, release, platform, *, strict=False):
    path = location()
    if not path.exists():
        return None
    try:
        with connection(path) as db:
            rows = db.execute("""SELECT j.id,j.draft,c.*,v.embedding
                   FROM heads h JOIN jobs j ON j.id=h.active JOIN chunks c ON c.job=j.id
                   JOIN vectors v ON v.hash=c.hash
                   WHERE j.status='published' AND lower(json_extract(j.draft,'$.product'))=?
                   AND lower(json_extract(j.draft,'$.release'))=?
                   AND json_extract(j.draft,'$.platform') IN ('all',?)
                   AND json_extract(j.draft,'$.expires')>?
                   ORDER BY j.id,c.position""", (product,release,platform,date.today().isoformat())).fetchall()
    except sqlite3.Error:
        if strict:
            raise
        logger.exception("补充资料暂不可用，保留内置检索")
        return None
    if not rows:
        return None
    docs, topics, platforms, counts, vectors = {}, {}, {}, {}, {}
    for row in rows:
        meta = json.loads(row["draft"])
        key = f"kb_{row['id']}_{row['position']}"
        doc = {k:meta[k] for k in ("product","release","title","url","reviewed")}
        doc.update(heading=row["heading"], text=row["body"])
        if "page" in row.keys() and row["page"] is not None:
            doc["page"] = row["page"]
            doc["url"] = doc["url"].split("#", 1)[0] + f"#page={row['page']}"
        docs[key] = doc
        topics[key] = frozenset([meta["topic"]])
        platforms[key] = meta["platform"]
        counts[key] = Counter(terms(" ".join(doc[field] for field in ("product","release","heading","text"))))
        vectors[key] = (row["hash"], row["embedding"])
    return Supplement(docs, topics, platforms, counts, vectors, tuple(dict.fromkeys(r["id"] for r in rows)))
