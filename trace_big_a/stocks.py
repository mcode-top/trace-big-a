"""自选股 + 告警条件 CRUD。"""
import logging
import math
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, request, jsonify
from flask_login import login_required, current_user

from . import db
from .assets import AssetCodeError, canonicalize_asset, normalize_asset_type
from .feed import fetch_fund_daily
from .models import Stock, Condition, Holding, Trade
from .scanner import _collect_minute_bars

bp = Blueprint("stocks", __name__)
log = logging.getLogger("trace.stocks")

_BJ = ZoneInfo("Asia/Shanghai")


@bp.get("/api/stocks")
@login_required
def list_stocks():
    stocks = Stock.query.filter_by(user_id=current_user.id).order_by(Stock.id.desc()).all()
    return jsonify([s.to_dict() for s in stocks])


@bp.post("/api/stocks")
@login_required
def add_stock():
    data = request.get_json(silent=True) or {}
    raw_code = str(data.get("code", "")).strip()
    name = str(data.get("name", "")).strip()
    note = str(data.get("note", "")).strip()

    if not raw_code:
        return jsonify({"error": "资产代码不能为空"}), 400
    try:
        asset_type = normalize_asset_type(data.get("asset_type", "stock"))
        canonical = canonicalize_asset(
            raw_code, asset_type, data.get("market", "auto"),
        )
    except (AssetCodeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400

    code = canonical.code
    if Stock.query.filter_by(user_id=current_user.id, code=code).first():
        return jsonify({"error": "已添加过该资产"}), 409

    s = Stock(
        user_id=current_user.id,
        code=code,
        name=name or canonical.display_code,
        market=canonical.market,
        asset_type=canonical.asset_type,
        note=note,
    )
    db.session.add(s)
    db.session.commit()

    # ===== 新增资产后立即补一轮行情，避免图表空窗 =====
    try:
        if s.asset_type == "fund":
            # 场外基金没有分钟线，直接采集最近净值并写入统一日线表。
            from .portfolio import store_daily_rows
            rows = fetch_fund_daily(s.code, days=60)
            written = store_daily_rows(s.code, rows)
        else:
            today = datetime.now(_BJ).date()
            written = _collect_minute_bars(s, today, 0)
        if written:
            db.session.commit()
            log.info("[%s] 新增资产，立即采集 %d 条行情", code, written)
        else:
            log.info("[%s] 新增资产，暂无可采集行情", code)
    except Exception as exc:
        db.session.rollback()
        log.warning("[%s] 主动采集行情失败: %s", code, exc)

    return jsonify(s.to_dict()), 201


@bp.put("/api/stocks/<int:stock_id>")
@login_required
def update_stock(stock_id: int):
    s = db.session.get(Stock, stock_id)
    if not s or s.user_id != current_user.id:
        return jsonify({"error": "not found"}), 404

    data = request.get_json(silent=True) or {}
    for field in ("name", "note"):
        if field in data:
            setattr(s, field, str(data[field]) if data[field] is not None else "")
    if "market" in data and s.asset_type != "fund":
        market = str(data["market"] or "auto").strip().upper()
        if market not in {"AUTO", "SH", "SZ", "BJ"}:
            return jsonify({"error": "市场必须是 auto/SH/SZ/BJ"}), 400
        s.market = "auto" if market == "AUTO" else market
    if "enabled" in data:
        value = data["enabled"]
        s.enabled = (
            value if isinstance(value, bool)
            else str(value).strip().lower() in {"1", "true", "yes", "on"}
        )
    db.session.commit()
    return jsonify(s.to_dict())


@bp.delete("/api/stocks/<int:stock_id>")
@login_required
def delete_stock(stock_id: int):
    s = db.session.get(Stock, stock_id)
    if not s or s.user_id != current_user.id:
        return jsonify({"error": "not found"}), 404
    # 有持仓或成交记录时必须保留资产主数据，避免结算引用失效。
    has_holding = Holding.query.filter_by(stock_id=s.id).first() is not None
    has_trade = Trade.query.filter_by(stock_id=s.id).first() is not None
    if has_holding or has_trade:
        return jsonify({"error": "该资产已有持仓或成交，不能删除"}), 409
    db.session.delete(s)
    db.session.commit()
    return jsonify({"ok": True})


_VALID_COND_TYPES = {"price_lt", "price_gt", "pct_change_lt",
                     "pct_change_gt", "volume_ratio_gt"}


@bp.post("/api/stocks/<int:stock_id>/conditions")
@login_required
def add_condition(stock_id: int):
    s = db.session.get(Stock, stock_id)
    if not s or s.user_id != current_user.id:
        return jsonify({"error": "not found"}), 404

    data = request.get_json(silent=True) or {}
    ctype = str(data.get("type", "")).strip()
    value = data.get("value")
    if ctype not in _VALID_COND_TYPES:
        return jsonify({"error": "unknown type"}), 400
    if value is None:
        return jsonify({"error": "value required"}), 400

    try:
        numeric_value = float(value)
    except (TypeError, ValueError):
        return jsonify({"error": "阈值必须是数字"}), 400
    if not math.isfinite(numeric_value):
        return jsonify({"error": "阈值必须是有限数字"}), 400

    c = Condition(stock_id=s.id, type=ctype, value=numeric_value)
    db.session.add(c)
    db.session.commit()
    return jsonify(c.to_dict()), 201


@bp.put("/api/conditions/<int:cond_id>")
@login_required
def update_condition(cond_id: int):
    c = db.session.get(Condition, cond_id)
    if not c or c.stock.user_id != current_user.id:
        return jsonify({"error": "not found"}), 404

    data = request.get_json(silent=True) or {}
    if "type" in data:
        ctype = str(data["type"]).strip()
        if ctype not in _VALID_COND_TYPES:
            return jsonify({"error": "unknown type"}), 400
        c.type = ctype
    if "value" in data:
        try:
            c.value = float(data["value"])
        except (TypeError, ValueError):
            return jsonify({"error": "阈值必须是数字"}), 400
        if not math.isfinite(c.value):
            return jsonify({"error": "阈值必须是有限数字"}), 400
    if "enabled" in data:
        value = data["enabled"]
        c.enabled = (
            value if isinstance(value, bool)
            else str(value).strip().lower() in {"1", "true", "yes", "on"}
        )
    db.session.commit()
    return jsonify(c.to_dict())


@bp.delete("/api/conditions/<int:cond_id>")
@login_required
def delete_condition(cond_id: int):
    c = db.session.get(Condition, cond_id)
    if not c or c.stock.user_id != current_user.id:
        return jsonify({"error": "not found"}), 404
    db.session.delete(c)
    db.session.commit()
    return jsonify({"ok": True})
