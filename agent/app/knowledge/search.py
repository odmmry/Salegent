"""知识服务持有唯一的在线检索实现。一次检索只读取一次已发布资料。"""
from hashlib import sha256
import json

from app.knowledge.contract import Passage, SearchRequest, SearchResult
from app.knowledge.snapshot import snapshot
from app.rag.guide_index import DOCS, PLATFORMS
from app.rag.guide_policy import Focus, TOPICS
from app.rag.retrieval import rankings, visible_keys


class RevisionChanged(Exception):
    """同一次咨询重查时，原来的证据集合已经变更。"""


def retrieve(request: SearchRequest, *, builtins_only=False) -> SearchResult:
    scope = request.product, request.release, request.platform
    extra = None if builtins_only else snapshot(*scope, strict=True)
    docs, platforms, topics = DOCS, PLATFORMS, TOPICS
    if extra:
        docs = {**docs, **extra.docs}
        platforms = {**platforms, **extra.platforms}
        topics = {**topics, **extra.topics}
    focus = Focus(frozenset(request.required), topics=topics)
    # 版本只取决于本范围可见的内容，不随改写、排序或其他产品发布而变化。
    content = [(k, docs[k], platforms[k], sorted(topics[k])) for k in sorted(visible_keys(*scope, extra))]
    revision = sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if request.revision and revision != request.revision:
        raise RevisionChanged
    ranks = rankings(request.query, request.product, request.release, platform=request.platform, supplement=extra)
    pool = ranks["hybrid"]
    chosen = focus.rerank(pool, limit=request.limit)

    def coverage(keys):
        return len(focus.required.intersection(set().union(*(topics[k] for k in keys))))

    passages = [Passage(id=k, platform=platforms[k], topics=sorted(topics[k]), **docs[k]) for k in chosen]
    return SearchResult(revision=revision, passages=passages, pool=len(pool),
                        mode="hybrid" if ranks["dense"] else "bm25" if chosen else "no_match",
                        supplements=len(extra.jobs) if extra else 0, coverage=coverage(chosen),
                        before_coverage=coverage(pool[:request.limit]), reordered=chosen != pool[:request.limit])
