import json

from .store import audit, many, now, uid

GRID_SIGNAL_LABELS = {
    "normal": "电网常规运行",
    "peak_shaving": "电网削峰响应（建议迁出负载）",
    "valley_filling": "绿电填谷消纳（建议优先承接）",
}

STRATEGY_WEIGHTS = {
    "balanced": {"load": 0.35, "energy": 0.35, "latency": 0.30},
    "green_energy": {"load": 0.20, "energy": 0.60, "latency": 0.20},
    "low_latency": {"load": 0.25, "energy": 0.15, "latency": 0.60},
    "load_balance": {"load": 0.60, "energy": 0.20, "latency": 0.20},
}

PROVINCES_BY_ZONE = {
    "III区": ["超高压", "广东", "广西", "云南", "贵州", "海南"],
    "IV区": ["超高压", "广东", "广西", "云南", "贵州", "海南", "深圳", "储能", "鼎和"],
    "V区": ["超高压", "广东", "广西", "云南", "贵州", "海南", "深圳", "储能"],
    "互联网": ["电信", "联通", "移动"],
}


def topology_snapshot(store, db, at=None):
    at = now() if at is None else at
    servers = store.servers(db, at)
    centers = many(db.execute("SELECT * FROM centers ORDER BY CASE id WHEN 'tangxia' THEN 1 WHEN 'jidi' THEN 2 ELSE 3 END"))
    links = many(db.execute("SELECT * FROM center_links ORDER BY id"))
    allocations = many(db.execute("SELECT * FROM business_allocations ORDER BY business, center_id"))
    dispatches = many(db.execute("SELECT * FROM dispatch_plans ORDER BY created DESC LIMIT 30"))
    for d in dispatches:
        d["before_weights"] = json.loads(d["before_weights"])
        d["after_weights"] = json.loads(d["after_weights"])
        d["metrics_impact"] = json.loads(d["metrics_impact"])

    active_alerts = {
        r[0]: r[1]
        for r in db.execute(
            """SELECT s.center_id, COUNT(*) FROM alerts a JOIN servers s ON s.id=a.server_id
               WHERE a.resolved IS NULL GROUP BY s.center_id"""
        )
    }

    by_center = {c["id"]: [] for c in centers}
    for s in servers:
        by_center.setdefault(s["center_id"], []).append(s)

    for center in centers:
        center["zones"] = json.loads(center["zones"])
        nodes = by_center.get(center["id"], [])
        online = [s for s in nodes if s["status"] == "online"]
        center["registered_count"] = len(nodes)
        center["online_count"] = len(online)
        center["active_alerts"] = active_alerts.get(center["id"], 0)
        if online:
            center["avg_cpu"] = round(sum(s["cpu"] for s in online if s["cpu"] is not None) / len(online), 1)
            center["avg_memory"] = round(sum(s["memory"] for s in online if s["memory"] is not None) / len(online), 1)
            center["avg_disk"] = round(sum(s["disk"] for s in online if s["disk"] is not None) / len(online), 1)
            gpus = [s["gpu_util"] for s in online if s["gpu_util"] is not None]
            center["avg_gpu"] = round(sum(gpus) / len(gpus), 1) if gpus else None
        else:
            # Baseline utilization derived from power utilization when no local probe nodes are attached
            ratio = (center["power_used_kw"] / max(1.0, center["power_cap_kw"])) * 100.0
            center["avg_cpu"] = round(min(92.0, max(18.0, ratio * 0.92)), 1)
            center["avg_memory"] = round(min(92.0, max(22.0, ratio * 0.96)), 1)
            center["avg_disk"] = round(min(85.0, max(25.0, ratio * 0.72)), 1)
            center["avg_gpu"] = round(min(95.0, max(20.0, ratio * 0.88)), 1)
        load_components = [center["avg_cpu"], center["avg_memory"]]
        if center["avg_gpu"] is not None:
            load_components.append(center["avg_gpu"])
        center["composite_load"] = round(sum(load_components) / len(load_components), 1)
        center["grid_signal_label"] = GRID_SIGNAL_LABELS.get(center["grid_signal"], center["grid_signal"])
        domestic = sum(1 for s in nodes if s["chip_arch"] in {"ascend", "kunpeng", "hygon", "phytium"})
        center["domestic_ratio"] = round(100.0 * domestic / len(nodes), 1) if nodes else (
            82.0 if center["id"] == "guizhou" else 74.0 if center["id"] == "jidi" else 68.0
        )

    businesses = {}
    for row in allocations:
        entry = businesses.setdefault(row["business"], {
            "name": row["business"],
            "security_zone": row["security_zone"],
            "allocations": {},
        })
        entry["allocations"][row["center_id"]] = round(row["weight"], 1)

    return {
        "time": at,
        "centers": centers,
        "links": links,
        "businesses": list(businesses.values()),
        "provinces": PROVINCES_BY_ZONE,
        "dispatches": dispatches,
    }


