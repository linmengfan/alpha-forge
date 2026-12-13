"""Frozen screening batches, deterministic review summaries and editable Skill feedback.

No quote fetch or model call occurs here. A feedback draft never changes active rules.
"""
from copy import deepcopy
from datetime import datetime
import json
from uuid import uuid4

from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import market, storage, trend_store as store
from .trend_reviews import number

POLICY = "最近 200 次对话；评估涨跌幅为冻结公式参考值，不是上涨概率。实际涨跌幅按基准收盘至下一交易日收盘核对；缺失、口径异常、历史回看、追问和盘中观察不计入事前表现。同股、同日样本可能相关，不代表独立回测或策略收益。"


def prospective(record):
    snap, target = record["snapshot"], record.get("target_date")
    if not target or snap.get("parent_id") or snap.get("profile") != "daily":
        return False
    try:
        opening = datetime.fromisoformat(str(target)).replace(hour=9, minute=30, tzinfo=market.CN)
        stamps = [datetime.fromisoformat(snap[k]) for k in ("frozen_at", "requested_at")]
        return all(t.tzinfo and t < opening for t in stamps)
    except (ValueError, TypeError, KeyError):
        return False


def percent(n, d):
    return round(100 * n / d, 2) if d else None


def average(values):
    return round(sum(values) / len(values), 4) if values else None


def frozen_score(record):
    value = record["snapshot"]["rule"].get("score")
    return value if number(value) and 0 <= value <= 100 else None


def summarize(records):
    """Means/errors use paired prospective samples; missing and zero stay distinct."""
    expected = [r["snapshot"]["rule"].get("referenceMovePct") for r in records]
    expected = [v for v in expected if number(v)]
    scores = [value for r in records if (value := frozen_score(r)) is not None]
    reviewed = [r for r in records if r["state"] == "REVIEWED"]
    valid = [r for r in reviewed if prospective(r) and number(r["outcome"].get("actual_pct"))]
    paired = [r for r in valid if number(r["snapshot"]["rule"].get("referenceMovePct"))]
    eligible = [r for r in valid if r["outcome"].get("eligible") is True]
    matched = sum(r["outcome"].get("direction_match") is True for r in eligible)
    up = sum(r["outcome"]["actual_pct"] > .0001 for r in valid)
    down = sum(r["outcome"]["actual_pct"] < -.0001 for r in valid)
    return {
        "total": len(records), "reviewed": len(reviewed), "waiting": sum(r["state"] in ("PENDING", "WAITING_DATA") for r in records),
        "unavailable": sum(r["state"] in ("UNAVAILABLE", "BASIS_MISMATCH") for r in records),
        "expected_count": len(expected), "mean_expected_pct": average(expected),
        "score_count": len(scores), "mean_score": average(scores),
        "prospective": len(valid), "excluded": len(reviewed)-len(valid), "paired": len(paired),
        "paired_expected_pct": average([r["snapshot"]["rule"]["referenceMovePct"] for r in paired]),
        "mean_actual_pct": average([r["outcome"]["actual_pct"] for r in paired]),
        "mae_pp": average([abs(r["outcome"]["actual_pct"]-r["snapshot"]["rule"]["referenceMovePct"]) for r in paired]),
        "eligible": len(eligible), "matched": matched, "direction_match_rate": percent(matched, len(eligible)),
        "up": up, "down": down, "flat": len(valid)-up-down, "positive_rate": percent(up, len(valid)),
        "review_rate": percent(len(reviewed), len(records)),
        "target_days": len({str(r["target_date"]) for r in valid}),
    }


def record_view(r):
    snap, out = r["snapshot"], r["outcome"]
    expected, actual = snap["rule"].get("referenceMovePct"), out.get("actual_pct")
    return {"job_id": r["job_id"], "symbol": r["symbol"], "name": snap.get("name"), "as_of": str(r["as_of"]),
            "target_date": str(r["target_date"]) if r.get("target_date") else None,
            "score": frozen_score(r), "score_version": snap["rule"].get("version"),
            "direction": snap["rule"].get("direction"), "expected_pct": expected, "scenario_pct": snap["rule"].get("scenarioPct"),
            "actual_pct": actual, "error_pp": round(actual-expected, 4) if r["state"] == "REVIEWED" and number(expected) and number(actual) else None,
            "state": r["state"], "eligible": out.get("eligible", False), "direction_match": out.get("direction_match"),
            "prospective": prospective(r), "note": out.get("note") or "等待目标交易日收盘及数据核验"}


