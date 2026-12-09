"""多源行情获取模块。

快照链路：新浪（主）→ 腾讯（备选）→ 东方财富（兜底）
K线链路：腾讯（主）→ 新浪（备选）→ 东方财富（兜底）

每个数据源封装成独立函数，返回统一结构：
  snapshot → {code: {name, price, prev_close, pct_change, volume_ratio, _src}}
  minute_kline → [{time, price, volume, amount}]
  daily_kline  → [{time, open, high, low, close, volume}]
  场外基金 → 使用单位净值历史，OHLC 统一映射到单位净值。
"""
from __future__ import annotations

import logging
from typing import Callable

import requests

from .assets import (
    AssetCodeError,
    display_code,
    extract_six_digit_code,
    market_prefix,
)

log = logging.getLogger("trace.scanner")

_UA = {"User-Agent": "Mozilla/5.0"}


def _normalize_code(raw: str) -> str:
    """sh600519 / sz000001 / 000001.OF → 600519 / 000001。"""
    try:
        return extract_six_digit_code(raw)
    except AssetCodeError:
        return str(raw or "").strip().lower()


def _market_prefix(code: str, user_market: str = "auto",
                   asset_type: str = "stock") -> str:
    """根据代码和资产类型推断 sh / sz / bj 前缀。"""
    return market_prefix(code, user_market, asset_type)


# ====================== 快照（实时行情） ======================

def _snapshot_sina() -> dict[str, dict]:
    """新浪全市场快照。"""
    import akshare as ak
    df = ak.stock_zh_a_spot_sina()
    out: dict[str, dict] = {}
    for _, row in df.iterrows():
        code = _normalize_code(str(row.get("代码", "")))
        if not code: continue
        try:
            out[code] = {
                "name": str(row.get("名称", "")),
                "price": float(row.get("最新价") or 0),
                "prev_close": float(row.get("昨收") or 0),
                "pct_change": float(row.get("涨跌幅") or 0),
                "volume_ratio": 0.0,
                "_src": "sina",
            }
        except (TypeError, ValueError):
            continue
    return out


def _snapshot_tencent(watchlist: list[str] | None = None) -> dict[str, dict]:
    """腾讯快照。指定 watchlist 时只拉指定股票，否则拉全市场的指数。
    腾讯不提供全 A 股一次请求，所以指定股票更高效。
    """
    out: dict[str, dict] = {}
    if watchlist:
        codes = ",".join(_market_prefix(c) + _normalize_code(c) for c in watchlist)
        url = f"https://qt.gtimg.cn/q={codes}"
        r = requests.get(url, headers=_UA, timeout=8)
        r.raise_for_status()
        for line in r.text.strip().split(";"):
            if "=" not in line: continue
            val = line.split("=", 1)[1].strip('"')
            fields = val.split("~")
            if len(fields) < 48: continue
            code = _normalize_code(fields[2])
            try:
                out[code] = {
                    "name": fields[1],
                    "price": float(fields[3]),
                    "prev_close": float(fields[4]),
                    "pct_change": float(fields[32]),
                    "volume_ratio": float(fields[46]) if fields[46] else 0.0,
                    "_src": "tencent",
                }
            except (ValueError, IndexError):
                continue
    return out


def _snapshot_em() -> dict[str, dict]:
    """东方财富兜底。"""
    import akshare as ak
    df = ak.stock_zh_a_spot_em()
    out: dict[str, dict] = {}
    for _, row in df.iterrows():
        code = str(row.get("代码", "")).strip()
        if not code: continue
        try:
            out[code] = {
                "name": str(row.get("名称", "")),
                "price": float(row.get("最新价") or 0),
                "prev_close": float(row.get("昨收") or 0),
                "pct_change": float(row.get("涨跌幅") or 0),
                "volume_ratio": float(row.get("量比") or 0),
                "_src": "em",
            }
        except (TypeError, ValueError):
            continue
    return out


def fetch_snapshot(watchlist: list[str] | None = None) -> dict[str, dict]:
    """快照主入口：多源兜底。"""
    sources: list[tuple[str, Callable]] = []
    # 指定自选时优先定向腾讯，避免每分钟下载全市场快照。
    if watchlist:
        sources.append(("腾讯定向", lambda: _snapshot_tencent(watchlist)))
    sources.append(("新浪全量", _snapshot_sina))
    sources.append(("东方财富", _snapshot_em))

    for name, fn in sources:
        try:
            snap = fn()
            if snap and watchlist:
                wanted = {_normalize_code(code) for code in watchlist}
                snap = {code: quote for code, quote in snap.items() if code in wanted}
            if snap:
                log.info("行情快照: %s，共 %d 条", name, len(snap))
                return snap
        except Exception as exc:
            log.warning("%s 获取失败: %s", name, exc)
    log.error("所有快照源均不可用")
    return {}


# ====================== 分钟级分时 ======================

