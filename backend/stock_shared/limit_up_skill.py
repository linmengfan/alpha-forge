"""Limit-up recommendations driven by a versioned Skill, then checked after the close."""
import json
import logging
import math
from datetime import datetime, time, timedelta

from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.price_limits import is_risk_warning_name, price_limit_pct
from app.services import ai_provider
from . import market, storage, trading_calendar, trend_store as store
from .intraday_board import PREFIX, latest_tape
from .trend_contract import BUILTINS

LOG = logging.getLogger(__name__)
NAME = "limit-up-pick"
DEFAULT_RULES = {
    "objective": "limit_up",
    "minScore": 60,
    "maxDistanceToLimit": 4.0,
    "minAmount": 50_000_000,
    "maxPicks": 8,
    "excludeSt": True,
}
for _builtin in BUILTINS:
    if _builtin["name"] == NAME and not _builtin.get("resources"):
        _builtin["resources"] = {"screen.json": json.dumps(DEFAULT_RULES, ensure_ascii=False)}


def rules_of(definition):
    try:
        raw = json.loads((definition.get("resources") or {}).get("screen.json") or "")
    except (TypeError, json.JSONDecodeError):
        raw = {}
    rules = dict(DEFAULT_RULES)
    if isinstance(raw, dict):
        for key in DEFAULT_RULES:
            if key in raw:
                rules[key] = raw[key]
    rules["minScore"] = int(min(90, max(0, rules["minScore"])))
    rules["maxDistanceToLimit"] = float(min(8, max(1.5, rules["maxDistanceToLimit"])))
    rules["minAmount"] = float(max(0, rules["minAmount"]))
    rules["maxPicks"] = int(min(10, max(1, rules["maxPicks"])))
    rules["excludeSt"] = bool(rules["excludeSt"])
    return rules


def screen(rows, rules, day):
    """Recommend names that can still reach the limit, not every stock already printed there."""
    picks = []
    for row in rows or []:
        symbol, name = row.get("symbol"), row.get("name") or ""
        pct, amount = row.get("pct"), row.get("amount") or 0
        if not symbol or not isinstance(pct, (int, float)) or isinstance(pct, bool) or not math.isfinite(pct):
            continue
        if rules["excludeSt"] and is_risk_warning_name(name):
            continue
        if not isinstance(amount, (int, float)) or isinstance(amount, bool) or not math.isfinite(amount):
            amount = 0
        if amount < rules["minAmount"]:
            continue
        price = row.get("price")
        if not isinstance(price, (int, float)) or isinstance(price, bool) or not math.isfinite(price) or price <= 0:
            continue
        limit = price_limit_pct(symbol, day, is_risk_warning=is_risk_warning_name(name)) * 100
        distance = round(limit - pct, 3)
        if distance < -1.5 or distance > rules["maxDistanceToLimit"]:
            continue
        proximity = 100 * (1 - max(distance, 0) / rules["maxDistanceToLimit"])
        amount_score = min(100, math.log10(max(amount, 1)) * 12)
        score = round(proximity * 0.75 + amount_score * 0.25)
        if score < rules["minScore"]:
            continue
        picks.append({
            "symbol": symbol, "name": name, "pct": pct, "amount": amount, "industry": row.get("industry") or "",
            "limitPct": round(limit, 2), "distance": distance, "score": score, "price": price,
            "already": distance <= 0.2,
            "reason": f"距涨停价 {distance:.2f} 个百分点，成交额 {amount / 1e8:.2f} 亿元，策略分 {score}",
        })
    picks.sort(key=lambda item: (-item["score"], item["distance"], item["symbol"]))
    return picks[:rules["maxPicks"]]


def tighten(rules, reviewed):
    """Only narrow a weak rule. Missing closes are not misses."""
    judged = [row for row in reviewed if row.get("limit_up_hit") in (True, False)]
    if len(judged) < 5:
        return rules, []
    hits = sum(row["limit_up_hit"] is True for row in judged)
    rate = 100 * hits / len(judged)
    far = sum(row["limit_up_hit"] is False and (row.get("distance") or 0) >= 2 for row in judged)
    notes, nxt = [], dict(rules)
    if rate < 35 and far >= hits:
        gap = round(max(1.5, rules["maxDistanceToLimit"] - 0.5), 2)
        if gap < rules["maxDistanceToLimit"]:
            nxt["maxDistanceToLimit"] = gap
            notes.append(f"未涨停的股票里，推荐时离涨停价较远的有 {far} 只；最大距离从 {rules['maxDistanceToLimit']} 收到 {gap} 个百分点")
    if rate < 35:
        score = min(90, int(rules["minScore"]) + 5)
        if score > rules["minScore"]:
            nxt["minScore"] = score
            notes.append(f"本版涨停命中 {hits}/{len(judged)}（{rate:.1f}%）；最低分从 {rules['minScore']} 提到 {score}")
    return nxt, notes


