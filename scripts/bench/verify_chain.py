"""Check aggregates without trusting a PASS flag. Identity-level checks happen in check-chain.py."""

import json
import sys
from itertools import pairwise
from pathlib import Path


def check(d):
    cfg, db = d["config"], d["database"]
    n = d["withDrain"]
    samples, bins = d["samples"], d["windows"]
    assert cfg["mode"] in {"steady", "mq", "db", "switch", "auto", "pause"}
    assert n > 0 and d["orders"] > 0
    assert all(v >= 0 for sample in samples for v in sample.values())
    assert all(d["stages"][k] > 0 for k in ("add", "preview", "confirm", "browse"))
    failed = sum(d["failed"].values())
    req = sum(d["stages"].values())
    assert cfg["redisHits"] > 0 and cfg["jvms"] == 3
    assert all(d["nodes"].get("jvm" + str(i), 0) > 0 for i in range(1, 4))
    assert db["orders"] == db["uniqueProposals"] == n == db["outbox"] == db["receipts"]
    assert db["open"] + db["closed"] == n and db["reserved"] == db["open"]
    assert db["closed"] == db["handled"] and db["published"] <= n
    assert not any(db[k] for k in ("cart", "badSku", "early", "mismatches"))
    assert not failed and d["orders"] <= n <= d["orders"] + d["width"]
    assert 0 < d["mean"] <= d["peak"] <= d["width"] + 1
    if "arrivals" in d:
        a = d["arrivals"]
        assert a["rate"] > 0 and a["planned"] == a["rate"] * d["seconds"] == n
        assert not any(a[k] for k in ("skippedLate", "skippedBusy", "exhausted"))
        assert sum(x["starts"] for x in bins) == n and not any(
            x["missed"] for x in bins
        )
        for key in ("dispatchLag", "scheduledLatency", "serviceLatency"):
            q = a[key]
            assert q["n"] == n and 0 <= q["p50"] <= q["p95"] <= q["p99"] <= q["max"]
        assert a["scheduledLatency"]["p99"] >= a["serviceLatency"]["p99"]
    else:
        assert d["width"] <= d["peak"]
    if "lagHistogram" in db:
        hist = sorted((int(k), v) for k, v in db["lagHistogram"].items())
        assert sum(v for _, v in hist) == db["handled"] and all(v > 0 for _, v in hist)
        assert hist[-1][0] == db["lagMax"] and hist[0][0] >= 0
        cumulative = 0
        for lag, num in hist:
            cumulative += num
            if 100 * cumulative >= 99 * db["handled"]:
                assert lag == db["lagP99"]
                break
    assert [b["from"] for b in bins] == list(range(0, d["seconds"], 10))
    assert sum(b["orders"] for b in bins) == d["orders"] == d["purchase"]["n"]
    assert (
        sum(b["requests"] for b in bins)
        == sum(r["n"] for r in d["latency"].values())
        <= req
    )
    assert sum(b["errors"] for b in bins) <= sum(d["errors"].values())
    for a in [d["purchase"], *d["latency"].values()]:
        assert 0 <= a["p50"] <= a["p95"] <= a["p99"] <= a["max"]
    assert all(
        a["created"] <= b["created"]
        and a["handled"] <= b["handled"]
        and a["s"] < b["s"]
        for a, b in pairwise(samples)
    )
    assert samples[-1]["created"] == n
    # The baseline can keep consuming between the last poll and the reconciliation query.
    assert samples[-1]["handled"] <= db["handled"]
    assert samples[-1]["s"] >= d["seconds"]
    assert all(
        max(x["due"], x["unpublished"]) + x["handled"] <= x["created"] for x in samples
    )
    assert 0 < sum(d["nodes"].values()) <= req
    if "tail" in d:
        tail = d["tail"]
        assert tail["attempts"] == sum(
            v["n"] for k, v in d["latency"].items() if k != "browse"
        )
        assert tail["attempts"] >= tail["matched"] >= tail["attempts"] * 0.95 > 0
        assert tail["slowest"] == (tail["matched"] + 99) // 100
        assert all(t >= 0 for t in tail["meanOfSlowestPercent"].values())
    if "processedByBatchSize" in d:
        sizes = d["processedByBatchSize"]
        assert all(2 <= int(size) <= 8 and count > 0 for size, count in sizes.items())
        assert sum(sizes.values()) <= d["handlers"]["processed"]
    if cfg["mode"] in ("steady", "mq", "pause"):
        assert not d["errors"] and not d["recover"]
        assert all(d["stages"][k] == n for k in ("add", "preview", "confirm"))
    if cfg["old"]:
        assert cfg["mode"] == "steady"
        return "baseline snapshot"
    assert n == db["closed"] == db["handled"]
    if cfg.get("independentRecovery"):
        # Closed orders may be handled by database recovery before the broker accepts a publish.
        # Require an actual closed/handled row after the grace interval for each missing confirm.
        assert not cfg["reference"] and not cfg["previous"]
        assert (
            n - db["published"]
            == db["handledWithoutPublishConfirm"]
            <= d["handlers"]["recovered"]
        )
        assert not d["handlers"]["recovery_failed"]
    else:
        assert n == db["published"]
    assert samples[-1]["handled"] == n
    assert d["handlers"]["processed"] + d["handlers"]["recovered"] == n
    if "parkedReasons" in d:
        assert sum(d["parkedReasons"].values()) == d["handlers"]["parked"]
    assert not d["handlers"]["parked"], (
        "Unexpected deliveries sent to the failure queue"
    )
    # A hard broker stop can interrupt ACKs after a successful DB commit.
    # Report those channel errors even when the final ledger balances.
    if cfg["mode"] not in ("mq", "pause"):
        assert not d["handlers"]["settlement_failed"]
    event = d["fault"]
    if cfg["mode"] in ("db", "switch"):
        ready = event["sqlReady"] if cfg["mode"] == "db" else event["promoted"]
        after = [s["created"] for s in samples if ready < s["s"] < d["seconds"]]
        assert after and after[-1] > after[0], (
            "No new writes observed before load ended"
        )
    if cfg["mode"] == "db":
        assert event["kill"] < event["restart"] < event["sqlReady"] < d["seconds"]
        assert d["recover"]["completed"] and d["handlers"]["db_requeue"]
    if cfg["mode"] == "auto":
        assert (
            event["kill"]
            <= event["stopped"]
            < event["elected"]
            <= event["writesObserved"]
            < d["seconds"]
        )
        if cfg.get("traceVersion"):
            assert (
                event["elected"]
                < event["freshStart"]
                < event["freshConfirmed"]
                < d["seconds"]
            )
            rows = event["comparedRows"]
            assert rows["orders"] == rows["outbox"] == rows["receipts"] == n
            assert (
                rows["proposals"] >= n and rows["cart"] == 0 and rows["inventory"] == 22
            )
        assert event["newServer"] in (2, 3) and event["online"] == 2
        assert (
            0
            < event["beforeKillOrders"]
            <= event["atElectionOrders"]
            < event["replicaOrders"]
            == n
        )
        assert any(
            event["elected"] < s["s"] < d["seconds"]
            and s["created"] > event["atElectionOrders"]
            for s in samples
        )
        assert not any(k.endswith("/http500") for k in d["errors"])
    if cfg["mode"] == "switch":
        assert not any(k.endswith("/http500") for k in d["errors"])
        assert (
            event["start"]
            <= event["frozen"]
            <= event["caughtUp"]
            <= event["sourceStopped"]
            <= event["promoted"]
        )
    if cfg["mode"] == "pause":
        assert (
            60
            <= event["pause"]
            <= event["paused"]
            < event["resume"]
            <= event["resumed"]
            < d["seconds"]
        )
        assert 33 <= event["resume"] - event["pause"] <= 37
        down = [s for s in samples if event["paused"] < s["s"] < event["resume"]]
        assert len(down) >= 5 and down[-1]["created"] > down[0]["created"]
        peak = max(s["unpublished"] for s in down)
        assert peak > 0 and any(
            s["unpublished"] < peak * 0.1 and s["created"] > down[-1]["created"]
            for s in samples
            if event["resumed"] < s["s"] < d["seconds"]
        )
    if cfg["mode"] == "mq":
        assert 0 < event["kill"] < event["restart"] < d["seconds"]
        down = [s for s in samples if event["kill"] < s["s"] < event["restart"]]
        assert len(down) >= 2 and down[-1]["created"] > down[0]["created"]
        assert down[-1]["unpublished"] > down[0]["unpublished"]
        assert any(
            x["unpublished"] < down[-1]["unpublished"] * 0.1
            and x["created"] > down[-1]["created"]
            for x in samples
            if event["restart"] < x["s"] < d["seconds"]
        )
    return "reconciled"


if __name__ == "__main__":
    if not __debug__ or not sys.argv[1:]:
        raise SystemExit("Supply JSON paths and enable assertions")
    for arg in sys.argv[1:]:
        path = Path(arg)
        d = json.loads(path.read_text())
        print(
            path.name,
            check(d),
            d["orders"],
            d["purchase"]["p99"],
            d["database"]["handled"],
            "delivery channel errors",
            d["handlers"].get("settlement_failed", 0),
        )
