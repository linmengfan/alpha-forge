"""Single-owner trend conversations and versioned Skill management APIs."""
from copy import deepcopy
from datetime import date, datetime
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field

from app.services import ai_provider
from . import market, storage, trend_store as store, trend_models
from .trend_contract import Skill, Strict, import_markdown
from .trend_runtime import public_error

router = APIRouter(prefix="/api/trend-agent", tags=["trend-agent"])


@router.get("/research-records")
def research_records(limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
    from .trend_reviews import listing
    return listing(limit, offset)


@router.post("/research-records/reconcile")
def reconcile_records():
    from .trend_reviews import run_review
    return run_review()


class Publish(Strict):
    definition: Skill
    expected_version: int = Field(default=0, ge=0)
    feedback_id: UUID | None = None


class Toggle(Strict):
    version: int = Field(ge=1)
    expected_version: int = Field(ge=1)
    enabled: bool


class Import(Strict):
    markdown: str = Field(max_length=40000)


class Create(Strict):
    message: str = Field(min_length=1, max_length=2000)
    request_id: UUID
    scope: Literal["explicit", "holding", "watchlisted", "screen"] = "explicit"
    symbols: list[str] = Field(default_factory=list, max_length=10)
    profile: Literal["daily", "intraday"] = "daily"
    model_mode: trend_models.Mode = "normal"
    as_of: date | None = None
    strategy: Literal[
        "",
        "bullish_alignment",
        "trend_breakout",
        "volume_price_surge",
        "small_float",
        "small_float_strong_flow",
        "ash_small_after_run",
        "ash_tech_rebound",
        "ash_lagged_refuge",
    ] = ""
    limit: int = Field(default=3, ge=1, le=10)
    selected_skills: list[str] = Field(default_factory=list, max_length=5)
    parent_id: UUID | None = None


def public_job(job):
    result = deepcopy(job)
    payload = result["payload"]
    for item in payload.get("items", []):
        item.pop("messages", None)
        item.pop("tool_cache", None)
    state = payload.get("market_state")
    if isinstance(state, dict):
        payload["market_state"] = {
            "status": state.get("status"),
            "calls": state.get("calls"),
            "error": state.get("error"),
        }
    payload["skills"] = [{"name": s["name"], "version": s["version"], "digest": s["digest"]} for s in payload.get("skills", [])]
    return result


@router.get("/skills")
def list_skills():
    return {"items": store.skills(), "model_configured": ai_provider.ai_configured(), "auth_scope": "self-hosted-owner"}


@router.get("/models")
def models():
    return {"items": [trend_models.public(mode) for mode in ("normal", "deep")]}


@router.put("/models/{mode}")
def save_model(mode: trend_models.Mode, body: trend_models.Update):
    return trend_models.save(mode, body)


@router.post("/models/{mode}/test")
async def test_model(mode: trend_models.Mode):
    try:
        return await trend_models.test_connection(mode)
    except Exception as exc:
        raise HTTPException(422, public_error(exc)) from exc


@router.post("/skills/parse")
def parse_skill(body: Import):
    import yaml
    try:
        return import_markdown(body.markdown.replace("\r\n", "\n")).model_dump()
    except (ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
        raise HTTPException(422, str(exc)[:500]) from exc


@router.post("/skills")
def publish_skill(body: Publish):
    return store.save_skill(body.definition.model_dump(), body.expected_version, str(body.feedback_id) if body.feedback_id else None)


@router.get("/research-overview")
def research_overview():
    from .trend_learning import overview
    return overview()


@router.get("/research-batches")
def research_batches(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    from .trend_learning import batches
    return batches(limit, offset)


@router.get("/research-batches/{job_id}")
def research_batch(job_id: UUID):
    from .trend_learning import detail
    return detail(str(job_id))


class FeedbackDraft(Strict):
    name: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    review_version: int = Field(ge=1)


@router.post("/research-batches/{job_id}/skill-draft")
def skill_draft(job_id: UUID, body: FeedbackDraft):
    from .trend_learning import make_draft
    return make_draft(str(job_id), body.name, body.review_version)


@router.get("/skill-feedback/{draft_id}")
def skill_feedback(draft_id: UUID):
    from .trend_learning import get_draft
    return get_draft(str(draft_id))


@router.get("/skills/{name}/versions")
def versions(name: str):
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        return {"items": cur.execute("SELECT * FROM alpha_forge.research_skill_artifact WHERE name=%s ORDER BY version DESC LIMIT 100", (name,)).fetchall()}


@router.put("/skills/{name}/state")
def toggle(name: str, body: Toggle):
    store.skill_state(name, body.version, body.enabled, body.expected_version)
    return {"ok": True}


@router.get("/skills/{name}/export")
def export(name: str):
    import yaml
    skill = next((s for s in store.skills() if s["name"] == name), None)
    if not skill:
        raise HTTPException(404, "Skill 不存在")
    d = skill["definition"]
    header = {"name": name, "description": d["description"], "model-invocable": d["model_invocable"], "user-invocable": d["user_invocable"]}
    return Response("---\n"+yaml.safe_dump(header, allow_unicode=True, sort_keys=False)+"---\n\n"+d["body"], media_type="text/markdown",
                    headers={"Content-Disposition": 'attachment; filename="SKILL.md"'})


@router.post("/jobs")
def create(body: Create):
    # Resolve idempotency before model checks: reconnecting must not charge a second request.
    with storage.connect() as conn:
        old = conn.execute("SELECT id FROM alpha_forge.trend_job WHERE owner=%s AND request_id=%s", (store.OWNER, str(body.request_id))).fetchone()
        if old:
            return public_job(store.get_job(old[0], conn))
    payload = body.model_dump(mode="json")
    try:
        payload["model"] = trend_models.identity(body.model_mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    payload["requested_at"] = datetime.now(market.CN).isoformat()
    explicit = re.match(r"^/([a-z0-9-]+)(?:\s|$)", body.message)
    if explicit:
        payload["selected_skills"] = list(dict.fromkeys([explicit[1], *body.selected_skills]))
    for symbol in payload["symbols"]:
        if not re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", symbol):
            raise HTTPException(422, "代码需为六位 A 股代码或带交易所后缀")
    available = {s["name"] for s in store.skills(enabled=True) if s["definition"]["user_invocable"]}
    if set(payload["selected_skills"]) - available:
        raise HTTPException(422, "所选 Skill 已停用或不允许用户调用")
    if "盘中" in body.message or "实时" in body.message:
        payload["profile"] = "intraday"
    if body.parent_id:
        parent = store.get_job(str(body.parent_id))["payload"]
        if parent.get("mode") == "market" or parent.get("market_evidence"):
            if not parent.get("market_evidence"):
                raise HTTPException(422, "原任务尚未冻结市场证据")
            if body.symbols or body.as_of or body.scope != "explicit":
                raise HTTPException(422, "追问原报告沿用原市场证据与日期；更换范围请新建研究")
            payload.update({k: deepcopy(parent[k]) for k in (
                "mode", "market_topics", "market_evidence", "market_gaps",
                "evidence_hash", "frozen_at", "time_note", "profile",
            ) if k in parent})
            payload["items"] = []
            payload["previous_market_report"] = parent.get("market_report")
            payload.pop("market_report", None)
            payload["market_state"] = {}
        else:
            if not parent.get("items"):
                raise HTTPException(422, "原任务尚未冻结证据")
            mentioned = set(re.findall(r"(?<!\d)\d{6}(?!\d)", body.message))
            if mentioned - {i["symbol"][:6] for i in parent["items"]}:
                raise HTTPException(422, "追问不能更换股票，请使用新建研究")
            if body.symbols or body.as_of or body.scope != "explicit":
                raise HTTPException(422, "追问原报告沿用原股票与日期；更换范围请新建研究")
            payload.update({k: deepcopy(parent[k]) for k in ("items", "evidence_hash", "frozen_at", "time_note", "profile")})
            for item in payload["items"]:
                item["previous_report"] = item.pop("report", None)
                for key in ("messages", "calls", "loaded", "explicit_skills", "tool_cache", "error", "pending_response"):
                    item.pop(key, None)
                item["status"] = "PENDING"
    return public_job(store.create_job(str(body.request_id), payload))


@router.get("/jobs")
def jobs():
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""SELECT id,status,created_at,updated_at,payload->>'message' AS message,
            payload->'coverage' AS coverage FROM alpha_forge.trend_job WHERE owner=%s ORDER BY created_at DESC LIMIT 80""", (store.OWNER,)).fetchall()
    return {"items": rows}


@router.get("/jobs/{job_id}")
def job(job_id: UUID):
    return public_job(store.get_job(str(job_id)))


def redact(value):
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items() if k != "reasoning_content"}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


@router.get("/jobs/{job_id}/events")
def events(job_id: UUID, after: int = Query(0, ge=0), detail: bool = False):
    store.get_job(str(job_id))
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("SELECT * FROM alpha_forge.agent_step_event WHERE job_id=%s AND id>%s ORDER BY id LIMIT 100", (str(job_id), after)).fetchall()
    if not detail:
        for row in rows:
            p = row["payload"]
            if row["kind"] == "model_request":
                row["payload"] = {k: v for k, v in p.items() if k not in ("messages", "tools")}
            elif row["kind"] == "model_response":
                row["payload"] = {k: v for k, v in p.items() if k != "response"}
            elif row["kind"] == "tool_result":
                row["payload"] = {k: v for k, v in p.items() if k != "data"}
    return {"items": redact(rows), "next_cursor": rows[-1]["id"] if rows else after}


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: UUID):
    store.get_job(str(job_id))
    with storage.connect() as conn:
        conn.execute("UPDATE alpha_forge.trend_job SET status='CANCELLED',updated_at=now() WHERE id=%s AND owner=%s AND status IN ('QUEUED','RUNNING')", (str(job_id), store.OWNER))
        store.event("cancelled", {}, str(job_id), conn)
    return public_job(store.get_job(str(job_id)))


@router.post("/jobs/{job_id}/resume")
def resume(job_id: UUID):
    with storage.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(6712053021)")
        job = store.get_job(str(job_id), conn)
        if job["status"] in ("QUEUED", "RUNNING", "COMPLETED"):
            return public_job(job)  # Double-clicks and stale clients do not enqueue or report false errors.
        if conn.execute("SELECT count(*) FROM alpha_forge.trend_job WHERE status IN ('QUEUED','RUNNING')").fetchone()[0] >= 4:
            raise HTTPException(429, "任务队列已满，请稍后继续")
        if job["status"] not in ("PARTIAL", "FAILED", "INTERRUPTED", "CANCELLED"):
            raise HTTPException(409, "该任务无需继续")
        items = job["payload"].get("items", [])
        if items and not any(i["status"] != "COMPLETED" and i.get("calls", 0) < 6 for i in items):
            raise HTTPException(422, "未完成项已耗尽调用预算；继续不会重置预算")
        if any(i.get("target_date") and i["target_date"] < str(datetime.now(market.CN).date()) for i in items):
            raise HTTPException(422, "原研究目标日已过期；可追问原报告或新建研究")
        payload = job["payload"]
        if payload.get("error"):
            store.event("previous_attempt_error", {"error": payload.pop("error")}, str(job_id), conn)
        for item in payload.get("items", []):
            if item.get("status") != "COMPLETED":
                item.pop("error", None)
                item["status"] = "PENDING"
        conn.execute("UPDATE alpha_forge.trend_job SET status='QUEUED',payload=%s,updated_at=now() WHERE id=%s AND owner=%s", (Jsonb(payload), str(job_id), store.OWNER))
        store.event("resumed", {}, str(job_id), conn)
    return public_job(store.get_job(str(job_id)))
