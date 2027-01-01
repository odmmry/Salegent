"""Run an interleaved fixed-rate experiment or verify the saved per-run evidence."""

import argparse
import json
import subprocess
import sys
import traceback
from pathlib import Path

import verify_chain


def plan():
    for name in ("A1", "B1", "B2", "A2", "B3", "A3"):
        yield name, "pause", 100, 300, ["--reference"] if name.startswith("A") else []
    yield "db-control", "auto", 15, 90, []
    yield "db-expel", "auto", 15, 90, ["--fast-election"]
    yield "db-fast", "auto", 15, 90, ["--fast-election", "--wait-writer"]
    yield "B4", "pause", 100, 300, []
    yield "db-control2", "auto", 15, 90, []


def summarize(result, mode, rate, seconds, flags):
    verify_chain.check(result)
    cfg, db, event = result["config"], result["database"], result["fault"]
    offered = result["arrivals"]
    assert cfg["mode"] == mode and not (cfg["old"] or cfg["previous"])
    assert cfg["reference"] == ("--reference" in flags)
    assert (cfg["pool"], cfg["threads"], cfg["paymentSeconds"]) == (6, 12, 15)
    assert (result["width"], result["seconds"], offered["rate"]) == (512, seconds, rate)
    assert len(result["windows"]) == seconds // 10
    assert not cfg["reference"] or not cfg.get("independentRecovery")
    if not cfg["reference"]:
        assert cfg["independentRecovery"]
    assert "tail" in result and cfg["traceVersion"] == 1
    assert "lagHistogram" in db and db["lagP99"] >= 0
    assert all(w["starts"] >= 0 for w in result["windows"])
    assert offered["scheduledLatency"]["max"] >= offered["dispatchLag"]["max"]
    assert 0 <= db["published"] <= db["handled"]
    assert (
        0
        <= db.get("handledWithoutPublishConfirm", 0)
        == db["handled"] - db["published"]
    )
    jitter = offered["dispatchLag"]["p99"]
    spread = max(abs(w["starts"] - rate * 10) for w in result["windows"])
    row = {
        "count": result["withDrain"],
        "completedDuringLoad": result["orders"],
        "dispatchP99Ms": jitter,
        "max10sDeviation": spread,
        "arrivalQualityOk": jitter <= 25 and spread <= max(2, rate / 10),
        "scheduledP99Ms": offered["scheduledLatency"]["p99"],
        "serviceP99Ms": offered["serviceLatency"]["p99"],
        "closeP99s": db["lagP99"],
        "closeMax": db["lagMax"],
        "aboveFiveSeconds": sum(v for k, v in db["lagHistogram"].items() if int(k) > 5),
        "peakDueSample": max(s["due"] for s in result["samples"]),
        "recovered": result["handlers"]["recovered"],
        "withoutConfirm": db["handled"] - db["published"],
        "attemptErrors": sum(result["errors"].values()),
        "meanConcurrentHttp": result["mean"],
        "peakConcurrentHttp": result["peak"],
    }
    if mode == "auto":
        fast = "--fast-election" in flags
        assert event["fastElection"] is fast and event["memberExpelSeconds"] == int(
            not fast
        )
        assert event["waitWriter"] is ("--wait-writer" in flags)
        assert 20 <= event["kill"] < 22
        assert "comparedRows" in event
        # The client excludes starts within 50 ms of the writer probe.
        assert event["freshStart"] - event["elected"] >= 0.049
        assert 0 <= result["recover"].get("completed", 0) <= row["attemptErrors"]
        for phase in ("elected", "writesObserved", "freshConfirmed"):
            row[phase] = round(event[phase] - event["kill"], 3)
    else:
        assert 60 <= event["pause"] < 62 and 95 <= event["resume"] < 97
        assert 33 <= event["resumed"] - event["paused"] <= 37
        row["pauseToResume"] = round(event["resumed"] - event["paused"], 3)
    return row


def series(folder, execute=False, *, trials=plan, evaluate=summarize):
    if execute:
        folder.mkdir(parents=True, exist_ok=False)
    rejected = []
    for name, mode, rate, seconds, flags in trials():
        out = folder / (name + ".json")
        failed = False
        if execute:
            print("Running", name, flush=True)
            with out.open("x") as file:
                run = subprocess.run(
                    [
                        sys.executable,
                        str(Path(__file__).with_name("check-chain.py")),
                        mode,
                        "--width",
                        "512",
                        "--rate",
                        str(rate),
                        "--seconds",
                        str(seconds),
                        "--drain",
                        "120",
                        *flags,
                    ],
                    stdout=file,
                    check=False,
                )
                failed = run.returncode != 0
        if not out.stat().st_size:
            raise RuntimeError(
                f"No evidence for {name}. Inspect server and client logs."
            )
        data = json.loads(out.read_text())
        try:
            summary = evaluate(data, mode, rate, seconds, flags)
        except AssertionError as error:
            rejected.append(name)
            a = data.get("arrivals", {})
            frame = traceback.extract_tb(error.__traceback__)[-1]
            failure = {
                k: a.get(k)
                for k in ("planned", "skippedBusy", "skippedLate", "exhausted")
            }
            failure.update(
                check=f"{Path(frame.filename).name}:{frame.lineno}",
                reason=str(error) or frame.line,
            )
            print(name, "REJECTED", json.dumps(failure), flush=True)
            continue
        if failed or not summary["arrivalQualityOk"]:
            rejected.append(name)
        print(
            name,
            "REJECTED" if name in rejected else "OK",
            json.dumps(summary),
            flush=True,
        )
    if rejected:
        raise SystemExit("Rejected trials: " + ", ".join(rejected))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="Create a new directory and run sequentially"
    )
    if not __debug__:
        parser.error("Assertions are required")
    args = parser.parse_args()
    series(args.folder, args.run)
