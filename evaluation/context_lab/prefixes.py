"""离线候选库实验。生成阶段只读取原文，不接触评测问题，模型地址固定在本机。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request
import json
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/data"))
import knowledge_candidates as kc

OUT = ROOT / "docs/experiments/context-v1"
MODEL = "Qwen3-1.7B-Q4_K_M.gguf"
LOCAL = "http://127.0.0.1:18878"
PROMPT = """为检索写一句简短的中文定位说明，说明本段属于什么对象，涉及哪个具体主题。保留原文中区分产品的型号、平台、版本和适用条件。只使用本段及其标题适用的信息，不引入相邻段落的条件，不复述答案，不新增建议。仅输出一句说明，最多50字。
标题：{title}
文档：
{body}
本段标题：{heading}
本段：{value}"""


def include(key, row):
    """固定相近产品作为干扰项，保留所选文档的所有片段。"""
    if row['kind'] != 'table' or row['category'] == 'ide':
        return True
    if key.startswith(('soft-apple-', 'a12155', 'a11773')):
        return True
    if row['category'] == 'blender':
        return any(x in row['title'] for x in ('3060', '4060', '4070', '4080'))
    return any(x in row['title'] for x in ('黑神话', '赛博朋克', '艾尔登', '大镖客', '博德之门',
                                           '古墓丽影', '星露谷', 'OBS Studio', 'Blender'))


def corpus():
    rows, texts, parts = kc.read()
    selected = {k:r for k,r in rows.items() if include(k,r)}
    return selected, texts, {i:p for i,p in parts.items() if p[0] in selected}


def prompts(rows, parts):
    for pid,(key,heading,value) in parts.items():
        row = rows[key]
        yield pid, PROMPT.format(title=row['title'], body=row['body'], heading=heading, value=value)


def digest(s):
    return sha256(s.encode()).hexdigest()


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("本机服务不应重定向")


def call(path, data=None):
    op = build_opener(ProxyHandler({}), LocalOnly())
    req = Request(LOCAL+path, data=json.dumps(data).encode() if data else None,
                  headers={'Content-Type':'application/json'})
    with op.open(req, timeout=180) as response:
        return json.load(response)


def generate(item):
    pid, prompt = item
    data = call('/v1/chat/completions', dict(model=MODEL, messages=[dict(role='user',content=prompt)],
                temperature=0, seed=42, max_tokens=88, stream=False, cache_prompt=True,
                chat_template_kwargs={'enable_thinking':False}))
    choice = data['choices'][0]
    prefix = choice['message']['content'].strip()
    if choice['finish_reason']=='length':
        # 不把截断的句子写入索引。这条仍保留在评测中，生成成本照计。
        prefix = ''
    elif not prefix or choice['finish_reason']!='stop':
        raise ValueError((pid,choice))
    return dict(id=pid, prompt_sha256=digest(prompt), prefix=prefix,
                input=data['usage']['prompt_tokens'], output=data['usage']['completion_tokens'])


def main():
    rows, _, parts = corpus()
    print(len(rows),len(parts),flush=True)
    if MODEL not in str(call('/v1/models')):
        raise RuntimeError("请先按说明启动指定模型")
    OUT.mkdir(parents=True,exist_ok=True)
    path = OUT/'prefixes.jsonl'
    jobs = dict(prompts(rows,parts))
    if path.exists():
        for line in path.read_text().splitlines():
            row = json.loads(line)
            if digest(jobs.pop(row['id'])) != row['prompt_sha256']:
                raise ValueError('缓存与语料不符')
    start = perf_counter()
    with path.open('a') as f, ThreadPoolExecutor(max_workers=8) as pool:
        for n, result in enumerate(pool.map(generate,jobs.items()),1):
            print(json.dumps(result,ensure_ascii=False),file=f,flush=True)
            if n%50==0 or n==1 or n==len(jobs):
                print(n,round(perf_counter()-start,2),flush=True)


if __name__=='__main__':
    main()
