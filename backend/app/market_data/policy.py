"""Capabilities provided by the selected market data services."""
import logging
from .capabilities import Cap, CapabilityLimits, CapabilitySet
from stock_shared.market import enabled

logger = logging.getLogger(__name__)

def detect_capabilities(force=False):
    caps = CapabilitySet()
    caps.grant(Cap.KLINE_DAILY_BY_SYMBOL, CapabilityLimits(rpm=60,batch=1))
    caps.grant(Cap.KLINE_DAILY_BATCH, CapabilityLimits(rpm=60,batch=100))
    if enabled():
        caps.grant(Cap.QUOTE_BY_SYMBOL, CapabilityLimits(rpm=30,batch=100))
        # 共用库 + 行情服务已提供单日 1m / 财务主要指标，放开对应能力
        caps.grant(Cap.KLINE_MINUTE_BATCH, CapabilityLimits(rpm=30, batch=20))
        caps.grant(Cap.FINANCIAL, CapabilityLimits(rpm=30, batch=20))
    return caps

def tier_label():
    return "股票行情"