def _find_link(links, a, b):
    for link in links:
        if {link["source_id"], link["target_id"]} == {a, b}:
            return link
    return None


def recommend_dispatch(store, db, business=None, source_center=None, strategy="balanced", shift_pct=25.0):
    snap = topology_snapshot(store, db)
    centers = {c["id"]: c for c in snap["centers"]}
    links = snap["links"]
    weights = STRATEGY_WEIGHTS.get(strategy, STRATEGY_WEIGHTS["balanced"])
    shift_pct = max(5.0, min(50.0, float(shift_pct)))

    target_businesses = snap["businesses"]
    if business:
        target_businesses = [b for b in target_businesses if b["name"] == business]
    candidates = []

    for biz in target_businesses:
        zone = biz["security_zone"]
        alloc = biz["allocations"]
        sources = [source_center] if source_center and source_center in alloc else list(alloc.keys())
        for src_id in sources:
            src_weight = alloc.get(src_id, 0.0)
            if src_weight < 15.0:
                continue
            actual_shift = min(shift_pct, round(src_weight - 10.0, 1))
            if actual_shift < 5.0:
                continue
            src = centers[src_id]
            for dst_id, dst in centers.items():
                if dst_id == src_id:
                    continue
                if zone not in dst["zones"]:
                    continue  # Strict South Grid security zone boundary (e.g., V区 only on 棠下/基地)
                link = _find_link(links, src_id, dst_id)
                if not link or link["status"] != "online":
                    continue

                load_delta = actual_shift * 0.42
                src_after = max(12.0, round(src["composite_load"] - load_delta, 1))
                dst_after = min(98.0, round(dst["composite_load"] + load_delta * 0.85, 1))
                if dst_after > 90.0:
                    continue

                # 1. Load balance score (0..100)
                load_relief = (src["composite_load"] - dst["composite_load"])
                load_score = max(0.0, min(100.0, 52.0 + load_relief * 1.15 - max(0.0, dst_after - 70.0) * 2.0))

                # 2. Electro-computing / green energy score (0..100)
                green_diff = dst["green_ratio"] - src["green_ratio"]
                price_diff = (src["elec_price"] - dst["elec_price"]) * 50.0
                pue_diff = (src["pue"] - dst["pue"]) * 80.0
                signal_bonus = 0.0
                if src["grid_signal"] == "peak_shaving":
                    signal_bonus += 18.0
                if dst["grid_signal"] == "valley_filling":
                    signal_bonus += 16.0
                if dst["grid_signal"] == "peak_shaving":
                    signal_bonus -= 28.0
                energy_score = max(0.0, min(100.0, 45.0 + green_diff * 0.6 + price_diff + pue_diff + signal_bonus))

                # 3. Network latency & bandwidth headroom score (0..100)
                rtt = float(link["rtt_ms"])
                bw_headroom = max(0.0, 100.0 - float(link["utilization"]))
                latency_score = max(0.0, min(100.0, 96.0 - rtt * 2.2 - max(0.0, 40.0 - bw_headroom) * 0.8))

                total_score = round(
                    weights["load"] * load_score +
                    weights["energy"] * energy_score +
                    weights["latency"] * latency_score,
                    1,
                )

                green_gain = round((dst["green_ratio"] - src["green_ratio"]) * (actual_shift / 100.0), 1)
                cost_base = max(0.1, src["elec_price"] * src["pue"])
                cost_target = dst["elec_price"] * dst["pue"]
                energy_saving = round(((cost_base - cost_target) / cost_base) * actual_shift, 1)
                latency_delta = round(rtt * (actual_shift / 100.0), 2)

                after_alloc = dict(alloc)
                after_alloc[src_id] = round(src_weight - actual_shift, 1)
                after_alloc[dst_id] = round(after_alloc.get(dst_id, 0.0) + actual_shift, 1)

                reasons = []
                if src["grid_signal"] == "peak_shaving":
                    reasons.append(f"{src['short_name']}中心处于电网削峰响应期")
                if dst["green_ratio"] > src["green_ratio"] + 10:
                    reasons.append(f"{dst['short_name']}绿电占比达 {dst['green_ratio']:.0f}%（PUE {dst['pue']:.2f}）")
                if src["composite_load"] > dst["composite_load"] + 5:
                    reasons.append(f"{src['short_name']}综合负载 {src['composite_load']:.1f}% 高于{dst['short_name']}（{dst['composite_load']:.1f}%）")
                reasons.append(f"满足 {zone} 安全分区合规约束，骨干链路时延 {rtt:.1f}ms")

                candidates.append({
                    "business": biz["name"],
                    "security_zone": zone,
                    "source_center": src_id,
                    "source_name": src["name"],
                    "target_center": dst_id,
                    "target_name": dst["name"],
                    "path": f"{src['short_name']} → {dst['short_name']}",
                    "link_id": link["id"],
                    "shift_pct": actual_shift,
                    "strategy": strategy,
                    "score": total_score,
                    "breakdown": {
                        "load": round(load_score, 1),
                        "energy": round(energy_score, 1),
                        "latency": round(latency_score, 1),
                    },
                    "before_weights": alloc,
                    "after_weights": after_alloc,
                    "impact": {
                        "source_load_before": src["composite_load"],
                        "source_load_after": src_after,
                        "target_load_before": dst["composite_load"],
                        "target_load_after": dst_after,
                        "latency_delta_ms": latency_delta,
                        "link_rtt_ms": rtt,
                        "green_gain_pct": green_gain,
                        "energy_saving_pct": energy_saving,
                    },
                    "rationale": "；".join(reasons) + "。",
                })

    candidates.sort(key=lambda item: item["score"], reverse=True)
    return {"strategy": strategy, "recommendations": candidates[:6]}


