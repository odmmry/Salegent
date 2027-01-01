"""通过本地演示商城的标准接口加载可穿戴设备样本。默认仅本地校验，不覆盖已存在的业务数据。"""
import argparse
import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "samples/wearables-v1"
sys.path.insert(0, str(ROOT / "agent"))
from app.knowledge.service_docs import ServiceDraft
from app.shopping.attributes import AttributeFilter

BASE = "https://consumer.huawei.com/content/dam/huawei-cbg-site/cn/mkt/pdp/wearables"
CATALOG = json.loads((DATA / "catalog.json").read_text())
TYPE = CATALOG["type"]


def drafts():
    slugs = {m["slug"] for m in CATALOG["models"]}
    for row in json.loads((DATA / "faq.json").read_text()):
        if not row["models"] or not set(row["models"]) <= slugs:
            raise ValueError("缺少产品依据")
        draft = ServiceDraft(key=row["key"], kind="faq", topic="product", title=row["title"],
                             body=row["body"], reviewed="2026-12-22", expires="2027-06-22")
        draft.check()
        yield draft


def validate():
    fields = {f["key"] for f in TYPE["fields"]}
    ids = set()
    for m in CATALOG["models"]:
        for v in m["variants"]:
            values = m["common"] | v["attributes"]
            if set(values)!=fields or v["skuId"] in ids or not values["wrist_min_mm"]<=values["wrist_max_mm"]:
                raise ValueError(v["skuId"])
            ids.add(v["skuId"])
    print(f"{len(CATALOG['models'])} 款，{len(ids)} 个配置，{len(list(drafts()))} 份 FAQ")


def images():
    """仅下载已核对的官方商品图，摘要变化时停止，避免把错误图片导入商城。"""
    folder = ROOT / ".tools/watch"
    folder.mkdir(parents=True,exist_ok=True)
    hashes = json.loads((DATA/"images.json").read_text())
    files = {}
    for m in CATALOG["models"]:
        for v in m["variants"]:
            file = folder / (v["skuId"] + ".png")
            if not file.exists():
                r = httpx.get(f"{BASE}/{m['slug']}/{v['image']}",timeout=20)
                file.write_bytes(r.raise_for_status().content)
            data = file.read_bytes()
            if sha256(data).hexdigest()!=hashes[v["skuId"]] or len(data)>2097152:
                raise ValueError(f"请重新核对图片 {file.name}")
            files[v["skuId"]] = data
    return files


def api(c, method, path, **kwargs):
    res = c.request(method,"/api/admin/"+path,**kwargs)
    res.raise_for_status()
    body = res.json()
    if path.startswith("knowledge"):
        return body
    if body["code"]!=1:
        raise ValueError(body.get("msg"))
    return body["data"]


def add_products(c, photos):
    catalog = api(c,"GET","listing/catalog")
    types = {row["id"]:row for row in catalog["categories"]}
    if TYPE["id"] not in types:
        api(c,"POST","product/types",json=TYPE)
    else:
        fields = catalog["templates"][types[TYPE["id"]]["template"]]["fields"]
        if len(fields)!=len(TYPE["fields"]) or any(
                any(f[k]!=v for k,v in definition.items()) for f,definition in zip(fields,TYPE["fields"])):
            raise ValueError("已有同名品类且定义不同，已停止")
    existing = {g["model"]["id"]:g for g in catalog["groups"]}
    for m in CATALOG["models"]:
        spu = m["spuId"]
        if spu in existing:
            if existing[spu]["model"]["category"]!=TYPE["id"] or existing[spu]["model"]["name"]!=m["name"]:
                raise ValueError(f"编号冲突 {spu}")
            print(spu,"已存在，保留上架状态和报价")
            continue
        form = dict(spuId=spu,name=m["name"],brand="华为",category=TYPE["id"],images=[],variants=[])
        files = []
        for i,v in enumerate(m["variants"]):
            form["images"].append(f"upload:{i}")
            files.append(("files",(v["skuId"]+".png",photos[v["skuId"]],"image/png")))
            form["variants"].append(dict(skuId=v["skuId"],stock=v["stock"],price=v["price"],shipping="0",
                                        attributes=m["common"] | v["attributes"]))
        files.append(("product",("product.json",json.dumps(form),"application/json")))
        api(c,"POST","product",files=files)
        api(c,"PUT",f"listing/SPU/{spu}",json=dict(status=1,version=1))
        print(spu,"已导入")