def _minute_tencent(code: str, market: str = "auto") -> list[dict]:
    """腾讯分钟级数据，返回 [{time, price, volume, amount}]。
    格式: "HHMM price vol amount"
    """
    full = _market_prefix(code, market) + _normalize_code(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={full}&type=0&start=0&_var=min"
    r = requests.get(url, headers=_UA, timeout=8)
    r.raise_for_status()
    import re as _re
    m = _re.search(r'\{"code":0.*?"data":\["(.*?)"\]\}', r.text)
    if not m:
        return []
    raw = m.group(1)
    out = []
    for row in raw.split('","'):
        parts = row.split()
        if len(parts) < 3: continue
        try:
            out.append({
                "time": parts[0],          # HHMM
                "price": float(parts[1]),
                "volume": int(float(parts[2])),
                "amount": float(parts[3]) if len(parts) > 3 else 0.0,
            })
        except ValueError:
            continue
    return out


def fetch_minute(code: str, market: str = "auto") -> list[dict]:
    """分钟级分时：腾讯（主）→ 兜底空。"""
    for name, fn in [("腾讯", lambda: _minute_tencent(code, market))]:
        try:
            data = fn()
            if data:
                log.info("分钟数据: %s，共 %d 条", name, len(data))
                return data
        except Exception as exc:
            log.warning("%s 分钟数据失败: %s", name, exc)
    return []


# ====================== 日 K 线 ======================

def _daily_em(code: str, days: int = 120) -> list[dict]:
    """东方财富日 K（原函数名误写为新浪，实际一直调用东财）。"""
    import akshare as ak
    df = ak.stock_zh_a_hist_em(symbol=code, period="daily",
                                start_date=_date_days_ago(days), adjust="qfq")
    out = []
    for _, row in df.iterrows():
        out.append({
            "time": str(row.get("日期", "")),
            "open": float(row.get("开盘") or 0),
            "high": float(row.get("最高") or 0),
            "low": float(row.get("最低") or 0),
            "close": float(row.get("收盘") or 0),
            "volume": float(row.get("成交量") or 0),
        })
    return out


def _daily_tencent(code: str, market: str = "auto") -> list[dict]:
    """腾讯日K。"""
    full = _market_prefix(code, market) + _normalize_code(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={full},day,,,120,qfq"
    r = requests.get(url, headers=_UA, timeout=8)
    r.raise_for_status()
    data = r.json()
    inner = data.get("data", {}).get(full, {})
    # 腾讯 key 可能是 qfqday（前复权）或 day（不复权）
    raw = inner.get("qfqday") or inner.get("day") or []
    out = []
    for row in raw:
        if len(row) < 6: continue
        try:
            out.append({
                "time": row[0],
                "open": float(row[1]),
                "close": float(row[2]),
                "high": float(row[3]),
                "low": float(row[4]),
                "volume": float(row[5]),
            })
        except (IndexError, ValueError):
            continue
    return out


def fetch_daily(code: str, market: str = "auto", days: int = 120) -> list[dict]:
    """日K：腾讯（主）→ 东方财富（备）→ 空。"""
    sources: list[tuple[str, Callable]] = [
        ("腾讯", lambda: _daily_tencent(code, market)),
        ("东方财富", lambda: _daily_em(_normalize_code(code), days)),
    ]
    for name, fn in sources:
        try:
            data = fn()
            if data:
                log.info("日K: %s，共 %d 条", name, len(data))
                return data
        except Exception as exc:
            log.warning("%s 日K失败: %s", name, exc)
    return []


# ====================== 场外基金净值 ======================

def fetch_fund_daily(code: str, days: int = 120) -> list[dict]:
    """拉取开放式基金单位净值，并映射为统一日线结构。

    AkShare 文档说明该接口一次返回当前全部历史；这里只保留最近 ``days``
    个净值点，避免把数千行全部写入当前图表库。
    """
    import akshare as ak

    symbol = display_code(code, "fund")
    df = ak.fund_open_fund_info_em(symbol=symbol, indicator="单位净值走势")
    if df is None or df.empty:
        return []

    rows: list[dict] = []
    for _, row in df.iterrows():
        date_text = str(row.get("净值日期", "")).strip()
        try:
            nav = float(row.get("单位净值") or 0)
        except (TypeError, ValueError):
            continue
        if not date_text or nav <= 0:
            continue
        # 场外基金没有 OHLC 和成交量；统一映射后，现有行情表仍可复用。
        rows.append({
            "time": date_text,
            "open": nav,
            "high": nav,
            "low": nav,
            "close": nav,
            "volume": 0.0,
        })

    rows.sort(key=lambda item: item["time"])
    return rows[-max(1, days):]


def fetch_fund_snapshots(codes: list[str]) -> dict[str, dict]:
    """按基金内部代码批量获取最近净值，返回统一快照结构。"""
    out: dict[str, dict] = {}
    for internal_code in codes:
        try:
            rows = fetch_fund_daily(internal_code, days=3)
            if not rows:
                continue
            latest = rows[-1]
            prev = rows[-2] if len(rows) > 1 else latest
            prev_nav = float(prev["close"] or 0)
            nav = float(latest["close"] or 0)
            pct = (
                round((nav - prev_nav) / prev_nav * 100, 4)
                if prev_nav > 0 else 0.0
            )
            out[internal_code] = {
                "name": display_code(internal_code, "fund"),
                "price": nav,
                "prev_close": prev_nav,
                "pct_change": pct,
                "volume_ratio": 0.0,
                "nav_date": latest["time"],
                "_src": "fund_nav",
            }
        except Exception as exc:
            log.warning("[%s] 基金净值获取失败: %s", display_code(internal_code), exc)
    return out


def _date_days_ago(n: int) -> str:
    from datetime import datetime, timedelta
    return (datetime.now() - timedelta(days=n)).strftime("%Y%m%d")
