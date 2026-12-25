"""小规模厂商资料库。按产品和版本限定范围，分别计算关键词与语义排名。"""
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import logging
import math
import re
from threading import Lock

from app.rag.guide_index import ROOT, GUIDES as GUIDES, DOCS, PLATFORMS

MODEL = ROOT / ".tools/models/bge-small-zh-v1.5"
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def signature():
    # 权重、分词器或编码方式变化时，旧向量不再参与复用。
    digest = sha256(b"cls-normalized-256-v1")
    for name in ("model_quantized.onnx", "tokenizer.json"):
        with (MODEL/name).open("rb") as f:
            for block in iter(lambda: f.read(1024*1024), b""):
                digest.update(block)
    return digest.hexdigest()


def terms(text):
    """英文型号保留整词，中文按相邻双字切分，不需要联网词典。"""
    for word in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?|[一-鿿]+", text.casefold()):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            yield from (word[i:i+2] for i in range(len(word)-1))


TEXTS = {key: " ".join(d[k] for k in ("product", "release", "heading", "text")) for key, d in DOCS.items()}
COUNTS = {k: Counter(terms(text)) for k, text in TEXTS.items()}


@lru_cache(maxsize=128)
def corpus_stats(keys):
    """按可见段落缓存词频统计，避免新增另一款软件改变原有产品内的关键词权重。"""
    return _stats(keys, COUNTS)


def _stats(keys, counts):
    frequency = Counter(term for key in keys for term in counts[key])
    avg_len = sum(sum(counts[k].values()) for k in keys) / len(keys)
    return frequency, avg_len


def lexical(query, candidates, supplement=None):
    """BM25 只在已经限定的范围内计算。没有匹配词的段落不参与关键词投票。"""
    if not candidates:
        return []
    corpus = COUNTS if not supplement else {**COUNTS, **supplement.counts}
    df, avg_len = _stats(candidates, corpus) if supplement else corpus_stats(tuple(candidates))
    scores = {}
    tokens = set(terms(query))
    for key in candidates:
        counts = corpus[key]
        length = 1.2 * (0.25 + 0.75 * sum(counts.values()) / avg_len)
        score = sum(math.log(1 + (len(candidates) - df[t] + .5) / (df[t] + .5))
                    * counts[t] * 2.2 / (counts[t] + length) for t in sorted(tokens.intersection(counts)))
        if score:
            scores[key] = score
    return sorted(scores, key=scores.get, reverse=True)


class LocalEncoder:
    """仅加载已准备的本地权重。文档向量常驻内存，用户查询向量用后释放。"""
    def __init__(self, directory):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(directory / "model_quantized.onnx"), options,
                                            providers=["CPUExecutionProvider"])
        self.index = dict(zip(TEXTS, self.encode(list(TEXTS.values()))))

    def encode(self, texts):
        import numpy as np
        batch = self.tokenizer.encode_batch(texts)
        inputs = {k: np.asarray([getattr(item, attr) for item in batch], dtype=np.int64)
                  for k, attr in (("input_ids","ids"), ("attention_mask","attention_mask"), ("token_type_ids","type_ids"))}
        vectors = self.session.run(["last_hidden_state"], inputs)[0][:, 0]
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)

    def rank(self, query, candidates, supplement=None):
        index = self.index
        if supplement:
            import numpy as np
            index = self.index.copy()
            for key, (digest, raw) in supplement.vectors.items():
                if not digest.startswith(signature() + ":"):
                    raise ValueError("索引与模型版本不一致")
                index[key] = np.frombuffer(raw, dtype="<f4")
        vector = self.encode([query])[0]
        return sorted(candidates, key=lambda k: float(index[k] @ vector), reverse=True)


_init = Lock()


@lru_cache(maxsize=1)
def encoder():
    if not all((MODEL / f).is_file() for f in ("model_quantized.onnx", "tokenizer.json")):
        return None
    try:
        return LocalEncoder(MODEL)
    except Exception as exc:
        logger.warning("语义索引不可用，保留关键词检索 %s", type(exc).__name__)
        return None


def visible_keys(product, release, platform, supplement):
    """可见范围与查询词、向量引擎状态无关，供版本计算和召回共用。"""
    candidates = [k for k,d in DOCS.items()
                  if (not product or d["product"].casefold() == product.casefold())
                  and (not release or d["release"].casefold() == release.casefold())
                  and (platform is None or PLATFORMS[k] in {"all", platform})]
    if supplement:
        candidates.extend(supplement.docs)
    return candidates


def rankings(query, product=None, release=None, *, platform=None, supplement=None):
    """返回各路排名便于离线对照。RRF 融合名次，避免拿余弦相似度与 BM25 原始分直接相加。"""
    candidates = visible_keys(product, release, platform, supplement)
    return rank_candidates(query, candidates, supplement)


def rank_candidates(query, candidates, supplement=None):
    """仅对调用方完成权限和版本过滤的候选做双路检索。"""
    sparse = lexical(query, candidates, supplement)
    dense = []
    if candidates:
        with _init:
            model = encoder()
        if model:
            try:
                dense = model.rank(query, candidates, supplement) if supplement else model.rank(query, candidates)
            except Exception as exc:
                logger.warning("查询向量不可用，保留关键词检索 %s", type(exc).__name__)
    return dict(bm25=sparse, dense=dense, hybrid=fuse(sparse, dense))


def fuse(*orders):
    """线上双路融合与离线多查询复用同一公式。并列项保留首次出现的顺序。"""
    scores = Counter()
    for ranking in orders:
        scores.update({key: 1 / (60 + rank) for rank, key in enumerate(ranking, 1)})
    return sorted(scores, key=scores.get, reverse=True)
