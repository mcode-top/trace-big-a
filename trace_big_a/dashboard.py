"""看板页面 + 实时行情接口。"""
import time
from zoneinfo import ZoneInfo
from flask import Blueprint, jsonify, render_template
from flask_login import login_required, current_user

from . import db
from .assets import display_code
from .models import DailyBar, MinuteTick, Stock

bp = Blueprint("dashboard", __name__)

# 进程内行情缓存
# key = (user_id, code)  value = {price, prev_close, pct_change, volume_ratio, ts, name}
_QUOTE_CACHE: dict[tuple, dict] = {}
_LAST_SCAN_AT = 0.0
_BJ = ZoneInfo("Asia/Shanghai")


@bp.route("/")
@login_required
def home():
    return render_template("dashboard.html")


@bp.get("/api/quotes")
@login_required
def api_quotes():
    enabled = Stock.query.filter_by(user_id=current_user.id, enabled=True).all()
    out = []
    now = time.time()
    for s in enabled:
        key = (current_user.id, s.code)
        q = _QUOTE_CACHE.get(key)
        price_date = q.get("nav_date") if q else None
        if q is None and s.asset_type != "fund":
            # 多 worker 部署时内存缓存不共享，从最近一条 DB 快照兜底。
            tick = (
                MinuteTick.query.filter(
                    MinuteTick.code == s.code, MinuteTick.price > 0,
                )
                .order_by(MinuteTick.tick_at.desc())
                .first()
            )
            if tick:
                q = {
                    "name": s.name or display_code(s.code, s.asset_type),
                    "price": float(tick.price),
                    "prev_close": float(tick.prev_close or 0),
                    "pct_change": float(tick.pct_change or 0),
                    "volume_ratio": float(tick.volume_ratio or 0),
                    "ts": tick.tick_at.replace(tzinfo=_BJ).timestamp(),
                }
        if q is None:
            # 行情缓存缺失时读取最近两条日线：基金就是净值，股票/ETF
            # 作为日线兜底，避免多 worker 或无扫描结果时卡片永久显示空值。
            bars = (
                DailyBar.query.filter(
                    DailyBar.code == s.code, DailyBar.close > 0,
                )
                .order_by(DailyBar.trade_date.desc())
                .limit(2)
                .all()
            )
            if bars:
                latest = bars[0]
                prev = bars[1] if len(bars) > 1 else latest
                prev_close = float(prev.close or 0)
                nav = float(latest.close or 0)
                pct = (
                    round((nav - prev_close) / prev_close * 100, 4)
                    if prev_close > 0 else 0.0
                )
                q = {
                    "name": s.name or display_code(s.code, s.asset_type),
                    "price": nav,
                    "prev_close": prev_close,
                    "pct_change": pct,
                    "volume_ratio": 0.0,
                    "ts": now,
                    "quote_kind": "nav" if s.asset_type == "fund" else "daily",
                }
                price_date = latest.trade_date.isoformat()
        if q is not None and "quote_kind" not in q:
            q["quote_kind"] = "nav" if s.asset_type == "fund" else "realtime"
        out.append({
            "code": s.code,
            "display_code": display_code(s.code, s.asset_type),
            "name": q["name"] if q else (s.name or s.code),
            "asset_type": s.asset_type,
            "enabled": s.enabled,
            "price": q["price"] if q else None,
            "prev_close": q["prev_close"] if q else None,
            "pct_change": q["pct_change"] if q else None,
            "volume_ratio": q.get("volume_ratio") if q else None,
            "scanned_at": q["ts"] if q else None,
            "price_date": price_date,
            "quote_kind": q.get("quote_kind", "realtime") if q else None,
            "stale": (now - q["ts"] > 120) if q else True,
        })
    return jsonify({
        "last_scan_at": _LAST_SCAN_AT,
        "stocks": out,
    })


def update_cache(user_id: int, code: str, data: dict, ts: float = None):
    """扫描引擎调用，把最新行情塞进缓存。"""
    global _LAST_SCAN_AT
    ts = ts or time.time()
    _QUOTE_CACHE[(user_id, code)] = {**data, "ts": ts}
    _LAST_SCAN_AT = ts
