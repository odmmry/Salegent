"""独立处理知识入库任务。没有可用的本地编码器时保留失败原因，不把不完整索引交给审核。"""
from hashlib import sha256
import logging
import time

from app.rag.retrieval import encoder, signature
from app.knowledge.document import split, Draft
from app.knowledge.service_docs import service_blocks, index_text
from app.knowledge.store import Library

logger = logging.getLogger(__name__)


def process_one(library):
    task = library.claim()
    if not task:
        return False
    job, lease, draft = task
    try:
        draft.check()
        blocks = split(draft) if isinstance(draft, Draft) else service_blocks(draft)
        model = encoder()
        if model is None:
            raise ValueError("本地向量模型缺失，请准备模型并重启 Worker 后重试")
        chunks, texts = [], {}
        for heading, text in blocks:
            passage = index_text(draft, heading, text)
            if model.tokenizer.encode(passage).overflowing:
                raise ValueError("分段超出模型窗口，请缩短小节标题或拆分正文")
            key = signature() + ":" + sha256(passage.encode()).hexdigest()
            texts[key] = passage
            chunks.append((heading, text, key))
        cached = library.cached(texts)
        missing = [k for k in texts if k not in cached]
        vectors = {}
        for i in range(0, len(missing), 12):
            keys = missing[i:i+12]
            encoded = model.encode([texts[k] for k in keys])
            vectors.update({k: v.astype("<f4").tobytes() for k,v in zip(keys, encoded, strict=True)})
        library.finish(job, lease, chunks, vectors)
    except ValueError as exc:
        library.finish(job, lease, error=str(exc))
    except Exception:
        logger.exception("资料任务 %d 构建失败", job)
        library.finish(job, lease, error="索引构建失败，请检查 Worker 日志并重试")
    return True


if __name__ == "__main__":
    library = Library()
    while True:
        if not process_one(library):
            time.sleep(1)
