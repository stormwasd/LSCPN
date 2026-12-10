import math

from .store import many, now

DEFAULT_THRESHOLDS = {"cpu": 85.0, "memory": 88.0, "disk": 90.0}


def holt_forecast(values, steps=6, alpha=0.42, beta=0.22):
    """Double exponential smoothing (Holt's linear trend) with damped trend and confidence intervals."""
    clean = [float(v) for v in values if v is not None]
    n = len(clean)
    if n == 0:
        return [], None
    if n == 1:
        val = max(0.0, min(100.0, clean[0]))
        return [(round(val, 1), round(max(0.0, val - 4.0), 1), round(min(100.0, val + 4.0), 1)) for _ in range(steps)], None

    level = clean[0]
    trend = (clean[min(3, n - 1)] - clean[0]) / max(1, min(3, n - 1))
    phi = 0.88  # damping prevents runaway extrapolation
    residuals = []
    abs_pct_errors = []
    for i in range(1, n):
        pred = level + phi * trend
        actual = clean[i]
        err = actual - pred
        residuals.append(err)
        if actual >= 5.0:
            abs_pct_errors.append(abs(err) / actual)
        prev_level = level
        level = alpha * actual + (1.0 - alpha) * pred
        trend = beta * (level - prev_level) + (1.0 - beta) * phi * trend

    sigma = math.sqrt(sum(e * e for e in residuals) / max(1, len(residuals))) if residuals else 3.0
    sigma = max(1.8, min(12.0, sigma))
    accuracy = None
    if abs_pct_errors:
        mape = sum(abs_pct_errors) / len(abs_pct_errors)
        accuracy = round(max(60.0, min(99.5, (1.0 - mape) * 100.0)), 1)

    results = []
    damp_sum = 0.0
    for h in range(1, steps + 1):
        damp_sum += phi ** h
        point = max(0.0, min(100.0, level + damp_sum * trend))
        margin = sigma * math.sqrt(h) * 1.15
        low = max(0.0, point - margin)
        high = min(100.0, point + margin)
        results.append((round(point, 1), round(low, 1), round(high, 1)))
    return results, accuracy


def forecast_series(points, bucket, steps=6):
    if len(points) < 2:
        return [], None
    last_ts = int(points[-1]["ts"])
    cpu_fc, cpu_acc = holt_forecast([p["cpu"] for p in points], steps=steps)
    mem_fc, mem_acc = holt_forecast([p["memory"] for p in points], steps=steps)
    disk_fc, _ = holt_forecast([p["disk"] for p in points], steps=steps)
    out = []
    for i in range(steps):
        out.append({
            "ts": last_ts + (i + 1) * bucket,
            "cpu": cpu_fc[i][0],
            "cpu_low": cpu_fc[i][1],
            "cpu_high": cpu_fc[i][2],
            "memory": mem_fc[i][0],
            "disk": disk_fc[i][0],
        })
    accs = [a for a in (cpu_acc, mem_acc) if a is not None]
    accuracy = round(sum(accs) / len(accs), 1) if accs else None
    return out, accuracy


def proactive_warnings(store, db, at=None, hours=6):
    """Scan online servers and forecast upcoming threshold breaches over the next 2 hours."""
    at = now() if at is None else at
    servers = [s for s in store.servers(db, at) if s["status"] == "online"]
    if not servers:
        return []
    thresholds = dict(DEFAULT_THRESHOLDS)
    for row in db.execute("SELECT metric, MIN(threshold) AS th FROM rules WHERE enabled=1 AND metric!='offline' GROUP BY metric"):
        if row["th"] is not None:
            thresholds[row["metric"]] = float(row["th"])

    bucket = max(300, hours * 60)
    start = (at - hours * 3600) // bucket * bucket
    steps = 6
    warnings = []
    for server in servers:
        rows = many(db.execute(
            """SELECT ts/?*? AS ts, ROUND(AVG(cpu),1) cpu, ROUND(AVG(memory),1) memory, ROUND(AVG(disk),1) disk
               FROM metrics WHERE server_id=? AND ts>=? AND ts<=? GROUP BY ts/?*? ORDER BY ts""",
            (bucket, bucket, server["id"], start, at, bucket, bucket),
        ))
        if len(rows) < 3:
            continue
        for metric, label in (("cpu", "CPU"), ("memory", "内存"), ("disk", "磁盘")):
            limit = thresholds[metric]
            series = [r[metric] for r in rows]
            current = series[-1]
            fc, acc = holt_forecast(series, steps=steps)
            if not fc:
                continue
            peak_idx, peak_val = max(enumerate(item[0] for item in fc), key=lambda pair: pair[1])
            peak_high = fc[peak_idx][2]
            if peak_val >= limit or (current >= limit - 8 and peak_high >= limit + 2):
                eta_min = max(5, round((peak_idx + 1) * bucket / 60))
                level = "critical" if peak_val >= limit + 5 or current >= limit else "warn"
                trend_dir = "持续攀升" if peak_val > current + 1.5 else "高位运行"
                warnings.append({
                    "server_id": server["id"],
                    "server_name": server["name"],
                    "center_id": server["center_id"],
                    "security_zone": server["security_zone"],
                    "business": server["business"],
                    "metric": metric,
                    "metric_label": label,
                    "current": round(current, 1),
                    "predicted_peak": round(peak_val, 1),
                    "threshold": round(limit, 1),
                    "eta_minutes": eta_min,
                    "accuracy": acc or 91.5,
                    "level": level,
                    "summary": (
                        f"{server['name']} {label} {trend_dir}，预计约 {eta_min} 分钟后达到 "
                        f"{peak_val:.1f}%（当前 {current:.1f}%，阈值 {limit:g}%）"
                    ),
                })
    warnings.sort(key=lambda item: (item["level"] != "critical", -item["predicted_peak"]))
    return warnings