def active_skill(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("""SELECT s.active_version AS version, a.digest, a.definition, a.created_at
            FROM alpha_forge.research_skill s JOIN alpha_forge.research_skill_artifact a
            ON a.name=s.name AND a.version=s.active_version
            WHERE s.name=%s AND s.enabled""", (NAME,)).fetchone()
    if not row:
        raise HTTPException(503, "涨停推荐 Skill 还没有启用")
    return row


def target_for(now, base):
    today = now.date()
    days = trading_calendar.calendar(base, today.year)
    if days.get(today) is True and now.time() < time(14, 55):
        return today
    cursor = today + timedelta(days=1)
    for _ in range(12):
        if cursor.year != today.year:
            days = trading_calendar.calendar(base, cursor.year)
        if days.get(cursor) is True:
            return cursor
        cursor += timedelta(days=1)
    raise HTTPException(503, "交易日历里找不到推荐要核对的收盘日")


async def choose(picks, skill):
    if not picks or not ai_provider.ai_configured():
        return picks, "rules"
    catalog = "\n".join(f"{item['symbol']} {item['name']} {item['reason']}" for item in picks)
    try:
        text = await ai_provider.generate_ai_text([
            {"role": "system", "content": "你是涨停推荐智能体。只能从候选中选择，不能新增代码。按 Skill 正文取更可能涨停的股票，返回 JSON：{\"symbols\":[\"000001.SZ\"]}。不要解释。"},
            {"role": "user", "content": f"Skill {skill['definition']['name']} v{skill['version']}\n{skill['definition']['body']}\n\n候选：\n{catalog}"},
        ], temperature=0.1, max_tokens=400, timeout=60)
        start, end = text.find("{"), text.rfind("}")
        chosen = set(json.loads(text[start:end + 1]).get("symbols") or [])
        kept = [item for item in picks if item["symbol"] in chosen]
        return (kept or picks), "agent" if kept else "rules"
    except Exception:
        LOG.warning("涨停推荐智能体未完成，保留规则排序", exc_info=True)
        return picks, "rules"


def _quote_price(item):
    return item.get("price")


async def recommend(repo, automatic=False, request_id=None):
    now = datetime.now(market.CN)
    with storage.connect() as conn:
        base = market.service_url(conn)
        day = target_for(now, base)
        request_id = request_id or (f"limit-up-auto-{day.isoformat()}" if automatic else None)
        if request_id and conn.execute("SELECT id FROM alpha_forge.trend_job WHERE owner=%s AND request_id=%s", (store.OWNER, request_id)).fetchone():
            return latest(conn)
        skill = active_skill(conn)
        tape_day, rows = latest_tape(conn)
    if not rows:
        raise HTTPException(503, "还没有可核验的分钟成分股快照，暂不推荐")
    as_of = datetime.fromisoformat(tape_day).date() if tape_day else now.date()
    chosen, mode = await choose(screen(rows, rules_of(skill["definition"]), as_of), skill)
    if not chosen:
        raise HTTPException(422, "当前 Skill 规则下没有可推荐的涨停候选")
    payload = _payload(chosen, skill, mode, as_of, day, now)
    with storage.connect() as conn:
        job_id = str(__import__("uuid").uuid4())
        conn.execute("""INSERT INTO alpha_forge.trend_job(id,owner,request_id,status,payload)
            VALUES(%s,%s,%s,'COMPLETED',%s)""", (job_id, store.OWNER, request_id or job_id, Jsonb(payload)))
        from .trend_reviews import materialize
        materialize(conn, job_id, payload)
        store.event("limit_up_recommended", {"mode": mode, "count": len(chosen), "skill": skill["version"]}, job_id, conn)
        return latest(conn)


def _payload(chosen, skill, mode, as_of, target, now):
    definition = {k: skill["definition"][k] for k in ("name", "description", "body", "resources", "model_invocable", "user_invocable")}
    bound = {"name": NAME, "version": skill["version"], "digest": skill["digest"], "definition": definition}
    items = []
    for item in chosen:
        price = item["price"]
        items.append({
            "symbol": item["symbol"], "name": item["name"], "as_of": as_of.isoformat(), "target_date": target.isoformat(),
            "status": "COMPLETED", "loaded": [NAME],
            "rule": {"version": skill["digest"][:12], "objective": "limit_up", "direction": "偏涨", "score": item["score"],
                     "referenceMovePct": item["limitPct"], "limitPct": item["limitPct"], "distance": item["distance"],
                     "reason": item["reason"], "already": item["already"]},
            "evidence": [{"id": item["symbol"] + ":daily", "bars": [{"date": as_of.isoformat(), "raw_close": price}]}],
        })
    return {"kind": "limit-up", "message": "涨停推荐", "profile": "daily", "mode": mode,
            "frozen_at": now.isoformat(), "requested_at": now.isoformat(), "skills": [bound], "items": items,
            "selection": {"strategy_snapshot": {"id": NAME, "label": "涨停推荐 Skill", "version": skill["version"], "digest": skill["digest"]}}}


def latest(conn=None):
    own = conn is None
    if own:
        conn = storage.connect()
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            job = cur.execute("""SELECT id,created_at,payload FROM alpha_forge.trend_job
                WHERE owner=%s AND payload->>'kind'='limit-up' ORDER BY created_at DESC LIMIT 1""", (store.OWNER,)).fetchone()
            if not job:
                return {"skill": None, "items": [], "mode": None}
            states = {row["symbol"]: row for row in cur.execute(
                "SELECT symbol,state,outcome FROM alpha_forge.trend_research_record WHERE job_id=%s", (job["id"],))}
        skill = (job["payload"].get("skills") or [{}])[0]
        items = []
        for item in job["payload"].get("items", []):
            state = states.get(item["symbol"], {})
            outcome = state.get("outcome") or {}
            items.append({"symbol": item["symbol"], "name": item["name"], "score": item["rule"].get("score"),
                          "pct": None, "reason": item["rule"].get("reason"), "already": item["rule"].get("already"),
                          "distance": item["rule"].get("distance"), "limitPct": item["rule"].get("limitPct"),
                          "state": state.get("state"), "hit": outcome.get("limit_up_hit"), "note": outcome.get("note")})
        return {"id": job["id"], "createdAt": job["created_at"], "mode": job["payload"].get("mode"),
                "target": job["payload"]["items"][0]["target_date"] if job["payload"].get("items") else None,
                "skill": {"name": skill.get("name"), "version": skill.get("version"), "digest": skill.get("digest")},
                "items": items}
    finally:
        if own:
            conn.close()


def maybe_upgrade():
    try:
        with storage.connect() as conn:
            skill = active_skill(conn)
            if skill["created_at"].astimezone(market.CN).date() == datetime.now(market.CN).date():
                return {"upgraded": False, "reason": "本版本今天已经发布过"}
            with conn.cursor(row_factory=dict_row) as cur:
                rows = cur.execute("""SELECT r.outcome, r.snapshot FROM alpha_forge.trend_research_record r
                    JOIN alpha_forge.trend_skill_use u ON u.job_id=r.job_id AND u.symbol=r.symbol
                    WHERE u.name=%s AND u.version=%s AND r.state='REVIEWED'""", (NAME, skill["version"])).fetchall()
        reviewed = []
        for row in rows:
            rule = (row["snapshot"] or {}).get("rule") or {}
            if rule.get("objective") != "limit_up":
                continue
            reviewed.append({"limit_up_hit": (row["outcome"] or {}).get("limit_up_hit"), "distance": rule.get("distance")})
        current, notes = rules_of(skill["definition"]), []
        revised, notes = tighten(current, reviewed)
        if not notes:
            return {"upgraded": False, "reason": "样本还不足以修订，或现行规则不必收紧"}
        definition = dict(skill["definition"])
        definition["resources"] = dict(definition.get("resources") or {})
        definition["resources"]["screen.json"] = json.dumps(revised, ensure_ascii=False)
        stamp = datetime.now(market.CN).date().isoformat()
        extra = f"\n\n## 收盘复盘自动修订 {stamp}\n" + "\n".join(f"- {note}" for note in notes)
        definition["body"] = (definition.get("body") or "")[-12000:] + extra
        saved = store.save_skill(definition, skill["version"])
        return {"upgraded": True, "version": saved["version"], "notes": notes}
    except Exception:
        LOG.exception("涨停 Skill 自动修订失败")
        return {"upgraded": False, "reason": "修订没有完成"}


def install(scheduler, repo):
    from apscheduler.triggers.cron import CronTrigger

    async def run():
        if trading_calendar.block_reason():
            return
        try:
            await recommend(repo, automatic=True)
        except Exception:
            LOG.exception("定时涨停推荐没有完成")

    scheduler.add_job(run, CronTrigger(day_of_week="mon-fri", hour=14, minute=20, timezone=market.CN),
                      id="limit_up_recommendation", max_instances=1, replace_existing=True)


@market.router.get("/limit-up")
def recommendation():
    return latest()


@market.router.post("/limit-up")
async def run_recommendation(request: Request):
    return await recommend(request.app.state.repo, automatic=False)
