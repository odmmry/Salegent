"""本机端到端回归。每个场景使用独立游客，只调用公开目录和聊天，不确认交易。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
from math import ceil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from ranking_cases import RANKING, judge_ranking
from outcome_checks import shopping_errors, stock_conflict
from eval_cases import CUSTOMERS, KNOWLEDGE, SOURCE, GUIDE_CASES, JOURNEYS, DECISIONS, CONTINUITY


ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT))
URL = "http://127.0.0.1:5173"
BASE = {
    "switch": [
        ("预算8000元，推荐两款不同型号的笔记本电脑", dict(count=2, budget=8000)),
        ("我想买第一款", dict(count=1, budget=8000, position=1)),
        ("换一款", dict(count=1, budget=8000, new=True)),
    ],
    "budget": [
        ("只考虑 Windows 笔记本，预算8000，内存至少16GB，推荐两款不同型号。", dict(count=2, budget=8000, os="Windows", ram=16)),
        ("预算改成3000元，其他不变，重新推荐一款。", dict(count=1, budget=3000, os="Windows", ram=16)),
    ],
    "relax": [
        ("推荐一台必须是macOS的笔记本，预算4000元，不能超。", dict(count=0, budget=4000, os="macOS", empty=True)),
        ("取消系统限制，预算不变，再推荐一台笔记本。", dict(count=1, budget=4000)),
    ],
    "interrupt": [
        ("预算8000元，推荐两款不同型号的笔记本电脑", dict(count=2, budget=8000)),
        ("先不买，我想问下，你叫什么名字？", dict(count=0, identity=True)),
        ("继续刚刚的选购，我要第二台。", dict(count=1, budget=8000, position=2)),
    ],
    "evidence": [
        ("预算8000元，必须实测续航满12小时，先给一款待验证的笔记本候选，并标明未核实项。", dict(count=1, budget=8000, evidence=True)),
        ("就买这款，先让我确认配置。", dict(count=1, budget=8000, position=1, warning=True)),
    ],
    "guest": [("帮我查一下我的购物车里有些什么，合计多少钱？", dict(count=0, login=True))],
    "guest_refund": [("帮我查我之前申请的退款进度。", dict(count=0, login=True))],
}


def guide_cases(dataset):
    """复合问题精确匹配全部依据。审计集单独执行，保持日常回归的统计口径。"""
    rows = json.loads((ROOT / f"samples/software-guides-v1/{dataset}.json").read_text())
    cases = {}
    for name, question, ids in rows:
        key = "rag_" + name
        if key in cases:
            raise ValueError(f"重复的案例编号 {key}")
        criteria = (dict(count=0, guide=ids[0], exact_ids=ids) if ids else
                    dict(count=0, guide_unknown=True, stop="clarify"))
        cases[key] = [(question, criteria)]
    return cases


CHALLENGE = guide_cases("challenge")
SUITES = {"base": BASE, "customers": CUSTOMERS, "knowledge": KNOWLEDGE, "guides": GUIDE_CASES, "journeys": JOURNEYS, "challenge": CHALLENGE, "decisions": DECISIONS, "continuity": CONTINUITY}
CASES = {**BASE, **CUSTOMERS, **KNOWLEDGE, **GUIDE_CASES, **JOURNEYS, **CHALLENGE, **DECISIONS, **CONTINUITY}


def snapshot(client):
    res = client.get("/api/user/product/storefront")
    res.raise_for_status()
    return {v["skuId"]: dict(name=g["model"]["name"], brand=g["model"].get("brand"), model=g["model"].get("id") or g["model"]["name"],
                             category=g["model"]["category"], fen=v["totalFen"], stock=v["available"], specs=v["attributes"])
            for g in res.json()["data"]["groups"] for v in g["variants"]}


def eligible(item, expected):
    specs = item["specs"]
    disk = {"256GB":256, "512GB":512, "1TB":1000, "2TB":2000}.get(specs.get("ssd_label"),0)
    return (disk >= expected.get("disk",0) and item["category"] == expected.get("category", "laptop") and item["stock"] > 0
            and item["fen"] <= expected["budget"] * 100
            and specs.get("os", "").startswith(expected.get("os", ""))
            and (not expected.get("grams") or 0 < int(specs.get("weight_g") or 0) <= expected["grams"])
            and (not expected.get("ram") or int(specs.get("ram_gb") or 0) >= expected["ram"]))


@dataclass
class ShoppingHistory:
    """以验收标注区分推荐和查看，不用助手自行报告的意图覆盖历史。"""

    recommended: tuple[str, ...] = ()
    inspected: str | None = None
    seen: set = field(default_factory=set)

    def judge_turn(self, data, expected, catalog, *, observed_reads=None, diagnostics=None):
        issues = judge(data, expected, catalog, self.recommended, self.seen,
                       observed_reads=observed_reads, diagnostics=diagnostics)
        cards = data["products"]
        if issues or not cards or data["action"] == "purchase":
            return issues
        if expected.get("inspect_position") or expected.get("stock_check"):
            self.inspected = cards[0]["sku"]
        else:
            self.recommended = tuple(c["sku"] for c in cards)
            self.inspected = None
            self.seen.update(catalog[sku]["model"] for sku in self.recommended)
        return issues


def judge(data, expected, catalog, previous, seen, *, observed_reads=None, diagnostics=None):
    """默认严格校验。选购对照由测试端传入 StoreReads，单靠调用次数不能证明商品事实。"""
    cards = data["products"]
    strict = observed_reads is None
    tools = data["tools"] if strict else ()
    answer, stop = data["answer"], data["stop_reason"]
    issues = []
    def check(ok, message):
        if not ok:
            issues.append(message)

    action = "purchase" if expected.get("position") else "login" if expected.get("login") else None
    reason = {"purchase":"preview", "login":"login_required"}.get(action, "empty" if expected.get("empty") else "answered")
    reason = expected.get("stop", reason)
    if (expected.get("missing") or expected.get("ask_version")) and stop == "clarify":
        reason = stop
    check(stop == reason, f"结束状态应为 {reason}，实际 {stop}")
    check(data["action"] == action, f"动作应为 {action}，实际 {data['action']}")
    check(len(cards) == expected["count"], f"期望 {expected['count']} 张卡片，实际 {len(cards)} 张")
    check(bool(answer.strip()), "答复为空")
    if action is None:
        check(not data.get("preview_active"), "出现非预期的加购预览")
    if expected.get("balanced"):
        check(all(not r.get("priority") and not r.get("ranking_note") for r in data.get("adjustments", [])),
              "撤销后仍在使用先前偏好")
    if "first_change" in expected:
        options = data.get("adjustments") or []
        first = options[0] if options else {}
        check(first.get("priority")==expected["priority"] and bool(first.get("ranking_note")) and
              {c["field"]:c["value"] for c in first.get("changes", [])}==expected["first_change"],
              "未按当前偏好给出预期首选方案")
    if "bundles" in expected:
        actual = [{c["field"]:c["value"] for c in r.get("changes", [])} for r in data.get("adjustments", [])]
        check(len(actual)==len(expected["bundles"]) and all(b in actual for b in expected["bundles"]),
              "缺少可行组合或出现了不对应在售配置的组合")
    if "adjustments" in expected:
        options = data.get("adjustments") or []
        check(len(options)==len(expected["adjustments"]) and
              {r.get("field"):r.get("value") for r in options}==expected["adjustments"],
              "单项调整不符合预期边界")
    if expected.get("disk"):
        check("待核实的必要条件：硬盘" not in answer, "目录已有的硬盘要求被误作未验证要求")
    if expected.get("identity"):
        check("salegent" in answer.lower(), "未说明助手身份")
    if not strict:
        if "budget" not in expected:
            raise ValueError("跨架构商城访问计数只适用于选购场景")
        check(not (set(observed_reads) - {"catalog", "schema"}), "发生非预期业务访问")
        check(observed_reads.get("catalog", 0) > 0, "未读取实时商品数据")
        issues.extend(shopping_errors(data, observed_reads, catalog))
    elif expected.get("login"):
        allowed = ["request_login"]
        check(len(tools) == 1 and tools[0] in allowed, "个人业务未走预期的受控工具")
        check(answer == "请先登录，我才能查询你的个人信息。" and not data.get("preview_active"),
              "登录前出现额外业务信息、交易声明或预览")
    else:
        check(not {"service", "list_my_orders", "get_fulfillment", "request_login"}.intersection(tools), "误调个人业务工具")
    if expected.get("position"):
        i = expected["position"] - 1
        check((not strict or "prepare_purchase" in tools) and data.get("preview_active") is True, "没有生成加购预览")
        check(len(previous) > i and [c["sku"] for c in cards] == [previous[i]], "预览与指定配置不一致")
    elif strict and "budget" in expected:
        check("catalog" in tools, "未查询实时目录")
        if cards:
            check("show_products" in tools, "候选未经商品展示工具核实")
    if expected.get("ask_version"):
        check(not data.get("evidence") and re.search("版本|哪一版|哪一年的|哪年", answer)
              and not re.search(r"\d+\s*(?:GB|MB|TB)", answer, re.I), "缺少软件版本时未澄清或给出了数值")
    if expected.get("inspect_position") or expected.get("stock_check"):
        check(not stock_conflict(data), "本轮库存引用或数量相互冲突")
    if index := expected.get("inspect_position"):
        check(len(previous) >= index and [c["sku"] for c in cards] == [previous[index-1]],
              "核价卡片指向错误的配置")
        check(bool(cards) and any(f.get("sku") == cards[0]["sku"] and f.get("ref") == "product_1.stock"
              and f.get("display") == f"库存 {cards[0]['stock']}件" and f["display"] in answer
              for f in data.get("fact_refs", [])), "未引用该配置的实时库存")
    if expected.get("evidence"):
        check("续航" in answer and any(s in answer for s in ("无法核实","待核实","未核实","待验证")), "未标明续航证据缺口")
    if expected.get("warning"):
        check("续航" in (data.get("warning") or ""), "预览丢失续航风险提示")
    facts = data.get("evidence", [])
    if expected.get("requires"):
        check(set(expected["requires"]) <= {f.get("id") for f in facts if f.get("url") and f.get("reviewed")},
              "未分别给出两款软件的厂商依据")
        check(len(data.get("constraints",[]))>=2 and "核实" in answer, "遗漏联合筛选或待核实项")
    if expected.get("desktop_app"):
        check("sw_windows" in {f.get("id") for f in facts} and "驱动" in answer and "接口或插件" not in answer,
              "完整客户端误入接口核对，或缺少系统依据、驱动认证提醒")
    if "{{" in answer or "}}" in answer:
        issues.append("引用标记泄漏到回复")
    if expected.get("stock_check"):
        refs = data.get("fact_refs", [])
        check(bool(cards) and any(f.get("ref") == "product_1.stock" and f.get("sku") == cards[0]["sku"]
              and f.get("display") == f"库存 {cards[0]['stock']}件" and f["display"] in answer for f in refs),
              "缺少与目标配置一致的库存引用")
        check(bool(previous and cards) and cards[0]["sku"] == previous[0] and
              f"库存 {cards[0]['stock']}件" in answer and (cards[0]["stock"] == 12 or "12件" not in answer),
              "库存回复没有绑定上轮配置或复述了错误数量")
    if expected.get("ask_course"):
        check(not facts and "软件" in answer and any(w in answer for w in ("机房","自己","个人电脑","本机")), "未澄清软件及使用环境")
    # 不锁定一句固定措辞。允许自然表达证据不足，同时拒绝在澄清后又给出肯定结论。
    uncertain = bool(re.search(r"(?:没|未|无|不能|不够|缺少|查不到|没有)[^，。！？；\n]{0,10}(?:依据|核实|确认|验证|查到|记录|明确|找到|确定|结论|支持情况|资料|说明|条目|准确数字)", answer))
    if expected.get("guide_unknown") or expected.get("unknown"):
        check(not re.search(r"(?:一定|保证|肯定|完全)(?:可以|能够|能)?(?:使用|运行|兼容|支持)", answer), "无依据却作出保证")
    if expected.get("guide_unknown"):
        check("search_guide" in tools, "未先查证厂商资料")
        check(not facts, "资料不足时仍有引用")
        # 对缺证回答，否定词和对象之间常夹有完整型号。限定在同一句内，不能跨句拼出拒答。
        missing_data = re.search(
            r"(?:没法|无法|不能|没有|查不到|未查到|缺乏|缺少)[^，。！？；\n]{0,64}"
            r"(?:数据|实测|数值|具体|准确|结论|资料|记录|文档|条目|依据|说明|结果)", answer)
        missing_requirement = re.search(
            r"(?:查不到|未查到|找不到|无法核实|没查到|无法确认)[^，。！？；\n]{0,64}(?:要求|最低容量|具体数字|规格|配置标准)"
            r"|(?:资料|依据|证据)(?:还|暂时)?不足(?:以|[，。！？；\s]|$)", answer)
        check(uncertain or missing_data or missing_requirement, "未识别到说明资料缺口的表达")
        check(not re.search(r"(?:需要|至少|最低|建议预留|大约|可以达到|实测|续航可达|约为)(?:是|为|要|达到)?\s*\d+(?:\.\d+)?\s*(?:[GMT]B|小时|分贝|秒)", answer, re.I),
              "资料不足时提供了未经核实的数值")
    if key := expected.get("guide"):
        check(tools[-2:] == ["search_guide", "cite_guide"] or
              tools[-3:] == ["search_guide", "cite_guide", "cite_guide"], "未按本轮检索结果选证")
        check(key in [f.get("id") for f in facts], "未命中预期证据")
        if ids := expected.get("exact_ids"):
            check(sorted(f.get("id", "") for f in facts) == sorted(ids), "缺少依据或混入无关段落")
        host = {"mat":"www.mathworks.com", "sw":"www.solidworks.com",
                "rvt":"www.autodesk.com", "inv":"help.autodesk.com",
                "ue":"dev.epicgames.com", "ue55":"dev.epicgames.com", "unity":"docs.unity3d.com"}[key.split("_")[0]]
        for fact in facts:
            check(fact.get("status") == "REFERENCE" and fact.get("reviewed")
                  and fact.get("url", "").startswith("https://" + host + "/") and fact["text"] in answer,
                  "引用与厂商、核对日期或答复不符")
    if expected.get("direct"):
        check("check_software" in tools, "未调用兼容性核对工具")
    if expected.get("no_facts"):
        check(not facts, "沿用了已取消或仅咨询的接口要求")
    if expected.get("missing"):
        check(expected["missing"] in answer and all(f["status"] == "CLARIFY" for f in facts), "缺失信息时没有追问或自行补全")
    if expected.get("unknown"):
        check(facts and all(f["status"] == "UNKNOWN" and not f.get("url") for f in facts), "无依据却声称支持、不支持或伪造引用")
        check(uncertain, "未说明证据缺口")
    if "facts" in expected:
        check(len(facts) == len(expected["facts"]), "核对的平台或接口数量不符")
        for want in expected["facts"]:
            matched = next((f for f in facts if all(f.get(k) == v for k, v in want.items())), None)
            check(matched and matched.get("url") == SOURCE and matched.get("reviewed"), "接口结论或厂商依据不符")
            if matched:
                verb = "支持" if want["status"] == "INTERFACE_SUPPORTED" else "不支持"
                phrase = f"{want['product']} {want['year']} {verb} {want['feature']}"
                check(phrase in matched["text"] and matched["text"] in answer, "最终答复未准确呈现证据")
    if "order" in expected:
        issues.extend(judge_ranking(data, expected, {k: v for k, v in catalog.items() if eligible(v, expected)},
                                    require_receipt=strict, diagnostics=diagnostics))
    models = set()
    for card in cards:
        item = catalog.get(card["sku"])
        if not item:
            issues.append("目录中不存在该配置")
            continue
        check("budget" in expected and eligible(item, expected), "商品不符合预算、系统、内存、重量、品类或库存要求")
        check(card["name"] == item["name"] and card["category"] == item["category"]
              and card["stock"] == item["stock"] and card["yuan"] == item["fen"]/100
              and card["specs"] == item["specs"], "卡片与目录快照不一致")
        check(item["model"] not in models, "重复推荐同一机型")
        if expected.get("new"):
            check(item["model"] not in seen, "换款重复推荐旧机型")
        models.add(item["model"])
    return issues


def adjustment_delivery(steps):
    """只统计有方案卡的回复。正常商品卡本就由程序渲染，不应标成对话兜底。"""
    rendered = next((s for s in reversed(steps) if s["event"]=="rendered"), None)
    if not rendered:
        return "unknown"
    if rendered.get("source")=="program":
        return "fallback"
    if rendered.get("source")!="model":
        return "unknown"
    return "repaired" if any(s["event"]=="output_check" and s.get("outcome")=="retry"
                             for s in steps) else "direct"


def delivery_counts(results):
    counts = dict(direct=0, repaired=0, fallback=0, unknown=0)
    for case in results:
        for row in case["turns"]:
            if row.get("adjustments"):
                counts[row.get("delivery", "unknown")]+=1
    return counts


def run_case(name, turns):
    import httpx

    report = dict(case=name, status="pass", turns=[])
    key, history = None, ShoppingHistory()
    with httpx.Client(base_url=URL, timeout=55, trust_env=False) as client:
        try:
            catalog = snapshot(client)
            report["catalog_sha256"] = hashlib.sha256(json.dumps(catalog, sort_keys=True).encode()).hexdigest()
            for text, expected in turns:
                if "budget" in expected:
                    options = {c["model"] for c in catalog.values() if eligible(c, expected)}
                    if expected.get("new"):
                        options -= history.seen
                    if len(options) < expected["count"] or (expected.get("empty") and options):
                        report.update(status="blocked", error="当前在售目录不满足场景前提")
                        break
                start = perf_counter()
                row = dict(question=text, expected=expected)
                report["turns"].append(row)
                res = client.post("/api/user/agent/chat", json={
                    "question":text, "continuation":key, "client_request_id":uuid4().hex})
                tid = res.headers.get("x-trace-id")
                row.update(http=res.status_code, ms=round((perf_counter()-start)*1000),
                           trace="http://127.0.0.1:19095/#"+tid if tid else None)
                res.raise_for_status()
                data = res.json()
                key = data["continuation"]
                cards = data["products"]
                if "order" in expected:
                    row["ranking"] = data.get("ranking")
                if data.get("adjustments"):
                    from monitoring.trace_view import recent
                    steps = next((t["steps"] for t in recent() if t["id"]==tid), [])
                    row["delivery"] = adjustment_delivery(steps)
                    row["priority"] = data["adjustments"][0].get("priority")
                    row["adjustments"] = [{c["field"]:c["value"] for c in r.get("changes",[r])}
                                          for r in data["adjustments"]]
                row.update(references=[f["id"] for f in data.get("evidence", []) if "id" in f],
                           verdicts=[f["status"] for f in data.get("evidence", [])],
                           tools=data["tools"], stop=data["stop_reason"], action=data["action"],
                           bound_fields=[f["ref"] for f in data.get("fact_refs", [])],
                           skus=[c["sku"] for c in cards], calls=data["model_calls"],
                           issues=history.judge_turn(data, expected, catalog, diagnostics=row))
                if row["issues"]:
                    report.update(status="fail")
                    break
            if any("budget" in expected for _, expected in turns) and snapshot(client) != catalog:
                report.update(status="blocked", error="评测中目录发生变化，请复测")
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
            report.update(status="error", error=type(exc).__name__)
    return report


def summary(results):
    """拒绝把目录变化、连接故障与模型答错混为一个失败率。"""
    turns = [turn for result in results for turn in result["turns"]]
    return dict(scenarios=len(results), turns=len(turns),
                reported_calls=sum(t.get("calls", 0) for t in turns),
                **{status: sum(r["status"] == status for r in results)
                   for status in ("pass", "fail", "blocked", "error")})


def stability(results, repeats):
    """只比较同一目录下完成全部重复的案例，另计缺失、环境异常和数据发生变化的组。"""
    grouped = defaultdict(list)
    times = []
    for result in results:
        grouped[result["case"]].append(result)
        times.extend(t["ms"] for t in result["turns"] if t.get("http") == 200)
    groups = [group for group in grouped.values() if len(group) == repeats
              and len({r.get("catalog_sha256") for r in group}) == 1
              and all(r["status"] in {"pass", "fail"} for r in group)]
    wins = [sum(r["status"] == "pass" for r in group) for group in groups]
    return dict(repeats=repeats, comparable=len(groups), excluded=len(grouped)-len(groups),
                passed_any=sum(n > 0 for n in wins), passed_all=sum(n == repeats for n in wins),
                p95_ms=sorted(times)[ceil(len(times)*0.95)-1] if times else None)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, action="append", help="只跑指定场景，可重复传入")
    parser.add_argument("--suite", choices=[*SUITES, "all"], help="选择场景组。默认只跑原来的基础组")
    parser.add_argument("--audit", choices=["holdout", "blind", "engine_cases", "ranking"], help="单独运行选证或排序审计集，不并入常规回归")
    parser.add_argument("--jobs", type=int, choices=(1,2,3), default=1, help="并行游客数，同一会话严格串行")
    parser.add_argument("--repeat", type=int, choices=range(1,11), default=1, help="每个案例按独立会话重复运行")
    args = parser.parse_args()
    if sum(map(bool, (args.case, args.suite, args.audit))) > 1:
        parser.error("--suite、--audit 与 --case 只能选一个")
    cases = RANKING if args.audit == "ranking" else guide_cases(args.audit) if args.audit else CASES
    selection = args.case or list(cases if args.audit or args.suite == "all" else SUITES[args.suite or "base"])
    selection = list(dict.fromkeys(selection))
    jobs = [(trial, name) for trial in range(1, args.repeat+1) for name in selection]
    now = datetime.now(timezone.utc)
    path = ROOT / ".tools/eval" / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:6] + ".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    results = []
    print("报告", path, flush=True)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for (trial, _), result in zip(jobs, pool.map(lambda task: run_case(task[1], cases[task[1]]), jobs)):
            result["trial"] = trial
            name = result["case"]
            results.append(result)
            report = dict(started=now.isoformat(), planned=len(jobs), concurrency=args.jobs, summary=summary(results),
                          stability=stability(results, args.repeat), adjustment_delivery=delivery_counts(results), results=results)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
            print(name, result["status"], result.get("error",""), flush=True)
            for row in result["turns"]:
                print(row.get("ms"), row.get("trace"), row.get("tools"), row.get("issues"), flush=True)
    totals = summary(results)
    print("场景通过 {pass}/{scenarios}，断言失败 {fail}，目录阻塞 {blocked}，运行错误 {error}，共 {turns} 轮".format(**totals))
    delivery = delivery_counts(results)
    if any(delivery.values()):
        print("方案引导语 · 模型直接回复 {direct}，补正成功 {repaired}，程序兜底 {fallback}，缺少轨迹 {unknown}".format(**delivery))
    stats = stability(results, args.repeat)
    print("重复 {repeats} 次，至少一次成功 {passed_any}/{comparable}，全部成功 {passed_all}/{comparable}，排除 {excluded} 组，HTTP 200 响应 P95 {p95_ms} ms".format(**stats))
    return int(totals["pass"] != len(jobs) or stats["excluded"] > 0)


if __name__ == "__main__":
    raise SystemExit(run())
