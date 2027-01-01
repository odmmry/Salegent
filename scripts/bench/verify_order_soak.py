"""Offline cross-check of the saved aggregates. The live runner checks identities against MySQL."""
import json
import sys
from pathlib import Path


def require(test, message):
    if not test:
        raise ValueError(message)


def check(path):
    d = json.loads(path.read_text())
    db, measured, all_rows = d["database"], d["measured"], d["withDrain"]
    counters = d["recovery"]
    failed = sum(d["failures"].values())
    require(d["clean"] and db["match"], "incomplete reconciliation")
    require(db["count"] == db["uniqueProposals"] == all_rows["orders"] == d["proposalsAttempted"],
            "unresolved confirmation or duplicate order")
    require(not any(db[k] for k in ["missing", "unexpectedOrMismatched", "cartRows"]), "unexpected state")
    require(all_rows["orders"] + failed == d["started"] == d["stages"]["add"]["n"], "missing purchase(s)")
    require(sum(e["n"] for e in d["stages"].values()) == all_rows["requests"], "request count")
    require(sum(r["reserved"] for r in db["stock"]) == db["count"], "reservation mismatch")
    require(len({r['sku'] for r in db['stock']}) == 22 and
            all(0 <= r["reserved"] == r["expected"] <= r["onHand"] for r in db["stock"]), "wrong SKU")
    require(counters.get("unknownConfirm", 0) == counters.get("foundExisting", 0)
            + counters.get("sameProposalRetried", 0), "unresolved recovery")
    require(db["unusedProposals"] <= counters.get("previewRegenerated", 0), "unexplained draft")
    windows = d["windows"]
    require(windows[0]["from"] == 0 and windows[-1]["to"] == d["seconds"]
            and all(a["to"] == b["from"] for a, b in zip(windows, windows[1:])), "window boundaries")
    for key in ("orders", "requests"):
        require(sum(w[key] for w in windows) == measured[key] <= all_rows[key], "window total " + key)
    for i in range(d["jvms"]):
        require(sum(w["byNode"][i] for w in windows) == measured["byNode"][i], "per-node windows")
    require(abs(measured["orders"]/d["seconds"] - measured["ordersPerSecond"]) <= .00501, "rate")
    limits = d["concurrency"]
    require(0 <= limits["meanConfirm"] <= limits["peakConfirm"] <= limits["peak"] <= d["width"]
            and limits["meanConfirm"] <= limits["mean"] <= limits["peak"], "concurrency")
    for row in windows + [measured, all_rows]:
        require(sum(row["byNode"]) == row["requests"] and row["orders"] == row["purchaseMs"]["n"] > 0,
                "node accounting or empty window")
    for label in set(measured["errors"]).union(*(w["errors"] for w in windows)):
        require(sum(w["errors"].get(label, 0) for w in windows) == measured["errors"].get(label, 0),
                "missing error")
    if d["mode"].startswith("keyed-"):
        probe = d["replayProbe"]
        require(probe["concurrentRetries"] == 12 and probe["nodes"] == 3 and
                probe["quantity"] == 1 and probe["afterCheckout"] == 0, "committed add replay")
        rec = db["receipts"]
        require(rec["match"] and not rec["mismatched"] and rec["count"] == db["count"] == d["started"],
                "add receipts")
        require(counters.get("unknownAdd", 0) == counters.get("sameKeyRetried", 0)
                == d["stages"].get("retryAdd", {}).get("n", 0), "unresolved add")
        require(0 <= rec["replayed"] <= counters.get("sameKeyRetried", 0), "unexpected receipt replay")
        if d["mode"] == "keyed-fault":
            require(counters["unknownAdd"] > 0, "no add lost during fault")
        if d["mode"] == "keyed-long":
            require(d["width"] == 512 and d["seconds"] == 300 and not d["timeline"]
                    and len(windows) == 30 and not counters
                    and all_rows["requests"] == 3 * d["started"], "invalid sustained run")
    if d["mode"] in ("fault", "keyed-fault"):
        times = {e["action"]: e["ms"] for e in d["timeline"] if e["node"] == 3}
        require(times["kill"] <= times["quarantine"] < times["start_restart"] < times["readmitted"],
                "node timeline")
        require(counters.get("unknownConfirm", 0) and all(windows[-1]["byNode"]), "unverified recovery")
    duration = d["seconds"]
    print(f"{path.name}   {measured['orders']}/{duration}s   DB={db['count']}  "
          f"failed={failed}   request_errors={sum(all_rows['errors'].values())}  "
          f"drained={all_rows['orders'] - measured['orders']}")
    if d["mode"] not in ("fault", "keyed-fault") and (failed or all_rows["errors"]):
        print("  Accounting verified. Failed the no-error load requirement.")
        return False
    return True


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("supply one or more saved JSON results")
    sys.exit(0 if all([check(Path(p)) for p in sys.argv[1:]]) else 1)
