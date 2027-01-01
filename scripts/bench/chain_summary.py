"""Summarize the load window separately from the final drain; never discard failure windows."""

import json
import sys
from pathlib import Path

from verify_chain import check


def summarize(result):
    check(result)
    assert not result["database"]["early"]
    end = result["seconds"]
    load = [s for s in result["samples"] if s["s"] < end]
    peak = max(load, key=lambda s: s["due"])
    pending = max(load, key=lambda s: s["unpublished"])
    windows = result["windows"]

    def point(row):
        return {
            key: row[key] for key in ("s", "created", "unpublished", "handled", "due")
        }

    def next_sample(start, key, limit):
        return next(
            (point(r) for r in load if r["s"] > start and r[key] <= limit), None
        )

    minutes = []
    for idx in range(0, len(windows), 6):
        bins = windows[idx : idx + 6]
        minutes.append(
            {
                "from": bins[0]["from"],
                "orders": sum(b["orders"] for b in bins),
                "attemptErrors": sum(b["errors"] for b in bins),
                "worst10sP99Ms": max(b["p99"] for b in bins),
            }
        )

    # Every event in this workload is for an unpaid order. No ordinary scan or early close.
    # The matured population equals handled + due, measured in the same DB statement.
    def period(rows):
        first, last = rows[0], rows[-1]
        handled = last["handled"] - first["handled"]
        elapsed = last["s"] - first["s"]
        assert elapsed > 0
        return {
            "from": first["s"],
            "to": last["s"],
            "created": last["created"] - first["created"],
            "matured": handled + last["due"] - first["due"],
            "handled": handled,
            "handledPerSecond": round(handled / elapsed, 2),
            "dueStart": first["due"],
            "dueEnd": last["due"],
            "dueMax": max(r["due"] for r in rows),
            "samples": len(rows),
            "samplesWithoutDue": sum(not r["due"] for r in rows),
        }

    return {
        "minutes": minutes,
        "peakUnpublished": point(pending),
        "backBelowTenPercent": next_sample(
            pending["s"], "unpublished", pending["unpublished"] * 0.1
        ),
        "peakDue": point(peak),
        "nextZeroDue": next_sample(peak["s"], "due", 0),
        "lastHalf": period([s for s in load if s["s"] >= end / 2]),
        "lastMinute": period([s for s in load if s["s"] >= end - 60]),
        "final": point(result["samples"][-1]),
    }


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("Pass one run JSON with assertions enabled")
    print(json.dumps(summarize(json.loads(Path(sys.argv[1]).read_text())), indent=2))
