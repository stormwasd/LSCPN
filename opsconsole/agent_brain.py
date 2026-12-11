import json
import re

import requests

from .forecast import proactive_warnings
from .scheduler import recommend_dispatch, topology_snapshot
from .terminal_assistant import AIConfig, _headers, endpoint_url, is_loopback_url, post_chat_completions

AGENT_INSTRUCTIONS = (
    "你是南方电网分布式多元算力网络智能决策与调度控制系统的全局算网智能体（电算协同与运调专家）。"
    "严格基于提供的实时算力中心状态、广域链路时延、电算指标（PUE/绿电占比/电网削峰填谷信号）、"
    "态势预测预警、活动告警和候选调度方案，用简洁、专业、量化的中文给出态势研判和行动建议。"
    "不要编造数据中不存在的节点或指标。仅可从 candidate_actions 中选择最多 3 条可执行动作 ID。"
)


def _build_context(store, db):
    snap = topology_snapshot(store, db)
    warnings = proactive_warnings(store, db)
    rec = recommend_dispatch(store, db, strategy="balanced", shift_pct=25.0)
    green_rec = recommend_dispatch(store, db, strategy="green_energy", shift_pct=25.0)
    active_alerts = [
        dict(r) for r in db.execute(
            """SELECT a.id, a.message, r.name AS rule_name, s.name AS server_name, s.center_id
               FROM alerts a JOIN rules r ON r.id=a.rule_id JOIN servers s ON s.id=a.server_id
               WHERE a.resolved IS NULL ORDER BY a.opened DESC LIMIT 10"""
        )
    ]

    # Build safe executable action catalog (LLM can only pick IDs from this allowlist!)
    actions = {}
    seen_pairs = set()
    for plan in rec["recommendations"][:3] + green_rec["recommendations"][:2]:
        sig = (plan["business"], plan["source_center"], plan["target_center"])
        if sig in seen_pairs:
            continue
        seen_pairs.add(sig)
        act_id = f"dispatch:{plan['business']}:{plan['source_center']}:{plan['target_center']}"
        actions[act_id] = {
            "id": act_id,
            "kind": "dispatch",
            "title": f"跨中心调度：{plan['business']}（{plan['path']} 迁移 {plan['shift_pct']:.0f}%）",
            "summary": (
                f"综合评分 {plan['score']} · {plan['source_name']}负载 "
                f"{plan['impact']['source_load_before']}%→{plan['impact']['source_load_after']}% · "
                f"绿电增益 {plan['impact']['green_gain_pct']:+.1f}% · 时延变化 +{plan['impact']['latency_delta_ms']}ms"
            ),
            "payload": {
                "business": plan["business"],
                "source_center": plan["source_center"],
                "target_center": plan["target_center"],
                "shift_pct": plan["shift_pct"],
                "strategy": plan["strategy"],
            },
        }
    actions["report:generate"] = {
        "id": "report:generate",
        "kind": "report",
        "title": "生成网省算力巡检快照报告",
        "summary": "归档当前全部通算/智算节点健康状态与指标明细，可导出 Excel。",
        "payload": {},
    }

    return {
        "snapshot": snap,
        "warnings": warnings[:6],
        "alerts": active_alerts,
        "actions": actions,
    }


def _health_score(ctx):
    centers = ctx["snapshot"]["centers"]
    max_load = max((c["composite_load"] for c in centers), default=30.0)
    score = 96.0
    score -= min(25.0, len(ctx["alerts"]) * 4.5)
    score -= min(20.0, len(ctx["warnings"]) * 4.0)
    if max_load > 80:
        score -= (max_load - 80) * 0.9
    if any(c["grid_signal"] == "peak_shaving" for c in centers):
        score -= 4.0
    return round(max(45.0, min(99.0, score)), 1)