def add_faq(c):
    """仅核对并发布本次提交的样本初稿，保留人工撤回、编辑和既有版本。"""
    jobs = api(c,"GET","knowledge")["jobs"]
    used = {j["slot"] for j in jobs}
    pending = {}
    for doc in drafts():
        if doc.slot in used:
            continue
        result = api(c,"POST","knowledge",json=dict(draft=doc.model_dump(),revision=0))
        pending[result["id"]] = doc
    deadline = time.monotonic()+90
    while pending:
        if time.monotonic()>deadline:
            raise TimeoutError("构建未完成，请在商家工作台核对剩余任务")
        for job in api(c,"GET","knowledge")["jobs"]:
            key = job["id"]
            if key not in pending:
                continue
            if job["status"] in ("queued","building"):
                continue
            doc = pending[key]
            if job["status"]!="ready" or job["revision"]!=0 or job["slot"]!=doc.slot:
                raise ValueError(f"{doc.key} 构建或版本异常")
            preview = api(c,"GET",f"knowledge/{key}/preview")
            if len(preview)!=1 or preview[0]["body"]!=doc.body or preview[0]["heading"]!=doc.title:
                raise ValueError(f"{doc.key} 预览不一致")
            api(c,"POST",f"knowledge/{key}",json=dict(action="publish",revision=0))
            print(doc.key,"已核对")
            del pending[key]
        if pending:
            time.sleep(1)


def check_filters(c):
    # 原始期望集只描述这 6 个 SKU。其他手表由各自的数据集独立验收。
    sample = {v["skuId"] for m in CATALOG["models"] for v in m["variants"]}
    tests = json.loads((DATA/"checks.json").read_text())
    for test in tests:
        filters = [AttributeFilter(field=f,operator=op,value=v).model_dump() for f,op,v in test["filters"]]
        r = c.post("/api/user/product/search",json=dict(category=TYPE["id"],filters=filters))
        groups = r.raise_for_status().json()["data"]["groups"]
        actual = {v["skuId"] for g in groups for v in g["variants"]}
        if actual & sample != set(test["expect"]):
            raise AssertionError((test["query"],actual))
    print(len(tests),"组结构化查询通过（原始手表样本）")


def check(c):
    check_filters(c)
    for doc in drafts():
        found = api(c,"POST","knowledge/lookup",json=dict(query=doc.title,kind="faq"))
        if not any(r["text"]==doc.body for r in found[:3]):
            raise AssertionError(doc.key)
    print("样本 FAQ 标题回查通过")
    expected = {doc.key: doc.body for doc in drafts()}
    queries = json.loads((DATA/"retrieval.json").read_text())
    ranks = []
    for query, key in queries:
        found = api(c,"POST","knowledge/lookup",json=dict(query=query,kind="faq"))
        rank = next((i for i,r in enumerate(found[:3],1) if r["text"]==expected[key]), None)
        if rank is None:
            raise AssertionError((query,key,"未进入前三"))
        ranks.append(rank)
    print(f"FAQ 改写问题命中 Top 1 {ranks.count(1)}/{len(queries)}，Top 3 {len(ranks)}/{len(queries)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port",type=int,choices=(5173,15173),default=5173)
    parser.add_argument("--apply",action="store_true",help="在本地教学商城新增样本并发布配套 FAQ")
    parser.add_argument("--check",action="store_true",help="对已加载的样本运行查询")
    args = parser.parse_args()
    validate()
    if not (args.apply or args.check):
        return
    photos = images() if args.apply else {}
    if args.port==15173:
        path = ROOT/".tools/stack/local.env"
        password = dict(line.split("=",1) for line in path.read_text().splitlines())["ADMIN_INITIAL"]
    else:
        password = os.getenv("SALEGENT_TEST_STAFF_PASS") or getpass.getpass("本机演示库管理员密码 ")
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}",trust_env=False,timeout=20) as c:
        session = api(c,"POST","employees/login",headers={"X-Staff-Client":"web"},
                      json=dict(username="admin",password=password,remember=False))
        c.headers["X-Staff-Session"] = session["token"]
        if args.apply:
            add_products(c,photos)
            add_faq(c)
        if args.check:
            check(c)


if __name__=="__main__":
    main()
