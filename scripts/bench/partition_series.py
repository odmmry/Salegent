"""Interleaved, fixed-rate checkout experiment with Docker vCPU partitioning."""

import argparse
from collections import Counter
from itertools import pairwise
from pathlib import Path

import checkout_probe
import fixed_series


def plan():
    for label in ("B1", "C1", "A1", "A2", "C2", "B2"):
        size = 32 if label.startswith("B") else 16
        extras = (
            ["--reference"] if label.startswith("A") else ["--recovery-size", str(size)]
        )
        yield label, "pause", 100, 300, ["--partition", *extras]


def percentile(hist, pct=99):
    assert hist and all(
        int(k) >= 0 and type(n) is int and n > 0 for k, n in hist.items()
    )
    target = sum(hist.values()) * pct
    running = 0
    for ms, n in sorted((int(k), v) for k, v in hist.items()):
        running += n
        if running * 100 >= target:
            return ms
    raise AssertionError("invalid percentile")


def summarize(data, mode, rate, seconds, flags):
    row = fixed_series.summarize(data, mode, rate, seconds, flags)
    p = data["probe"]
    assert p["image"] == checkout_probe.IMAGE and p["cpus"] == checkout_probe.CPUS
    assert 0 <= p["syncMs"] <= 100
    limit = (
        None
        if "--reference" in flags
        else int(flags[flags.index("--recovery-size") + 1])
    )
    assert p["recoveryLimit"] == limit
    if limit:
        assert all(
            1 <= int(k) <= limit and v > 0 for k, v in p["observedBatches"].items()
        )
        assert sum(p["observedBatches"].values()) == row["recovered"]
    else:
        assert not p["observedBatches"]
    assert sum(p["fallbackReasons"].values()) == data["handlers"]["batch_fallback"]
    assert p["slowCount"] == (row["count"] + 99) // 100
    for group, total in ((p["full"], row["count"]), (p["slow"], p["slowCount"])):
        assert total >= group["matched"] >= total * 0.95
        assert set(group["stages"]) == {"add", "preview", "confirm"}
        assert min(group["sums"].values()) >= 0 and min(group["stages"].values()) >= 0
        assert group["sums"]["acquisitions"] >= 3
        assert 0 <= group["lagMean"] <= group["plannedMean"]
        assert abs(sum(group["stages"].values()) - group["sums"]["clientMs"]) <= 0.003
        assert (
            group["sums"]["clientMs"] + group["lagMean"] <= group["plannedMean"] + 0.003
        )
    if "comparison" in p:
        comparison = p["comparison"]
        assert 0 <= comparison["overlap"] <= p["slowCount"]
        early = comparison.get("earlyMatched")
        if early is not None:
            # A second, earlier access-log read may still lack buffered lines.
            assert p["full"]["matched"] >= early >= 0.95 * row["count"]
            assert (
                0
                <= p["slow"]["matched"] - comparison["planned"]["matched"]
                <= p["full"]["matched"] - early
            )
        if early is None or comparison["planned"]["matched"] == p["slow"]["matched"]:
            assert {
                k: v for k, v in comparison["planned"].items() if k != "perStage"
            } == p["slow"]
        for key in ("planned", "actual"):
            detail = comparison[key]
            assert p["slowCount"] >= detail["matched"] >= p["slowCount"] * 0.95
            stages = detail["perStage"]
            assert set(stages) == {"add", "preview", "confirm"}
            assert {s: v["clientMs"] for s, v in stages.items()} == detail["stages"]
            assert all(
                set(part) == set(p["slow"]["sums"]) and min(part.values()) >= 0
                for part in stages.values()
            )
            assert set(detail["sums"]) == set(p["slow"]["sums"])
            assert (
                detail["sums"]["clientMs"] + detail["lagMean"]
                <= detail["plannedMean"] + 0.003
            )
            for field, amount in detail["sums"].items():
                assert (
                    abs(sum(part[field] for part in stages.values()) - amount) <= 0.003
                )
        assert (
            comparison["actual"]["plannedMean"] >= comparison["actual"]["lagMean"] >= 0
        )
        row["overlap"] = comparison["overlap"]
    phases = p["scheduledMs"]
    lengths = {"before": 60, "paused": 35, "reconnect": 30, "after": 175}
    assert set(phases) == set(lengths)
    whole = Counter()
    for phase, duration in lengths.items():
        assert sum(phases[phase].values()) == duration * rate
        whole.update(phases[phase])
    for percentile_name, rank in (("p50", 50), ("p95", 95), ("p99", 99), ("max", 100)):
        assert (
            abs(
                percentile(whole, rank)
                - data["arrivals"]["scheduledLatency"][percentile_name]
            )
            <= 0.506
        )
    assert sum(p["poolMs"].values()) == p["full"]["matched"]
    row.update(
        phaseP99={k: percentile(phases[k]) for k in lengths},
        poolP99=percentile(p["poolMs"]),
        slow=p["slow"],
    )
    samples = data["samples"]
    for key in (
        "innodb_row_lock_time",
        "innodb_row_lock_waits",
        "Swapins",
        "Swapouts",
        "Decompressions",
    ):
        if key not in samples[0] and key in ("Swapins", "Swapouts", "Decompressions"):
            continue
        assert all(a[key] <= b[key] for a, b in pairwise(samples))
        row[key] = samples[-1][key] - samples[0][key]
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions required")
    fixed_series.series(args.folder, args.run, trials=plan, evaluate=summarize)
