"""Native research endpoints. Snapshots and inference events use stock's research_result table."""

import asyncio
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
import hashlib
import json
import re
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID

import polars as pl
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.services import ai_provider
from . import market, research_engine as engine, storage


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/api/stock-research", tags=["stock-research"], dependencies=[Depends(private_response)]
)
PREFIX = "native-research/v1/"
SCAN_SLOT = BoundedSemaphore(1)
MODEL_SLOT = asyncio.Semaphore(1)


class Screen(BaseModel):
    strategy: str = Field(default="", max_length=64)
    industry: str = Field(default="", max_length=80)
    as_of: date | None = None
    page: int = Field(default=1, ge=1, le=10000)


class Create(BaseModel):
    as_of: date | None = None
    industry: str = Field(default="", max_length=80)
    kind: Literal["candidates", "stock"]
    strategy: str = Field(default="", max_length=64)
    symbol: str | None = Field(default=None, pattern=market.SYMBOL_PATTERN)
    limit: Literal[10, 30, 50] = 10
    request_id: UUID


class Interpret(BaseModel):
    request_id: UUID


def snapshot(request, **kwargs):
    if not SCAN_SLOT.acquire(timeout=8):
        raise HTTPException(503, "已有研究正在计算，请稍后再试")
    try:
        # A live quote partition may already exist before the close verifier publishes.
        with storage.connect() as conn:
            last = conn.execute("""SELECT max(data_date) FROM tickflow.ashare_sync_run
                WHERE mode='close' AND status IN ('succeeded','unchanged','partial') AND received>0""").fetchone()[
                0
            ]
        if last is None:
            raise HTTPException(503, "尚无已核验的收盘同步记录")
        if kwargs.get("cutoff") and kwargs["cutoff"] > last:
            raise HTTPException(422, f"最近已核验的收盘日期为 {last}")
        kwargs["cutoff"] = kwargs.get("cutoff") or last
        return engine.snapshot(request.app.state.repo.store.data_dir, **kwargs)
    finally:
        SCAN_SLOT.release()


@router.get("/catalog")
def catalog(request: Request):
    industries = (
        engine.listings(request.app.state.repo.store.data_dir)["industry"]
        .drop_nulls()
        .unique()
        .sort()
        .to_list()
    )
    return {
        "strategies": {k: v[0] for k, v in engine.RULES.items()},
        "industries": industries,
        "version": engine.VERSION,
        "modelConfigured": ai_provider.ai_configured(),
        "evaluation": engine.evaluation(),
        "ashMarketStyle": {
            "version": engine.ash_market_style.VERSION,
            "enabled": engine.ash_market_style.enabled(),
            "observeOnly": list(engine.ASH_OBSERVE),
            "policy": engine.ash_market_style.RULES,
        },
    }


@router.post("/screen")
def screen(body: Screen, request: Request):
    day, frame, size = snapshot(request, cutoff=body.as_of, industry=body.industry)
    ranked, unknown = engine.select(frame, body.strategy)
    rows = ranked.slice((body.page - 1) * 50, 50).to_dicts()
    return {
        "asOf": str(day),
        "page": body.page,
        "scanned": frame.height,
        "universe": size,
        "matched": ranked.height,
        "insufficient": unknown,
        "hasNext": body.page * 50 < ranked.height,
        "ashMarketStyle": {
            "version": engine.ash_market_style.VERSION,
            "enabled": engine.ash_market_style.enabled(),
            "scoreNeutral": True,
            "policy": engine.ash_market_style.RULES,
        },
        "items": [
            {"stock": {k: r[k] for k in ("code", "name", "industry")}, "report": engine.report(r)}
            for r in rows
        ],
    }


@router.get("/stocks/{symbol}")
def individual(
    request: Request, symbol: str = Path(pattern=market.SYMBOL_PATTERN), as_of: date | None = None
):
    _, frame, _ = snapshot(request, cutoff=as_of, symbol=symbol)
    row = frame.row(0, named=True)
    return {"symbol": symbol, "name": row["name"], "report": engine.report(row)}


def events(conn, key):
    return [
        r[0]
        for r in conn.execute(
            "SELECT record FROM tickflow.research_result WHERE path=%s ORDER BY ordinal", (key,)
        )
    ]


def append(conn, key, index, event):
    conn.execute(
        "INSERT INTO tickflow.research_result(path,ordinal,record) VALUES(%s,%s,%s)",
        (key, index, Jsonb(event)),
    )


