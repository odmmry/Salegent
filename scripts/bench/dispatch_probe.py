"""Checkout-only, anonymous attribution. All timing fields below are milliseconds."""

import json
import math
from collections import defaultdict

BASELINE = "1903db2399059e16625fafc121d35d85e91cc7b8"
STAGES = ("add", "preview", "confirm")
MAPPERS = ("claim", "replay", "addItem", "cartList", "otherCart", "nonCart")


def mysql_summary(sql):
    # Count only live prepared handles. Do not emit SQL text, values, or query identifiers.
    rows = sql("""SELECT CASE
      WHEN LOWER(sql_text) LIKE 'insert into cart_add_receipt%' THEN 'claim'
      WHEN LOWER(sql_text) LIKE 'select replayed from cart_add_receipt%' THEN 'replay'
      WHEN LOWER(sql_text) LIKE 'insert into cart_item%' THEN 'addItem'
      WHEN LOWER(sql_text) LIKE 'select i.sku_id,%' AND LOWER(sql_text) LIKE '%from cart_item%' THEN 'cartList'
      END AS kind, SUM(count_execute), SUM(sum_timer_execute), SUM(sum_rows_sent), SUM(sum_rows_examined)
      FROM performance_schema.prepared_statements_instances
      GROUP BY kind HAVING kind IS NOT NULL""")
    result = {}
    for line in rows.splitlines():
        name, calls, ps, sent, examined = line.split()
        result[name] = {
            "calls": int(calls),
            "totalMs": round(int(ps) / 1e9, 4),
            "rowsSent": int(sent),
            "rowsExamined": int(examined),
        }
    return result


def measure(nums):
    ordered = sorted(nums)
    return {
        "mean": round(math.fsum(ordered) / len(ordered), 5),
        "p99": round(ordered[(len(ordered) * 99 - 1) // 100], 5),
    }


def report(tmp, result, sql, baseline):
    engine = mysql_summary(sql)
    access = {}
    for file in (tmp / "timing").glob("jvm*"):
        for line in file.read_text().splitlines():
            f = line.split()
            if len(f) != 6 or not all(x.isdigit() for x in f[:5]):
                continue
            seq, servlet, _borrows, pool, dispatch = map(int, f[:5])
            spans = list(map(int, f[5].split(",")))
            assert len(spans) == 12 and min(spans) >= 0 and seq not in access
            access[seq] = (servlet, pool / 1e6, dispatch / 1e6, spans)
    slots = json.loads((tmp / "slots").read_text())
    rate = result["arrivals"]["rate"]
    order = sorted(slots, key=lambda r: (r[2] - r[0] * 1000 / rate, r[0]), reverse=True)
    stages = defaultdict(dict)
    for seq, client, connect, header, slot, stage, socket, finish, proxy in json.loads(
        (tmp / "timings").read_text()
    ):
        if seq not in access or None in (connect, header, socket, finish, proxy):
            continue
        servlet, pool, dispatch, spans = access[seq]
        assert stage in STAGES and stage not in stages[slot]
        parts = {
            "client": client,
            "socket": socket,
            "finish": finish,
            "proxy": proxy,
            "header": header,
            "servlet": servlet,
            "dispatch": dispatch,
            "pool": pool,
        }
        for i, key in enumerate(MAPPERS):
            parts[key] = spans[i * 2 + 1] / 1e6
            parts[key + "Calls"] = spans[i * 2]
        parts["statement"] = sum(spans[1::2]) / 1e6
        stages[slot][stage] = parts

    def group(selection):
        ids = [slot for slot, _, _ in selection if len(stages[slot]) == 3]
        g = {"matched": len(ids), "count": len(selection)}
        if not ids:
            return g
        for stage in STAGES:
            g[stage] = {
                k: measure(stages[s][stage][k] for s in ids)
                for k in stages[ids[0]][stage]
            }
        return g

    return {
        "baseline": baseline,
        "engine": engine,
        "all": group(order),
        "tail": group(order[: (len(order) + 99) // 100]),
    }


def compiler(tmp, start_ms, mode):
    import re

    nodes = []
    for index in range(3):
        lines = (tmp / f"{index}.log").read_text(errors="replace")
        records = []
        for values in re.findall(
            r"^checkout_jvm (\d+) (\d+) (\d+) (\d+) (\d+)$", lines, re.MULTILINE
        ):
            stamp, tier, compiled, gc, cpu = map(int, values)
            records.append([stamp - start_ms, tier, compiled, gc, cpu])
        nodes.append(records)
    return {"mode": mode, "nodes": nodes}