def execute_dispatch(store, db, business, source_center, target_center, shift_pct, strategy="balanced", actor=""):
    rec_bundle = recommend_dispatch(store, db, business=business, source_center=source_center,
                                    strategy=strategy, shift_pct=shift_pct)
    plan = next((item for item in rec_bundle["recommendations"]
                 if item["source_center"] == source_center and item["target_center"] == target_center), None)
    if not plan:
        raise ValueError("该跨中心调度路径不符合安全分区或负载余量约束，请重新评估")

    at = now()
    plan_id = uid()
    zone = plan["security_zone"]
    for center_id, weight in plan["after_weights"].items():
        existing = db.execute(
            "SELECT id FROM business_allocations WHERE business=? AND center_id=?", (business, center_id)
        ).fetchone()
        if existing:
            db.execute("UPDATE business_allocations SET weight=?,updated=? WHERE id=?", (weight, at, existing["id"]))
        else:
            db.execute(
                "INSERT INTO business_allocations(id,business,security_zone,center_id,weight,updated) VALUES(?,?,?,?,?,?)",
                (f"{business}-{center_id}-{plan_id[:4]}", business, zone, center_id, weight, at),
            )

    # Reflect power and backbone link adjustment proportionally
    delta_kw = round(plan["shift_pct"] * 6.5, 1)
    db.execute("UPDATE centers SET power_used_kw=MAX(400, power_used_kw-?), updated=? WHERE id=?",
               (delta_kw, at, source_center))
    db.execute("UPDATE centers SET power_used_kw=MIN(power_cap_kw, power_used_kw+?), updated=? WHERE id=?",
               (round(delta_kw * 0.88, 1), at, target_center))
    db.execute("UPDATE center_links SET utilization=MIN(95, utilization+?), updated=? WHERE id=?",
               (round(plan["shift_pct"] * 0.25, 1), at, plan["link_id"]))

    db.execute(
        """INSERT INTO dispatch_plans
           (id,business,security_zone,source_center,target_center,shift_pct,strategy,score,status,
            before_weights,after_weights,metrics_impact,rationale,actor,created,updated)
           VALUES(?,?,?,?,?,?,?,?,'completed',?,?,?,?,?,?,?)""",
        (
            plan_id, business, zone, source_center, target_center, plan["shift_pct"], strategy, plan["score"],
            json.dumps(plan["before_weights"], ensure_ascii=False),
            json.dumps(plan["after_weights"], ensure_ascii=False),
            json.dumps(plan["impact"], ensure_ascii=False),
            plan["rationale"], actor, at, at,
        ),
    )
    audit(
        db, "operation", "执行跨中心智能调度",
        f"{business}（{zone}）：{plan['path']} 迁移 {plan['shift_pct']:.0f}% 负载",
        actor=actor,
    )
    return {"id": plan_id, "status": "completed", **plan}