@contextmanager
def locked(key):
    with storage.connect() as conn:
        conn.autocommit = True
        if not conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (key,)
        ).fetchone()[0]:
            raise HTTPException(409, "该任务正在处理，可在历史记录查看进度")
        yield conn  # Session close releases the lock, including on cancellation.


def timestamp():
    return datetime.now(market.CN).isoformat(timespec="seconds")


@router.post("/jobs")
def create(body: Create, request: Request):
    key = PREFIX + str(body.request_id)
    args = body.model_dump(mode="json", exclude={"request_id"})
    if (body.kind == "stock") != bool(body.symbol):
        raise HTTPException(422, "个股任务需选择一个 A 股代码，候选任务使用全市场目录")
    with locked(key) as conn:
        prior = events(conn, key)
        if prior:
            if prior[0]["parameters"] != args:
                raise HTTPException(409, "该请求编号已用于其他参数")
            return prior[0]
        day, frame, size = snapshot(
            request, cutoff=body.as_of, symbol=body.symbol, industry=body.industry
        )
        if body.kind == "stock":
            selected = frame
            title = frame["name"][0] + " · 个股分析"
            matched = frame.height
        else:
            ranked, _ = engine.select(frame, body.strategy)
            matched = ranked.height
            selected = ranked.head(body.limit)
            title = (
                "通过验证的候选"
                if body.strategy == "verified"
                else (engine.RULES[body.strategy][0] if body.strategy else "技术信号")
                + " · 候选观察"
            )
        rows = [
            {"symbol": r["symbol"], "name": r["name"], "report": engine.report(r)}
            for r in selected.to_dicts()
        ]
        digest = hashlib.sha256(
            json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        result = {
            "id": str(body.request_id),
            "createdAt": timestamp(),
            "title": title,
            "version": engine.VERSION,
            "asOf": str(day),
            "scanned": frame.height,
            "universe": size,
            "matched": matched,
            "parameters": args,
            "stocks": rows,
            "digest": digest,
            "validation": engine.audit_note(body.strategy)
            if body.kind == "candidates"
            else engine.LIMITATION,
        }
        append(conn, key, 0, result)
        return result


@router.get("/jobs")
def recent():
    with storage.connect() as conn:
        rows = conn.execute(
            """SELECT record - 'stocks' FROM tickflow.research_result
            WHERE ordinal=0 AND starts_with(path,%s) ORDER BY record->>'createdAt' DESC,path DESC LIMIT 50""",
            (PREFIX,),
        )
        return [r[0] for r in rows]


def current_interpretation(conn, key, records):
    if len(records) < 2:
        return None
    event = records[-1]
    if (
        event["status"] == "running"
        and conn.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))", (key,)
        ).fetchone()[0]
    ):
        return {**event, "status": "interrupted", "message": "模型任务中断，已保留规则快照"}
    return event


@router.get("/jobs/{job_id}")
def job(job_id: UUID):
    key = PREFIX + str(job_id)
    with storage.connect() as conn:
        records = events(conn, key)
        if not records:
            raise HTTPException(404, "未找到砺金研究记录")
        return {**records[0], "interpretation": current_interpretation(conn, key, records)}


def evidence(stock):
    report = stock["report"]
    facts = {
        f"m{i}": f"{m['name']} {m['value']}{m['unit']}"
        for i, m in enumerate(report["metrics"])
        if m["value"] is not None
    }
    for i, rule in enumerate(report["strategies"]):
        if rule["matched"] is not None:
            facts[f"s{i}"] = rule["name"] + (" · 命中" if rule["matched"] else " · 未命中")
    risks = {f"r{i}": warning for i, warning in enumerate(report["warnings"])}
    return {"symbol": stock["symbol"], "facts": facts, "risks": risks}