def _local_synthesize(ctx, question=""):
    centers = ctx["snapshot"]["centers"]
    warnings = ctx["warnings"]
    alerts = ctx["alerts"]
    actions = ctx["actions"]
    hottest = max(centers, key=lambda c: c["composite_load"])
    greenest = max(centers, key=lambda c: c["green_ratio"])
    peak_centers = [c for c in centers if c["grid_signal"] == "peak_shaving"]

    q = (question or "").strip()
    lines = []
    chosen_ids = []

    if re.search(r"绿电|电算|能耗|削峰|填谷|电价|pue", q, re.IGNORECASE):
        lines.append(
            f"【电算协同分析】当前 {greenest['name']} 绿电占比最高（{greenest['green_ratio']:.0f}%，PUE {greenest['pue']:.2f}，"
            f"电价 ¥{greenest['elec_price']:.2f}/kWh）。"
        )
        if peak_centers:
            names = "、".join(c["short_name"] for c in peak_centers)
            lines.append(f"{names}中心当前处于电网削峰响应状态，建议优先将可跨中心分流的 IV区/III区 业务向贵州绿电中心迁移。")
        for key, act in actions.items():
            if act["kind"] == "dispatch" and act["payload"]["target_center"] == greenest["id"]:
                chosen_ids.append(key)
                if len(chosen_ids) >= 2:
                    break
    elif re.search(r"预测|趋势|风险|未来|瓶颈|预警", q, re.IGNORECASE):
        if warnings:
            lines.append(f"【态势超前预判】未来 2 小时检测到 {len(warnings)} 项潜在越限风险：")
            for w in warnings[:3]:
                lines.append(f"• {w['summary']}（预测置信度 {w['accuracy']}%）")
        else:
            lines.append("【态势超前预判】未来 2 小时各中心资源趋势平稳，暂未预测到明显越限风险。")
    elif re.search(r"95598|电网管理|南网在线|物联网|业务", q, re.IGNORECASE):
        for biz in ctx["snapshot"]["businesses"]:
            if any(token in q for token in (biz["name"], "业务")):
                dist = " / ".join(f"{k}:{v:.0f}%" for k, v in biz["allocations"].items())
                lines.append(f"• {biz['name']}（{biz['security_zone']}）当前分配：{dist}")
                for key, act in actions.items():
                    if act["kind"] == "dispatch" and act["payload"]["business"] == biz["name"] and key not in chosen_ids:
                        chosen_ids.append(key)
    else:
        lines.append(
            f"【全局态势研判】「3+1+X」三大核心中心整体运行可控，当前最高负载位于 {hottest['name']}"
            f"（综合负载 {hottest['composite_load']:.1f}%），{greenest['name']} 绿电余量充足（绿电 {greenest['green_ratio']:.0f}%，综合负载 {greenest['composite_load']:.1f}%）。"
        )
        if alerts:
            lines.append(f"• 当前存在 {len(alerts)} 条活动告警，重点关注：{alerts[0]['message']}。")
        if warnings:
            lines.append(f"• 态势预测发现 {len(warnings)} 项超前风险：{warnings[0]['summary']}。")
        if peak_centers:
            lines.append(f"• 电算协同提示：{'、'.join(c['short_name'] for c in peak_centers)}处于削峰响应期，可通过跨中心选路实现削峰填谷。")

    if not chosen_ids:
        chosen_ids = [k for k, a in actions.items() if a["kind"] == "dispatch"][:2]
    if len(chosen_ids) < 3 and "report:generate" in actions:
        chosen_ids.append("report:generate")

    return "\n".join(lines), [actions[k] for k in chosen_ids if k in actions]