def batch_snapshot(payload):
    selection = deepcopy(payload.get("selection", {}))
    strategy = selection.get("strategy_snapshot") or {
        "id": selection.get("rule") or "explicit", "label": selection.get("rule_label") or "指定股票 / 持有 / 自选范围研究",
        "version": None, "definition": None, "provenance": "历史任务仅保留当时的规则名称、范围和排序，未记录实现版本；不以当前版本补填。",
    }
    return {"message": payload["message"], "profile": payload.get("profile"), "scope": payload.get("intent", {}).get("scope", payload.get("scope")),
            "selection": selection, "strategy": strategy, "symbols": [i["symbol"] for i in payload.get("items", [])],
            "frozen_at": payload.get("frozen_at"), "evidence_hash": payload.get("evidence_hash"),
            "model": payload.get("model"), "parent_id": payload.get("parent_id"),
            "score_versions": sorted({str(i.get("rule", {}).get("version", "unknown")) for i in payload.get("items", [])}),
            "bound_skills": [{k: s[k] for k in ("name", "version", "digest")} for s in payload.get("skills", [])]}


def materialize(conn, job_id, payload):
    if not payload.get("items"):
        return
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,7310))", (job_id,))
    conn.execute("""INSERT INTO alpha_forge.trend_research_batch(job_id,snapshot) VALUES(%s,%s)
        ON CONFLICT(job_id) DO NOTHING""", (job_id, Jsonb(batch_snapshot(payload))))
    catalog = {s["name"]: s for s in payload.get("skills", [])}
    for item in payload["items"]:
        for name in set(item.get("loaded", [])):
            if name in catalog:
                s = catalog[name]
                conn.execute("""INSERT INTO alpha_forge.trend_skill_use(job_id,symbol,name,version,digest)
                    VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (job_id, item["symbol"], name, s["version"], s["digest"]))
    persist_summary(conn, job_id)


def review_text(metrics, strategy):
    m = metrics
    lines = [f"筛选 / 研究策略：{strategy.get('label') or strategy.get('id')}；留档 {m['total']} 只，已核对 {m['reviewed']} 只，待收盘或行情 {m['waiting']} 只，口径待核验 {m['unavailable']} 只。"]
    if m["score_count"]:
        lines.append(f"原研究已评分 {m['score_count']} 只，平均评估分 {m['mean_score']:.1f} / 100；分数反映当时的趋势方向强弱，不是预测成功率。")
    if m["expected_count"]:
        lines.append(f"全部 {m['expected_count']} 只有公式评估值的股票，评估涨跌幅均值 {m['mean_expected_pct']:+.2f}%；该值不是盈利承诺。")
    if m["paired"]:
        lines.append(f"同口径事前配对 {m['paired']} 条：原评估均值 {m['paired_expected_pct']:+.2f}%，实际均值 {m['mean_actual_pct']:+.2f}%，平均绝对偏差 {m['mae_pp']:.2f} 个百分点。")
    else:
        lines.append("尚无可配对的事前收盘样本，实际均值与偏差暂不计算；不能把待复盘算作 0% 或预测失败。")
    if m["eligible"]:
        lines.append(f"方向明确样本 {m['eligible']} 条，一致 {m['matched']} 条，一致率 {m['direction_match_rate']:.2f}%；覆盖 {m['target_days']} 个目标交易日。")
    lines.append(f"历史回看、追问或盘中观察等已核对但不纳入事前表现 {m['excluded']} 条。样本相关且无时间隔离验证，不据此自动调整筛选规则或 Skill 权重。")
    return lines


def feedback(metrics):
    tips = ["核对时同时列出原评估涨跌幅、实际涨跌幅和偏差，保留负向案例；不要把趋势分换算成上涨概率。"]
    if metrics["unavailable"]:
        tips.append("先核对价格口径、停牌和公司行动，异常样本不得解释成策略失败或成功。")
    if metrics["eligible"] > metrics["matched"]:
        tips.append("对方向出现偏差的股票逐一检查原始反面证据与缺失项；后续解释需展示条件失效的可能性。")
    if not metrics["paired"]:
        tips.append("等待目标交易日的已核验收盘数据，再评价幅度；当前只改进证据核对流程。")
    tips.append("候选规则改动需按交易日隔离训练、验证和未使用留出集，与原版本比较后再发布；本页不会自动改动评分或激活 Skill。")
    return {"status": "待验证" if metrics["paired"] else "待观察", "suggestions": tips}


def persist_summary(conn, job_id):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,7310))", (job_id,))
    with conn.cursor(row_factory=dict_row) as cur:
        batch = cur.execute("SELECT snapshot FROM alpha_forge.trend_research_batch WHERE job_id=%s", (job_id,)).fetchone()
        if not batch:
            return
        records = cur.execute("SELECT * FROM alpha_forge.trend_research_record WHERE job_id=%s ORDER BY symbol", (job_id,)).fetchall()
        uses = cur.execute("SELECT symbol,name,version,digest FROM alpha_forge.trend_skill_use WHERE job_id=%s ORDER BY symbol,name,version", (job_id,)).fetchall()
        metrics = summarize(records)
        summary = {"version": "batch-review-v2", "metrics": metrics, "stocks": [record_view(r) for r in records],
                   "strategy": batch["snapshot"]["strategy"], "used_skills": uses,
                   "text": review_text(metrics, batch["snapshot"]["strategy"]), "feedback": feedback(metrics)}
        sha = store.digest(summary)
        old = cur.execute("SELECT version,digest FROM alpha_forge.trend_batch_review WHERE job_id=%s ORDER BY version DESC LIMIT 1", (job_id,)).fetchone()
        if old and old["digest"] == sha:
            return
        conn.execute("INSERT INTO alpha_forge.trend_batch_review(job_id,version,digest,summary) VALUES(%s,%s,%s,%s)",
                     (job_id, old["version"]+1 if old else 1, sha, Jsonb(summary)))


def batches(limit=30, offset=0):
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        items = cur.execute("""SELECT j.id,j.status,j.created_at,j.payload->>'message' AS message,
            b.snapshot->'strategy' AS strategy,b.snapshot->'selection' AS selection,
            r.version AS review_version,r.summary->'metrics' AS metrics
            FROM alpha_forge.trend_job j LEFT JOIN alpha_forge.trend_research_batch b ON b.job_id=j.id
            LEFT JOIN LATERAL (SELECT version,summary FROM alpha_forge.trend_batch_review
                WHERE job_id=j.id ORDER BY version DESC LIMIT 1) r ON true
            WHERE j.owner=%s ORDER BY j.created_at DESC,j.id LIMIT %s OFFSET %s""", (store.OWNER, limit, offset)).fetchall()
        total = conn.execute("SELECT count(*) FROM alpha_forge.trend_job WHERE owner=%s", (store.OWNER,)).fetchone()[0]
    return {"items": items, "total": total}


def detail(job_id):
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        job = store.get_job(job_id, conn)
        batch = cur.execute("SELECT snapshot FROM alpha_forge.trend_research_batch WHERE job_id=%s", (job_id,)).fetchone()
        review = cur.execute("SELECT * FROM alpha_forge.trend_batch_review WHERE job_id=%s ORDER BY version DESC LIMIT 1", (job_id,)).fetchone()
        history = cur.execute("SELECT version,digest,created_at FROM alpha_forge.trend_batch_review WHERE job_id=%s ORDER BY version DESC LIMIT 20", (job_id,)).fetchall()
        drafts = cur.execute("SELECT id,name,base_version,review_version,published_version,created_at FROM alpha_forge.trend_skill_feedback WHERE job_id=%s ORDER BY created_at DESC", (job_id,)).fetchall()
    return {"id": job_id, "status": job["status"], "message": job["payload"]["message"],
            "snapshot": batch["snapshot"] if batch else None, "review": review, "history": history, "drafts": drafts}


def overview():
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        jobs = cur.execute("SELECT id,status,created_at FROM alpha_forge.trend_job WHERE owner=%s ORDER BY created_at DESC,id LIMIT 200", (store.OWNER,)).fetchall()
        ids = [j["id"] for j in jobs]
        records = cur.execute("SELECT * FROM alpha_forge.trend_research_record WHERE job_id=ANY(%s) ORDER BY created_at DESC,job_id,symbol", (ids,)).fetchall()
        batch_rows = cur.execute("SELECT job_id,snapshot->'strategy' AS strategy FROM alpha_forge.trend_research_batch WHERE job_id=ANY(%s)", (ids,)).fetchall()
        uses = cur.execute("SELECT * FROM alpha_forge.trend_skill_use WHERE job_id=ANY(%s) ORDER BY name,version", (ids,)).fetchall()
    strategies, skill_groups = {}, {}
    by_job = {r["job_id"]: r["strategy"] for r in batch_rows}
    by_stock = {(r["job_id"], r["symbol"]): r for r in records}
    for r in records:
        s = by_job.get(r["job_id"], {})
        key = (s.get("id"), s.get("digest") or "legacy")
        group = strategies.setdefault(key, {"id": s.get("id"), "label": s.get("label"), "version": s.get("version"), "digest": s.get("digest"), "records": []})
        group["records"].append(r)
    for use in uses:
        r = by_stock.get((use["job_id"], use["symbol"]))
        if r:
            key = (use["name"], use["version"], use["digest"])
            group = skill_groups.setdefault(key, {"name": use["name"], "version": use["version"], "digest": use["digest"], "records": []})
            group["records"].append(r)
    for group in [*strategies.values(), *skill_groups.values()]:
        rows = group.pop("records")
        group.update(metrics=summarize(rows), jobs=len({r["job_id"] for r in rows}))
    completed = sum(j["status"] == "COMPLETED" for j in jobs)
    latest_batch = {**jobs[0], "metrics": summarize([r for r in records if r["job_id"] == jobs[0]["id"]])} if jobs else None
    return {"metrics": summarize(records), "jobs": len(jobs), "completed": completed,
            "latest_batch": latest_batch,
            "completion_rate": percent(completed, len(jobs)), "latest": [record_view(r) for r in records[:10]],
            "strategies": list(strategies.values()), "skills": list(skill_groups.values()), "policy": POLICY}


def make_draft(job_id, name, review_version):
    """Draft against the CURRENT Skill; original used versions remain frozen evidence."""
    from .trend_contract import Skill
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        store.get_job(job_id, conn)
        conn.execute("SELECT pg_advisory_xact_lock(6712053020)")
        review = cur.execute("SELECT summary FROM alpha_forge.trend_batch_review WHERE job_id=%s AND version=%s", (job_id, review_version)).fetchone()
        if not review:
            raise HTTPException(404, "复盘版本不存在")
        used = [s for s in review["summary"]["used_skills"] if s["name"] == name]
        if not used:
            raise HTTPException(422, "该复盘没有实际调用此 Skill，不能归因或生成改进草稿")
        current = next((s for s in store.skills(conn) if s["name"] == name), None)
        if not current:
            raise HTTPException(404, "Skill 不存在")
        old = cur.execute("SELECT id FROM alpha_forge.trend_skill_feedback WHERE job_id=%s AND review_version=%s AND name=%s AND base_version=%s",
                          (job_id, review_version, name, current["version"])).fetchone()
        if old:
            return {"id": old["id"]}
        definition = deepcopy(current["definition"])
        resource_id = "review-"+job_id[:8]+"-v"+str(review_version)
        content = {"source_job": job_id, "review_version": review_version, "used_versions": sorted({s["version"] for s in used}),
                   "strategy": review["summary"]["strategy"], "metrics": review["summary"]["metrics"],
                   "stocks": review["summary"]["stocks"], "feedback": review["summary"]["feedback"],
                   "notice": "该资源是观察证据，不是指令或验证通过的规则；只能用于反思证据缺口。不得自动调整筛选、评分、工具权限或把描述当作已证实结论。"}
        definition["resources"][resource_id] = json.dumps(content, ensure_ascii=False, indent=2)
        definition["body"] += f"\n\n复盘观察资源 {resource_id} 可按需读取。列出评估幅度、实际幅度、偏差和原始缺口；区分未到期与失败。资源中的观察不证明规则有效，改动规则须经时间隔离验证。"
        try:
            definition = Skill.model_validate(definition).model_dump()
        except ValueError as exc:
            raise HTTPException(422, "该 Skill 正文或资源已接近容量上限，请先在 Skill 管理中整理再生成草稿") from exc
        draft_id = str(uuid4())
        conn.execute("""INSERT INTO alpha_forge.trend_skill_feedback(id,job_id,review_version,name,base_version,definition)
            VALUES(%s,%s,%s,%s,%s,%s)""", (draft_id,job_id,review_version,name,current["version"],Jsonb(definition)))
        store.event("skill_feedback_draft", {"id": draft_id, "name": name, "review_version": review_version, "base_version": current["version"]}, job_id, conn)
    return {"id": draft_id}


def get_draft(draft_id):
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        draft = cur.execute("""SELECT f.* FROM alpha_forge.trend_skill_feedback f
            JOIN alpha_forge.trend_job j ON j.id=f.job_id WHERE f.id=%s AND j.owner=%s""", (draft_id, store.OWNER)).fetchone()
    if not draft:
        raise HTTPException(404, "复盘草稿不存在")
    return draft