async def infer(saved):
    rows = [evidence(s) for s in saved["stocks"][:5]]
    for row in rows:
        row["risks"]["validation"] = saved.get("validation", engine.LIMITATION)
    instructions = (
        "你是A股收盘研究员。对每只证券比较趋势、量价和可用资金证据，指出相互印证、"
        "冲突或资料不足之处，并给出下一次收盘可检验的观察条件。仅依据输入，"
        "不能引入新闻、行业传闻、外部预测、目标价、买卖指令或收益承诺。"
        '返回单个 JSON 对象 {"items":[{"symbol":"原代码","facts":["证据编号"],"risk":"风险编号",'
        '"assessment":"一致或分歧或不足","reason":"一句定性推理","watch":"一句有条件的后续观察"}]}。'
        "每股选择一到两项事实及一项风险，编号来自该股。reason 和 watch 使用中文自然语言，"
        "每项不超过一百二十字，仅定性说明，不写任何数字、价格、代码或百分比，"
        "具体数据由程序显示。每个输入证券返回一项，保持顺序。"
    )
    prompt = [
        {"role": "system", "content": instructions},
        {
            "role": "user",
            "content": json.dumps(
                {"asOf": saved["asOf"], "version": saved["version"], "rows": rows},
                ensure_ascii=False,
            ),
        },
    ]
    # Reasoning tokens share the provider's output budget. Respect the configured allowance.
    raw = await ai_provider.generate_ai_text(
        prompt, temperature=0, max_tokens=ai_provider.current_ai_max_output_tokens(), timeout=180
    )
    raw = raw.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.split("\n", 1)[-1][:-3].strip()
    if not raw:
        raise ValueError("模型未返回正文，请检查模型配置的输出预算")
    items = json.loads(raw)["items"]
    if not isinstance(items, list) or len(items) != len(rows):
        raise ValueError("解读条数与证据不一致")
    result = []
    for row, item in zip(rows, items, strict=True):
        ids = item["facts"]
        if (
            item["symbol"] != row["symbol"]
            or not isinstance(ids, list)
            or not 1 <= len(ids) <= 2
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("解读与原证券或证据不一致")
        if item["assessment"] not in ("一致", "分歧", "不足"):
            raise ValueError("未知推理结论")
        for k in ("reason", "watch"):
            value = item[k]
            if (
                not isinstance(value, str)
                or not 4 <= len(value.strip()) <= 120
                or re.search(r"[0-9０-９%％<>]|目标价|保证收益|必涨|必跌|建议买入|建议卖出", value)
            ):
                raise ValueError("定性推理越过证据范围")
        result.append(
            {
                "symbol": row["symbol"],
                "facts": [row["facts"][i] for i in ids],
                "risk": row["risks"][item["risk"]],
                "assessment": item["assessment"],
                "reason": item["reason"].strip(),
                "watch": item["watch"].strip(),
            }
        )
    return result


async def finish_interpretation(resources, conn, key, index, event, saved):
    with resources:
        try:
            items = await infer(saved)
            result = {**event, "status": "completed", "items": items}
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            result = {
                **event,
                "status": "failed",
                "message": "模型未返回符合证据要求的完整结构。可检查模型输出预算后重试。",
                "errorType": type(exc).__name__,
            }
        except Exception as exc:
            result = {
                **event,
                "status": "failed",
                "message": "模型服务未完成请求。请检查砺金模型设置或稍后重试。",
                "errorType": type(exc).__name__,
            }
        append(conn, key, index, result)


@router.post("/jobs/{job_id}/interpret", status_code=202)
async def interpret(job_id: UUID, body: Interpret, background: BackgroundTasks):
    key = PREFIX + str(job_id)
    with storage.connect() as reader:
        records = events(reader, key)
        if not records:
            raise HTTPException(404, "未找到研究记录")
        for prev in reversed(records[1:]):
            if prev["status"] == "completed" or prev["requestId"] == str(body.request_id):
                if prev["status"] == "running":
                    return current_interpretation(reader, key, records)
                return prev
    with ExitStack() as resources:
        conn = resources.enter_context(locked(key))
        records = events(conn, key)
        for prev in reversed(records[1:]):
            if prev["status"] == "completed" or prev["requestId"] == str(body.request_id):
                return prev
        if not records[0]["stocks"]:
            raise HTTPException(422, "快照中没有可解读的股票")
        if not ai_provider.ai_configured():
            raise HTTPException(409, "请先在砺金设置中配置 AI 模型")
        if MODEL_SLOT.locked():
            raise HTTPException(409, "已有模型解读正在进行")
        await MODEL_SLOT.acquire()
        resources.callback(MODEL_SLOT.release)
        event = {
            "requestId": str(body.request_id),
            "status": "running",
            "time": timestamp(),
            "model": ai_provider.current_ai_model(),
            "provider": ai_provider.current_ai_provider(),
            "digest": records[0]["digest"],
        }
        append(conn, key, len(records), event)
        # Keep the same session advisory lock from reservation to durable completion.
        # A restart releases it, letting history label interrupted attempts without rebilling.
        background.add_task(
            finish_interpretation,
            resources.pop_all(),
            conn,
            key,
            len(records) + 1,
            event,
            records[0],
        )
        return event