def _model_synthesize(config: AIConfig, ctx, question=""):
    compact_ctx = {
        "question": question or "请对当前南方电网「3+1+X」算力网络做全局态势研判并给出最优电算协同调度建议。",
        "centers": [
            {
                "id": c["id"], "name": c["name"], "composite_load": c["composite_load"],
                "avg_cpu": c["avg_cpu"], "avg_memory": c["avg_memory"], "avg_gpu": c["avg_gpu"],
                "pue": c["pue"], "green_ratio": c["green_ratio"], "elec_price": c["elec_price"],
                "grid_signal": c["grid_signal_label"], "zones": c["zones"], "active_alerts": c["active_alerts"],
            }
            for c in ctx["snapshot"]["centers"]
        ],
        "links": [
            {"path": f"{l['source_id']}<->{l['target_id']}", "rtt_ms": l["rtt_ms"], "utilization": l["utilization"]}
            for l in ctx["snapshot"]["links"]
        ],
        "businesses": ctx["snapshot"]["businesses"],
        "proactive_warnings": [w["summary"] for w in ctx["warnings"][:5]],
        "active_alerts": [a["message"] for a in ctx["alerts"][:5]],
        "candidate_actions": {k: {"title": v["title"], "summary": v["summary"]} for k, v in ctx["actions"].items()},
    }
    url = endpoint_url(config.base_url, config.provider)
    system_prompt = (
        AGENT_INSTRUCTIONS + " 严格只输出一个 JSON 对象，格式如下："
        '{"answer":"简洁专业的中文研判与建议（可分段，不超过600字）","action_ids":["从 candidate_actions 的键中选最多3个"]}'
    )
    if config.provider == "openai_responses":
        payload = {
            "model": config.model, "store": False, "instructions": system_prompt,
            "input": json.dumps(compact_ctx, ensure_ascii=False), "max_output_tokens": 1200,
        }
        with requests.post(url, headers=_headers(config.api_key), json=payload,
                           timeout=(8, 120), allow_redirects=False) as response:
            response.raise_for_status()
            data = response.json()
        text = ""
        for item in data.get("output", []):
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    text += part.get("text", "")
    else:
        payload = {
            "model": config.model, "temperature": 0.2, "max_tokens": 2048,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(compact_ctx, ensure_ascii=False)},
            ],
        }
        data = post_chat_completions(url, _headers(config.api_key), payload, timeout=(8, 120), post_fn=requests.post)
        choices = data.get("choices") or []
        msg = choices[0].get("message") if choices else {}
        text = msg.get("content") or ""
        if isinstance(text, list):
            text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
    raw = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        parsed = json.loads(raw)
    except ValueError:
        start = raw.find("{")
        if start < 0:
            raise ValueError("Invalid JSON") from None
        parsed, _ = json.JSONDecoder().raw_decode(raw, start)
    answer = str(parsed.get("answer", "")).strip()
    ids = parsed.get("action_ids", [])
    if not answer or not isinstance(ids, list):
        raise ValueError("Invalid agent payload")
    valid_actions = [ctx["actions"][k] for k in dict.fromkeys(ids) if isinstance(k, str) and k in ctx["actions"]][:3]
    return answer, valid_actions


def run_agent(store, db, config: AIConfig, question=""):
    ctx = _build_context(store, db)
    health_score = _health_score(ctx)
    use_ai = bool(config and config.enabled and (config.api_key or is_loopback_url(config.base_url)))
    source = "ai" if use_ai else "local"
    notice = None
    failure_kind = None
    if use_ai:
        try:
            answer, chosen = _model_synthesize(config, ctx, question=question)
        except requests.exceptions.Timeout:
            source = "local"
            failure_kind = "timeout"
            notice = "模型响应超时（超过 120 秒），已自动切换为本地算网决策引擎。"
            answer, chosen = _local_synthesize(ctx, question=question)
        except requests.RequestException:
            source = "local"
            failure_kind = "connection"
            notice = "大模型接口暂不可达，已自动切换为本地算网决策引擎。"
            answer, chosen = _local_synthesize(ctx, question=question)
        except Exception:
            source = "local"
            failure_kind = "format"
            notice = "大模型输出格式未满足结构化要求，已自动切换为本地算网决策引擎。"
            answer, chosen = _local_synthesize(ctx, question=question)
    else:
        answer, chosen = _local_synthesize(ctx, question=question)
    return {
        "source": source,
        "model": config.model if source == "ai" else "本地算网决策引擎",
        "notice": notice,
        "failure_kind": failure_kind,
        "health_score": health_score,
        "answer": answer,
        "actions": chosen,
        "warnings": ctx["warnings"],
        "alerts_count": len(ctx["alerts"]),
    }
