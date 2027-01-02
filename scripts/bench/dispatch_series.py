"""Re-run or verify the two reversed checkout comparisons. Validate local workloads separately."""

import argparse
from itertools import pairwise
from pathlib import Path

import dispatch_probe
import fixed_series
import partition_series


def plan(block="all"):
    for name in ("A1", "B1", "B2", "A2", "C1", "D1", "D2", "C2"):
        if block != "all" and block != ("cart" if name[0] in "AB" else "jit"):
            continue
        flags = ["--partition", "--dispatch", "--recovery-size", "32"]
        if name.startswith("A"):
            flags += ["--cart-baseline"]
        if name[0] in "CD":
            flags += ["--jit", "c1" if name.startswith("C") else "default"]
        yield name, "pause", 100, 300, flags


def counters(jvm, mode):
    assert jvm["mode"] == mode and len(jvm["nodes"]) == 3
    totals = {}
    for samples in jvm["nodes"]:
        assert samples and all(
            tier == (1 if mode == "c1" else 4) and min(comp, gc, cpu) >= 0
            for _, tier, comp, gc, cpu in samples
        )
        assert all(
            a[0] < b[0] and all(x <= y for x, y in zip(a[2:], b[2:], strict=True))
            for a, b in pairwise(samples)
        )
        for stamp in [0, 60000, 300000]:
            closest = min(samples, key=lambda r: abs(r[0] - stamp))
            assert abs(closest[0] - stamp) < 6000
            for index, field in enumerate(("compile", "gc", "cpu"), 2):
                totals[stamp, field] = totals.get((stamp, field), 0) + closest[index]
    return {
        field + label: totals[end, field] - totals[0, field]
        for field in ("compile", "gc", "cpu")
        for end, label in ((60000, "FirstMinuteMs"), (300000, "WholeMs"))
    }


def check_spans(result):
    probe = result["probe"]
    detail = result["dispatch"]
    n = result["withDrain"]
    for sample, total, matched in (
        ("all", n, probe["full"]["matched"]),
        ("tail", (n + 99) // 100, probe["slow"]["matched"]),
    ):
        group = detail[sample]
        assert group["count"] == total
        assert total * 0.95 <= group["matched"] <= matched <= total
        for stage in dispatch_probe.STAGES:
            r = group[stage]
            needed = {
                "client",
                "socket",
                "finish",
                "proxy",
                "header",
                "servlet",
                "dispatch",
                "pool",
                "statement",
            }
            assert needed.issubset(r)
            for field in r.values():
                assert min(field["p99"], field["mean"]) >= 0
            for metric in ("mean", "p99"):
                assert r["socket"][metric] <= r["finish"][metric] <= r["client"][metric]
                assert r["cartListCalls"][metric] == 1
                for mapper in ("claim", "replay", "addItem"):
                    assert r[mapper + "Calls"][metric] == int(stage == "add")
            assert (
                abs(
                    r["statement"]["mean"]
                    - sum(r[m]["mean"] for m in dispatch_probe.MAPPERS)
                )
                <= 0.00005
            )
    for name in ("claim", "replay", "addItem", "cartList"):
        item = detail["engine"][name]
        assert item["calls"] == n * (3 if name == "cartList" else 1)
        assert (
            item["totalMs"] > 0 and item["rowsExamined"] >= 0 and item["rowsSent"] >= 0
        )
    cart = detail["engine"]["cartList"]
    # Each SKU in the fixed checkout catalog uses nine field definitions.
    assert cart["rowsSent"] == cart["calls"] * (1 if detail["baseline"] else 9)


def summarize(data, mode, rate, seconds, flags):
    assert not data["probe"].get("transport")
    row = partition_series.summarize(data, mode, rate, seconds, flags)
    detail = data["dispatch"]
    assert detail["baseline"] == ("--cart-baseline" in flags)
    check_spans(data)
    if "--jit" in flags:
        row.update(counters(data["compiler"], flags[flags.index("--jit") + 1]))
    else:
        assert "compiler" not in data
    cart = detail["engine"]["cartList"]
    row.update(
        cartServerMeanMs=round(cart["totalMs"] / cart["calls"], 5),
        addDispatchP99=detail["all"]["add"]["dispatch"]["p99"],
        addMapperP99=detail["all"]["add"]["cartList"]["p99"],
        matchedTail=detail["tail"]["matched"],
    )
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--block", choices=("cart", "jit", "all"), default="all")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions required")
    fixed_series.series(
        args.folder, args.run, trials=lambda: plan(args.block), evaluate=summarize
    )
