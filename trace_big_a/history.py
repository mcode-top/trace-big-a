"""K 线 / 分时数据蓝图。
**只读 DB —— 完全不依赖 feed**，所有数据由 scanner 定时采集写入。
时间全部 UTC+8。分时只返回 09:30-15:00 交易时段。
"""
from datetime import datetime, timedelta, time as dtime, date as ddate
from zoneinfo import ZoneInfo

from flask import Blueprint, request, jsonify
from flask_login import login_required, current_user

from . import db
from .assets import display_code
from .models import Stock, MinuteTick, DailyBar

bp = Blueprint("history", __name__)

_BJ = ZoneInfo("Asia/Shanghai")


def _in_trading_window(time_str: str) -> bool:
    """只保留 09:25-11:30（含集合竞价）和 13:00-15:00。"""
    hh = int(time_str[:2])
    mm = int(time_str[2:])
    t = hh * 60 + mm
    return (9 * 60 + 25 <= t <= 11 * 60 + 30) or (13 * 60 <= t <= 15 * 60)


# ===== 分钟级分时 =====

@bp.get("/api/history/minute/<code>")
@login_required
def api_minute(code: str):
    stock = Stock.query.filter_by(user_id=current_user.id, code=code).first()
    if not stock:
        return jsonify({"error": "not found in watchlist"}), 404

    today = datetime.now(_BJ).date()
    start_today = datetime.combine(today, dtime.min)
    end_today = datetime.combine(today, dtime.max)

    ticks = (db.session.query(MinuteTick)
             .filter(MinuteTick.code == code,
                     MinuteTick.tick_at >= start_today,
                     MinuteTick.tick_at <= end_today,
                     MinuteTick.price > 0)
             .order_by(MinuteTick.tick_at.asc()).all())

    data = []
    for t in ticks:
        time_str = t.tick_at.strftime("%H%M")
        if not _in_trading_window(time_str):
            continue
        data.append({
            "time": time_str,
            "price": round(t.price, 2),
            "volume": int(t.volume) if t.volume is not None else 0,
            "amount": round(t.amount, 2) if t.amount is not None else 0,
        })

    return jsonify({
        "code": stock.code,
        "display_code": display_code(stock.code, stock.asset_type),
        "asset_type": stock.asset_type,
        "market": stock.market,
        "data": data, "source": "db",
        "hint": (
            ""
            if data
            else "场外基金没有分钟行情，请查看日净值"
            if stock.asset_type == "fund"
            else "尚未采集中，请等待 scanner 拉取"
        ),
    })


# ===== 日 K =====

@bp.get("/api/history/daily/<code>")
@login_required
def api_daily(code: str):
    stock = Stock.query.filter_by(user_id=current_user.id, code=code).first()
    if not stock:
        return jsonify({"error": "not found in watchlist"}), 404

    try:
        days = min(max(int(request.args.get("days", 15)), 1), 365)
    except (TypeError, ValueError):
        return jsonify({"error": "days 必须是 1-365 的整数"}), 400
    since = (datetime.now(_BJ) - timedelta(days=days)).date()

    bars = (db.session.query(DailyBar)
            .filter(DailyBar.code == code, DailyBar.trade_date >= since)
            .order_by(DailyBar.trade_date.asc()).all())

    data = [{
        "time": b.trade_date.strftime("%Y-%m-%d"),
        "open": round(b.open, 2),
        "high": round(b.high, 2),
        "low": round(b.low, 2),
        "close": round(b.close, 2),
        "volume": int(b.volume),
    } for b in bars]

    return jsonify({
        "code": stock.code,
        "display_code": display_code(stock.code, stock.asset_type),
        "asset_type": stock.asset_type,
        "market": stock.market, "days": days,
        "data": data, "source": "db",
        "hint": "" if data else "尚未采集中，请等待 scanner 拉取",
    })
