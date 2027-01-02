"""Anonymous measurements for the partitioned, single-host checkout experiment."""

import json
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

IMAGE = "node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f"
CPUS = {"driver": "0,1", "nginx": "2,3", "rabbitmq": "4,5,6,7", "redis": "8,9"}


def instrument(back):
    shutil.copyfile(
        Path(__file__).with_name("CheckoutProbe.java"),
        back / "salegent-server/src/main/java/com/salegent/CheckoutProbe.java",
    )


def partition(image, enabled):
    if not enabled:
        return []
    name = image.split(":")[0]
    return ["--cpuset-cpus", CPUS[name]] + (
        ["--network-alias", "chain-gateway"] if name == "nginx" else []
    )


def driver(tmp, stack, net, gateway, mq, redis):
    folder = tmp / "driver"
    folder.mkdir()
    shutil.copyfile(tmp / "skus", folder / "skus")
    shutil.copyfile(Path(__file__).with_name("chain.cjs"), folder / "chain.cjs")
    cpus = subprocess.check_output(
        [
            "docker",
            "inspect",
            "--format",
            "{{.HostConfig.CpusetCpus}}",
            gateway,
            mq,
            redis,
        ],
        text=True,
    ).split()
    assert cpus == [CPUS[k] for k in ("nginx", "rabbitmq", "redis")]
    name = tmp.name + "-node"
    stack.callback(subprocess.run, ["docker", "rm", "-f", name], capture_output=True)
    return folder, [
        "docker",
        "run",
        "--name",
        name,
        "--pull=never",
        "--cpuset-cpus",
        CPUS["driver"],
        "--network",
        net,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "-e",
        "CHAIN_DOCKER=1",
        "-v",
        f"{folder}:{tmp}",
        IMAGE,
        "node",
        str(tmp / "chain.cjs"),
        str(tmp),
        "80",
    ]


def snapshot(sql):
    result = {}
    counters = sql("""SELECT LOWER(variable_name),variable_value FROM performance_schema.global_status
        WHERE variable_name IN ('Innodb_row_lock_time','Innodb_row_lock_waits','Innodb_deadlocks')""")
    for line in counters.splitlines():
        key, value = line.split()
        result[key] = int(value)
    if sys.platform == "darwin":
        vm = subprocess.check_output(["vm_stat"], text=True)
        for key in ("Swapins", "Swapouts", "Decompressions"):
            result[key] = int(re.search(key + r":\s+(\d+)", vm)[1])
    return result


def report(tmp, sync, result):
    server = {}
    for file in (tmp / "timing").glob("jvm*"):
        for line in file.read_text().splitlines():
            fields = line.split()
            if len(fields) in (4, 6) and all(x.isdigit() for x in fields[:4]):
                key, tomcat, borrows, nanos = map(int, fields[:4])
                assert key not in server
                server[key] = (tomcat, borrows, nanos / 1e6)
    by_slot = defaultdict(dict)
    for seq, elapsed, connect, header, slot, stage, *_ in json.loads(
        (tmp / "timings").read_text()
    ):
        if seq in server and None not in (header, connect):
            assert stage not in by_slot[slot]
            by_slot[slot][stage] = (elapsed, connect, header, *server[seq])
    rate = result["arrivals"]["rate"]
    rows = json.loads((tmp / "slots").read_text())
    assert len({x[0] for x in rows}) == len(rows) == result["withDrain"]
    complete = [
        slot for slot in by_slot if set(by_slot[slot]) == {"add", "preview", "confirm"}
    ]
    traces = sorted(
        (
            (end - slot * 1000 / rate, slot, begin - slot * 1000 / rate)
            for slot, begin, end in rows
        ),
        reverse=True,
    )
    worst = traces[: (len(traces) + 99) // 100]
    stages = ["add", "preview", "confirm"]
    matched = set(complete)

    def summarize(entries):
        filtered = [item for item in entries if item[1] in matched]
        if not filtered:
            return {"matched": 0}

        def avg(fn):
            return round(sum(fn(by_slot[k]) for _, k, _ in filtered) / len(filtered), 3)

        return {
            "matched": len(filtered),
            "plannedMean": round(sum(t for t, k, l in filtered) / len(filtered), 3),
            "lagMean": round(sum(l for t, k, l in filtered) / len(filtered), 3),
            "stages": {
                stage: avg(lambda row, stage=stage: row[stage][0]) for stage in stages
            },
            "sums": {
                label: avg(lambda row, i=i: sum(row[stage][i] for stage in stages))
                for i, label in enumerate(
                    [
                        "clientMs",
                        "connectMs",
                        "headerMs",
                        "servletMs",
                        "acquisitions",
                        "poolMs",
                    ]
                )
            },
        }

    # Keep the original planned-time ranking for both views. Only the selected slots differ.
    service_worst = sorted(
        traces, key=lambda row: (row[0] - row[2], row[1]), reverse=True
    )[: len(worst)]

    def detailed(entries):
        group = summarize(entries)
        selected = [slot for _, slot, _ in entries if slot in matched]
        if selected:
            group["perStage"] = {
                stage: {
                    key: round(
                        sum(by_slot[k][stage][i] for k in selected) / len(selected), 3
                    )
                    for i, key in enumerate(
                        (
                            "clientMs",
                            "connectMs",
                            "headerMs",
                            "servletMs",
                            "acquisitions",
                            "poolMs",
                        )
                    )
                }
                for stage in stages
            }
        return group

    # The purchase histogram includes drain completions. The pool histogram requires full traces.
    def hist(values):
        return dict(sorted(Counter(int(v + 0.5) for v in values).items()))

    phases = defaultdict(list)
    for t, slot, _ in traces:
        sec = slot / rate
        phases[
            "before"
            if sec < 60
            else "paused"
            if sec < 95
            else "reconnect"
            if sec < 125
            else "after"
        ].append(t)
    return {
        "syncMs": sync,
        "cpus": CPUS,
        "image": IMAGE,
        "full": summarize(traces),
        "slow": summarize(worst),
        "slowCount": len(worst),
        "comparison": {
            "overlap": len({k for _, k, _ in worst} & {k for _, k, _ in service_worst}),
            "planned": detailed(worst),
            "actual": detailed(service_worst),
        },
        "scheduledMs": {name: hist(vals) for name, vals in phases.items()},
        "poolMs": hist(sum(x[5] for x in by_slot[slot].values()) for slot in complete),
    }
