import json
import math
import random

from .store import audit, digest, now, uid

# (name, address, role, zone, cpu, mem, disk, device_type, chip_arch, center_id, security_zone, business, gpu_util, gpu_mem, power_w, temp_c, rtt_ms)
ASSETS = [
    ("tx-grid-app-01", "10.10.1.101", "核心应用", "棠下中心", 84.6, 76.2, 58.3, "cpu", "kunpeng", "tangxia", "IV区", "电网管理平台", None, None, 210.0, 48.0, 1.2),
    ("tx-95598-web-01", "10.10.1.102", "客服门户", "棠下中心", 79.4, 72.8, 51.2, "cpu", "hygon", "tangxia", "IV区", "95598", None, None, 195.0, 46.0, 1.5),
    ("tx-csg-online-01", "10.10.1.103", "互联网门户", "棠下中心", 66.8, 64.5, 49.0, "cpu", "x86", "tangxia", "V区", "南网在线", None, None, 185.0, 44.0, 1.9),
    ("tx-ascend-ai-01", "10.10.1.201", "智算推理", "棠下中心", 71.2, 81.4, 62.5, "gpu", "ascend", "tangxia", "IV区", "电网管理平台", 88.5, 83.2, 345.0, 68.0, 1.1),
    ("tx-iot-gw-01", "10.10.1.250", "骨干接入网关", "棠下中心", 52.3, 48.1, 34.0, "network", "kunpeng", "tangxia", "III区", "统一物联网", None, None, 140.0, 41.0, 1.4),
    ("jd-grid-app-01", "10.20.1.101", "核心应用", "基地中心", 58.2, 62.4, 53.1, "cpu", "kunpeng", "jidi", "IV区", "电网管理平台", None, None, 175.0, 43.0, 2.1),
    ("jd-95598-web-01", "10.20.1.102", "客服门户", "基地中心", 53.6, 58.9, 47.5, "cpu", "hygon", "jidi", "IV区", "95598", None, None, 168.0, 42.0, 2.3),
    ("jd-csg-online-01", "10.20.1.103", "互联网门户", "基地中心", 49.1, 51.3, 44.8, "cpu", "phytium", "jidi", "V区", "南网在线", None, None, 155.0, 40.0, 2.6),
    ("jd-gpu-infer-01", "10.20.1.201", "智算推理", "基地中心", 44.8, 63.0, 56.2, "gpu", "nvidia", "jidi", "IV区", "95598", 54.0, 61.5, 265.0, 59.0, 2.0),
    ("jd-standby-01", "10.20.1.111", "弹性备用节点", "基地中心", 22.4, 31.8, 29.6, "cpu", "kunpeng", "jidi", "IV区", "电网管理平台", None, None, 110.0, 36.0, 2.2),
    ("gz-grid-app-01", "10.30.1.101", "核心应用", "贵州中心", 31.5, 42.6, 38.4, "cpu", "kunpeng", "guizhou", "IV区", "电网管理平台", None, None, 145.0, 35.0, 14.5),
    ("gz-iot-core-01", "10.30.1.102", "物联汇聚", "贵州中心", 35.8, 46.2, 41.0, "cpu", "hygon", "guizhou", "III区", "统一物联网", None, None, 150.0, 36.0, 14.8),
    ("gz-ascend-train-01", "10.30.1.201", "智算训练", "贵州中心", 28.4, 49.0, 46.5, "gpu", "ascend", "guizhou", "IV区", "电网管理平台", 38.2, 44.0, 290.0, 52.0, 14.6),
    ("gz-backbone-rt-01", "10.30.1.250", "广域核心路由", "贵州中心", 26.2, 34.5, 28.0, "network", "kunpeng", "guizhou", "III区", "统一物联网", None, None, 130.0, 34.0, 14.2),
    ("gz-backup-01", "10.30.1.199", "容灾归档", "贵州中心", 18.2, 24.1, 44.4, "cpu", "phytium", "guizhou", "IV区", "电网管理平台", None, None, 95.0, 33.0, 15.1),
]
CLUSTERS = [
    ("grid-platform", "电网管理平台集群（IV区）", "承载网省电网核心调度与业务管理", [0, 5, 9, 10], 2),
    ("csg-95598", "95598 客服集群（IV区）", "承载全网供电服务热线与工单系统", [1, 6], 1),
    ("csg-online", "南网在线集群（V区）", "面向公众互联网的高并发服务入口", [2, 7], 1),
]


