"""Built-in A-share classifications supplied by the shared stock service."""
from __future__ import annotations

import logging
import math
from pathlib import Path

from app.services.ext_data import (
    ExtConfig,
    ExtConfigStore,
    ExtField,
)

logger = logging.getLogger(__name__)

def _concept_preset() -> ExtConfig:
    """扩展概念 (ext_gn_ths)。

    接口结构: [{symbol, name, concepts: [概念1, 概念2, ...]}]
    本地 schema: 股票代码 / 股票简称 / 所属概念(分号拼接) / symbol / code
    """
    return ExtConfig(
        id="ext_gn_ths",
        label="扩展概念",
        mode="snapshot",
        fields=[
            ExtField("symbol", "string", "标的代码"),
            ExtField("code", "string", "代码"),
            ExtField("股票代码", "string", "股票代码"),
            ExtField("股票简称", "string", "股票简称"),
            ExtField("所属概念", "string", "所属概念"),
        ],
        description="行情服务的东方财富概念分类",
        symbol_map={"type": "mapped", "col": "股票代码"},
        code_map={"type": "computed", "from": "symbol", "method": "strip_exchange"},
    )


def _industry_preset() -> ExtConfig:
    """扩展行业 (ext_hy_ths)。

    接口结构: [{symbol, name, industries: [一级行业, 二级行业, 三级行业]}]
    本地 schema: 股票代码 / 股票简称 / 所属同花顺行业(横杠拼接) / symbol / code
    """
    return ExtConfig(
        id="ext_hy_ths",
        label="扩展行业",
        mode="snapshot",
        fields=[
            ExtField("symbol", "string", "标的代码"),
            ExtField("code", "string", "代码"),
            ExtField("股票代码", "string", "股票代码"),
            ExtField("股票简称", "string", "股票简称"),
            ExtField("所属同花顺行业", "string", "所属同花顺行业"),
        ],
        description="stock 股票主表行业分类",
        symbol_map={"type": "mapped", "col": "股票代码"},
        code_map={"type": "computed", "from": "symbol", "method": "strip_exchange"},
    )


def _presets() -> list[ExtConfig]:
    return [_concept_preset(), _industry_preset()]


# ---------------------------------------------------------------------------
# 接口结构 → 本地 schema 转换 (仅预设使用)
# ---------------------------------------------------------------------------

def _symbol_to_code(symbol: str) -> str:
    """symbol (000001.SZ) → code (000001)。"""
    return symbol.split(".", 1)[0] if "." in symbol else symbol


def _dimension_label(value: object) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    text = str(value).strip()
    return "" if text.casefold() in {"nan", "none", "null"} else text


def _flatten_concept_rows(raw_rows: list[dict]) -> list[dict]:
    """概念: concepts 数组 → 分号拼接成「所属概念」字符串。

    [{symbol, name, concepts:[...]}] → [{股票代码, 股票简称, 所属概念, symbol, code}]
    注: code 由 symbol 派生 (000001.SZ → 000001), 因 rows_to_parquet 不执行 code_map。
    """
    out: list[dict] = []
    for r in raw_rows:
        sym = (r.get("symbol") or "").strip()
        if not sym:
            continue
        concepts = r.get("concepts") or []
        labels = [label for c in concepts if (label := _dimension_label(c))]
        out.append({
            "股票代码": sym,
            "股票简称": r.get("name") or "",
            "所属概念": ";".join(labels),
            "symbol": sym,
            "code": _symbol_to_code(sym),
        })
    return out


def _flatten_industry_rows(raw_rows: list[dict]) -> list[dict]:
    """行业: industries 数组 → 横杠拼接成「所属同花顺行业」字符串。

    [{symbol, name, industries:[...]}] → [{股票代码, 股票简称, 所属同花顺行业, symbol, code}]
    """
    out: list[dict] = []
    for r in raw_rows:
        sym = (r.get("symbol") or "").strip()
        if not sym:
            continue
        inds = r.get("industries") or []
        labels = [label for i in inds if (label := _dimension_label(i))]
        out.append({
            "股票代码": sym,
            "股票简称": r.get("name") or "",
            "所属同花顺行业": "-".join(labels),
            "symbol": sym,
            "code": _symbol_to_code(sym),
        })
    return out


# ---------------------------------------------------------------------------
# 拉取执行 (复用 httpx, 不依赖 fetch_and_ingest 的 PullConfig 路径)
# ---------------------------------------------------------------------------

def get_preset(config_id: str) -> ExtConfig | None:
    """按 id 取预设定义 (供 API 层校验 id 合法性)。"""
    for c in _presets():
        if c.id == config_id:
            return c
    return None


async def ensure_builtin_presets(data_dir: Path) -> None:
    store = ExtConfigStore(data_dir)
    for config in _presets():
        existing = store.get(config.id)
        if existing is None or existing.pull is not None:
            store.upsert(config)


def _shared_classifications(config_id):
    import httpx
    from app.markets import normalize_symbol
    from stock_shared import market, storage
    with storage.connect() as conn:
        if config_id == "ext_hy_ths":
            return _flatten_industry_rows([
                {"symbol": normalize_symbol(code), "name": name, "industries": [industry]}
                for code,name,industry in conn.execute("SELECT code,name,industry FROM tickflow.stock_industry")
                if market.SYMBOL.fullmatch(normalize_symbol(code))])
        base = market.service_url(conn)
    stocks = {}
    with httpx.Client(base_url=base, headers=market.service_headers(), timeout=20, trust_env=False) as client:
        def pages(path, **params):
            total = None
            count = 0
            for page in range(1,1000):
                response = client.get(path,params=dict(params,page=page,size=500))
                response.raise_for_status()
                doc = response.json()
                if total is None:
                    total = int(doc["total"])
                if total != doc["total"] or (count < total and not doc["items"]):
                    raise ValueError("概念分页数据不完整")
                count += len(doc["items"])
                yield from doc["items"]
                if count == total:
                    return
                if count > total:
                    break
            raise ValueError("概念记录数不匹配")
        for board in pages("/api/v2/boards", kind="concept"):
            name = board["板块名称"]
            for row in pages("/api/v2/boards/members", kind="concept", symbol=name):
                symbol = normalize_symbol(str(row["代码"]).zfill(6))
                if market.SYMBOL.fullmatch(symbol):
                    stock = stocks.setdefault(symbol, {"symbol": symbol,"name":row["名称"],"concepts":[]})
                    stock["concepts"].append(name)
    return _flatten_concept_rows(list(stocks.values()))


async def fetch_preset(config_id: str, data_dir: Path) -> int:
    import asyncio
    import polars as pl
    from stock_shared import storage
    config = get_preset(config_id)
    if not config:
        raise ValueError("未知的分类")
    rows = await asyncio.to_thread(_shared_classifications, config_id)
    if not rows:
        raise ValueError("共享服务暂无完整分类")
    ExtConfigStore(data_dir).upsert(config)
    storage.publish(data_dir / "ext_data" / config_id / "part.parquet", pl.from_dicts(rows))
    return len(rows)