def rollback_dispatch(db, plan_id, actor=""):
    row = db.execute("SELECT * FROM dispatch_plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        raise KeyError("调度记录不存在")
    if row["status"] != "completed":
        raise ValueError("仅支持回滚已完成的调度记录")
    at = now()
    before_weights = json.loads(row["before_weights"])
    for center_id, weight in before_weights.items():
        db.execute(
            "UPDATE business_allocations SET weight=?,updated=? WHERE business=? AND center_id=?",
            (weight, at, row["business"], center_id),
        )
    # Remove any newly created center allocation that wasn't present before
    db.execute(
        "DELETE FROM business_allocations WHERE business=? AND center_id NOT IN (%s)" %
        ",".join("?" for _ in before_weights),
        (row["business"], *before_weights.keys()),
    )
    delta_kw = round(row["shift_pct"] * 6.5, 1)
    db.execute("UPDATE centers SET power_used_kw=MIN(power_cap_kw, power_used_kw+?), updated=? WHERE id=?",
               (delta_kw, at, row["source_center"]))
    db.execute("UPDATE centers SET power_used_kw=MAX(400, power_used_kw-?), updated=? WHERE id=?",
               (round(delta_kw * 0.88, 1), at, row["target_center"]))
    db.execute(
        """UPDATE center_links SET utilization=MAX(5, utilization-?), updated=?
           WHERE (source_id=? AND target_id=?) OR (source_id=? AND target_id=?)""",
        (round(row["shift_pct"] * 0.25, 1), at,
         row["source_center"], row["target_center"], row["target_center"], row["source_center"]),
    )
    db.execute("UPDATE dispatch_plans SET status='rolled_back', updated=? WHERE id=?", (at, plan_id))
    audit(
        db, "operation", "回滚跨中心调度",
        f"{row['business']}：恢复 {row['source_center']} ↔ {row['target_center']} 原配比",
        actor=actor,
    )
    return {"id": plan_id, "status": "rolled_back"}