def seed(store):
    at = now()
    store.settings.clusters = [
        {"id": key, "name": name, "description": desc, "slots": {ASSETS[i][1]: "" for i in indices},
         "min_members": minimum}
        for key, name, desc, indices, minimum in CLUSTERS
    ]
    with store.connect(write=True) as db:
        if db.execute("SELECT 1 FROM servers LIMIT 1").fetchone():
            old = db.execute("SELECT observed FROM servers WHERE id='demo-0'").fetchone()
            if old:
                delta = at - old[0]
                db.execute("""UPDATE servers SET observed=observed+?,
                              maintenance=CASE WHEN maintenance>0 THEN maintenance+? ELSE 0 END
                              WHERE id GLOB 'demo-*'""", (delta, delta))
                if abs(delta) >= 1800:
                    db.execute("DELETE FROM metrics WHERE server_id GLOB 'demo-*'")
                    populate_metrics(db, at)
            return
        for i, item in enumerate(ASSETS):
            (name, address, role, zone, cpu, memory, disk,
             device_type, chip_arch, center_id, security_zone, business,
             gpu_util, gpu_mem, power_w, temp_c, rtt_ms) = item
            observed = at - store.settings.offline - 300 if i == 14 else at
            maintenance = at + 7200 if i == 9 else 0
            platform_label = "openEuler 22.03 LTS (ARM64)" if chip_arch in {"kunpeng", "phytium", "ascend"} else "Kylin V10 SP3 (x86_64)"
            db.execute("""INSERT INTO servers(
                id,name,address,role,zone,token,created,maintenance,observed,
                hostname,platform,cpu,memory,disk,rx_bps,tx_bps,uptime,
                device_type,chip_arch,center_id,security_zone,business,
                gpu_util,gpu_mem,power_w,temp_c,rtt_ms)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (f"demo-{i}", name, address, role, zone, digest(uid()), at - 86400 * 8 + i,
                 maintenance, observed, name, platform_label, cpu, memory, disk,
                 450000 + i * 92000, 220000 + i * 31000, 520000,
                 device_type, chip_arch, center_id, security_zone, business,
                 gpu_util, gpu_mem, power_w, temp_c, rtt_ms))
        populate_metrics(db, at)
        for metric, title, threshold, i in (
            ("cpu", "CPU 负载过高", 85, 0),
            ("memory", "内存使用率过高", 85, 3),
            ("disk", "磁盘容量告警", 90, 3),
            ("offline", "节点采集离线", 1, 14),
        ):
            db.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,1)", (metric, title, metric, threshold, 0, "[]"))
            if i in (0, 14):
                db.execute("""INSERT INTO alerts(id,rule_id,server_id,message,opened,acknowledged)
                              VALUES(?,?,?,?,?,?)""",
                           (uid(), metric, f"demo-{i}", f"{ASSETS[i][0]} · {title}", at - (i + 1) * 180, None))
        for key, _, _, indices, _ in CLUSTERS:
            states = {ASSETS[i][1]: "standby" if i == 9 else "ready" for i in indices}
            db.execute("INSERT INTO cluster_status VALUES(?,?,?,NULL)", (key, json.dumps(states), at))
        for title, detail in (
            ("3+1+X 算网拓扑已同步", "棠下 · 基地 · 贵州 三大中心 15 个示范节点"),
            ("电算协同信号接入", "棠下中心进入削峰响应期，贵州中心绿电占比 88%"),
            ("态势预测预警", "tx-grid-app-01 CPU 持续攀升，建议提前跨中心分流"),
        ):
            audit(db, "system", title, detail, actor="系统")


def populate_metrics(db, at):
    rng = random.Random(21)
    # 60 buckets over last 6 hours (6-minute step) so both 1h/6h/24h charts and forecast have smooth trends
    for j in range(1, 61):
        base = j / 60.0
        ts = at - (60 - j) * 360
        for i, item in enumerate(ASSETS[:-1]):
            center_id = item[9]
            if center_id == "tangxia":
                # Rising trend on Tangxia to showcase proactive forecast threshold alerts!
                cpu = min(96.0, item[4] - 24.0 + base * 26.0 + math.sin(j * 0.45) * 2.2 + rng.uniform(-1.5, 1.5))
                memory = min(94.0, item[5] - 12.0 + base * 13.0 + rng.uniform(-1.0, 1.0))
            elif center_id == "jidi":
                cpu = max(12.0, item[4] - 6.0 + base * 7.0 + math.sin(j * 0.55) * 3.0 + rng.uniform(-1.5, 1.5))
                memory = max(18.0, item[5] - 4.0 + base * 5.0 + rng.uniform(-1.0, 1.0))
            else:
                cpu = max(10.0, item[4] - 2.0 + math.sin(j * 0.4) * 2.5 + rng.uniform(-1.2, 1.2))
                memory = max(15.0, item[5] - 2.0 + math.sin(j * 0.3) * 1.8 + rng.uniform(-1.0, 1.0))
            disk = max(12.0, min(95.0, item[6] - 1.5 + base * 1.5))
            db.execute("INSERT INTO metrics VALUES(?,?,?,?,?)",
                       (f"demo-{i}", ts, round(cpu, 1), round(memory, 1), round(disk, 1)))
