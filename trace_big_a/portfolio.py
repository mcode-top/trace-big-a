"""持仓、成交、分红与 N+1 结算。

核心规则：
1. 买入费用进入剩余成本，卖出费用从卖出收入扣除。
2. 部分卖出使用移动加权成本释放成本，并累计已实现盈亏。
3. N+1 使用成交日之后第一个已发布估值日；不是简单加一个自然日。
4. 成交、分红和结算都有业务唯一键，定时任务可安全重试。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import db
from .assets import (
    AssetCodeError,
    canonicalize_asset,
    display_code,
    normalize_asset_type,
)
from .feed import fetch_daily, fetch_fund_daily
from .models import DailyBar, Dividend, Holding, Settlement, Stock, Trade

bp = Blueprint("portfolio", __name__)
log = logging.getLogger("trace.portfolio")

BJ = ZoneInfo("Asia/Shanghai")
ZERO = Decimal("0")
MONEY = Decimal("0.01")
QTY = Decimal("0.000001")
_FUND_SYNC_ATTEMPTS: dict[tuple[str, date], datetime] = {}


class PortfolioError(ValueError):
    """可安全返回给用户的持仓业务错误。"""


def _decimal(value, field: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PortfolioError(f"{field}必须是数字") from exc
    if not number.is_finite():
        raise PortfolioError(f"{field}必须是有限数字")
    return number


def _money(value: Decimal) -> Decimal:
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def _quantity(value: Decimal) -> Decimal:
    return value.quantize(QTY, rounding=ROUND_HALF_UP)


def _parse_date(value, field: str, default: date | None = None) -> date:
    if value in (None, ""):
        if default is not None:
            return default
        raise PortfolioError(f"{field}不能为空")
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise PortfolioError(f"{field}格式应为 YYYY-MM-DD") from exc


def _parse_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _next_business_day(value: date) -> date:
    """用于界面预估；真实结算日以第一条新行情日期为准。"""
    result = value + timedelta(days=1)
    while result.weekday() >= 5:
        result += timedelta(days=1)
    return result


def _client_ref(payload: dict) -> str:
    return str(payload.get("client_ref") or "").strip() or uuid4().hex


def _resolve_asset(user_id: int, payload: dict) -> Stock:
    """按 stock_id 或代码查找资产，不存在时创建并加入自选。"""
    stock_id = payload.get("stock_id")
    if stock_id not in (None, ""):
        stock = db.session.get(Stock, int(stock_id))
        if not stock or stock.user_id != user_id:
            raise PortfolioError("资产不存在")
        return stock

    try:
        asset_type = normalize_asset_type(payload.get("asset_type", "stock"))
        canonical = canonicalize_asset(
            payload.get("code", ""),
            asset_type,
            payload.get("market", "auto"),
        )
    except (AssetCodeError, ValueError) as exc:
        raise PortfolioError(str(exc)) from exc

    stock = Stock.query.filter_by(
        user_id=user_id, code=canonical.code,
    ).first()
    if stock:
        if stock.asset_type != canonical.asset_type:
            raise PortfolioError("同一代码已作为其他资产类型存在")
        if payload.get("name"):
            stock.name = str(payload["name"]).strip()[:64]
        return stock

    stock = Stock(
        user_id=user_id,
        code=canonical.code,
        name=str(payload.get("name") or canonical.display_code).strip()[:64],
        market=canonical.market,
        asset_type=canonical.asset_type,
        note=str(payload.get("note") or "").strip()[:256],
        enabled=True,
    )
    db.session.add(stock)
    db.session.flush()
    return stock


def _default_fee_rate(asset_type: str) -> Decimal:
    if asset_type == "fund":
        key = "DEFAULT_FUND_SUBSCRIPTION_RATE"
        fallback = "0.10"
    else:
        key = "DEFAULT_COMMISSION_RATE"
        fallback = "0.03"
    return _decimal(current_app.config.get(key, fallback), key)


def calculate_trade_fees(gross: Decimal, side: str, asset_type: str,
                         payload: dict) -> Decimal:
    """计算单笔费用；payload.fees 可覆盖自动计算。"""
    if payload.get("fees") not in (None, ""):
        fees = _decimal(payload["fees"], "费用")
        if fees < 0:
            raise PortfolioError("费用不能为负数")
        return _money(fees)

    rate_value = payload.get("fee_rate")
    rate = (
        _decimal(rate_value, "费率")
        if rate_value not in (None, "")
        else _default_fee_rate(asset_type)
    )
    if rate < 0:
        raise PortfolioError("费率不能为负数")

    min_fee_value = payload.get("min_fee")
    min_fee = (
        _decimal(min_fee_value, "最低费用")
        if min_fee_value not in (None, "")
        else _decimal(
            current_app.config.get("DEFAULT_MIN_COMMISSION", "0"),
            "最低费用",
        )
    )
    fixed_fee = _decimal(payload.get("fixed_fee", 0), "固定费用")
    if min_fee < 0 or fixed_fee < 0:
        raise PortfolioError("费用不能为负数")

    commission = _money(gross * rate / Decimal("100"))
    if commission < min_fee:
        commission = _money(min_fee)

    # 印花税当前只对股票卖出应用，ETF/基金默认不收取。
    stamp_duty = ZERO
    if side == "sell" and asset_type == "stock":
        stamp_rate = _decimal(
            payload.get(
                "stamp_duty_rate",
                current_app.config.get("DEFAULT_STAMP_DUTY_RATE", "0.05"),
            ),
            "印花税率",
        )
        if stamp_rate < 0:
            raise PortfolioError("印花税率不能为负数")
        stamp_duty = _money(gross * stamp_rate / Decimal("100"))

    return _money(commission + stamp_duty + fixed_fee)


def record_trade(user_id: int, payload: dict) -> tuple[Trade, Holding, bool]:
    """记录买入/卖出并更新持仓，返回 (trade, holding, duplicate)。"""
    client_ref = _client_ref(payload)
    existing = Trade.query.filter_by(
        user_id=user_id, client_ref=client_ref,
    ).first()
    if existing:
        return existing, existing.stock.holding, True

    side = str(payload.get("side", "buy")).strip().lower()
    if side not in {"buy", "sell"}:
        raise PortfolioError("交易方向必须是 buy 或 sell")

    stock = _resolve_asset(user_id, payload)
    price = _decimal(payload.get("price"), "成交价")
    if price <= 0:
        raise PortfolioError("成交价必须大于 0")

    # 支持“5000 份”与“投入 5000 元”两种录入习惯；数量优先。
    if payload.get("quantity") not in (None, ""):
        quantity = _quantity(_decimal(payload["quantity"], "数量"))
        if quantity <= 0:
            raise PortfolioError("数量必须大于 0")
        gross = _money(quantity * price)
    else:
        amount = _decimal(payload.get("amount"), "成交金额")
        if amount <= 0:
            raise PortfolioError("成交金额必须大于 0")
        quantity = _quantity(amount / price)
        if quantity <= 0:
            raise PortfolioError("成交金额换算后的数量必须大于 0")
        gross = _money(quantity * price)

    trade_date = _parse_date(
        payload.get("trade_date"),
        "成交日期",
        default=datetime.now(BJ).date(),
    )
    fees = calculate_trade_fees(gross, side, stock.asset_type, payload)

    holding = Holding.query.filter_by(stock_id=stock.id).first()
    if holding is None:
        if side == "sell":
            raise PortfolioError("没有可卖出的持仓")
        holding = Holding(
            user_id=user_id,
            stock_id=stock.id,
            quantity=ZERO,
            cost_basis=ZERO,
            realized_pnl=ZERO,
            dividend_income=ZERO,
        )
        db.session.add(holding)
        db.session.flush()

    realized = ZERO
    if side == "buy":
        # 买入净支出 = 成交额 + 费用；全部进入剩余成本。
        net_amount = _money(gross + fees)
        holding.quantity = _quantity(Decimal(holding.quantity) + quantity)
        holding.cost_basis = _money(Decimal(holding.cost_basis) + net_amount)
    else:
        available = Decimal(holding.quantity)
        if quantity > available:
            raise PortfolioError(
                f"可卖数量不足，当前仅持有 {available.normalize()} 份"
            )
        net_amount = _money(gross - fees)
        if net_amount < 0:
            raise PortfolioError("卖出费用不能超过成交金额")

        average_cost = Decimal(holding.cost_basis) / available
        released_cost = _money(average_cost * quantity)
        realized = _money(net_amount - released_cost)
        holding.quantity = _quantity(available - quantity)
        holding.cost_basis = _money(Decimal(holding.cost_basis) - released_cost)
        holding.realized_pnl = _money(
            Decimal(holding.realized_pnl) + realized
        )
        if holding.quantity == 0:
            holding.cost_basis = ZERO

    trade = Trade(
        user_id=user_id,
        stock_id=stock.id,
        client_ref=client_ref,
        side=side,
        trade_date=trade_date,
        expected_settlement_date=_next_business_day(trade_date),
        quantity=quantity,
        price=_quantity(price),
        gross_amount=gross,
        fees=fees,
        net_amount=net_amount,
        realized_pnl=realized,
        status="pending",
        note=str(payload.get("note") or "").strip()[:256],
    )
    db.session.add(trade)
    db.session.flush()
    return trade, holding, False


def store_daily_rows(code: str, rows: list[dict]) -> int:
    """把外部日线写入数据库，跳过重复日期。"""
    if not rows:
        return 0
    dates: list[date] = []
    for row in rows:
        try:
            dates.append(date.fromisoformat(str(row["time"])))
        except (KeyError, ValueError):
            continue
    if not dates:
        return 0

    existing = {
        value for (value,) in db.session.query(DailyBar.trade_date).filter(
            DailyBar.code == code,
            DailyBar.trade_date.in_(dates),
        ).all()
    }
    written = 0
    for row in rows:
        try:
            trade_date = date.fromisoformat(str(row["time"]))
            if trade_date in existing:
                continue
            db.session.add(DailyBar(
                code=code,
                trade_date=trade_date,
                open=float(row.get("open") or 0),
                high=float(row.get("high") or 0),
                low=float(row.get("low") or 0),
                close=float(row.get("close") or 0),
                volume=float(row.get("volume") or 0),
            ))
            existing.add(trade_date)
            written += 1
        except (KeyError, TypeError, ValueError):
            continue
    if written:
        db.session.flush()
    return written


def _next_bar(stock: Stock, trade_date: date) -> DailyBar | None:
    return (
        DailyBar.query.filter(
            DailyBar.code == stock.code,
            DailyBar.trade_date > trade_date,
            DailyBar.close > 0,
        )
        .order_by(DailyBar.trade_date.asc())
        .first()
    )


def _load_next_valuation(stock: Stock, trade_date: date) -> int:
    """数据库缺失下一估值日时，按资产类型拉取历史行情。"""
    try:
        rows = (
            fetch_fund_daily(stock.code, days=60)
            if stock.asset_type == "fund"
            else fetch_daily(stock.code, stock.market, days=60)
        )
        return store_daily_rows(stock.code, rows)
    except Exception as exc:
        log.warning("[%s] 下一估值日行情拉取失败: %s",
                    display_code(stock.code, stock.asset_type), exc)
        return 0


def settle_trade(trade: Trade, *, valuation_date: date | None = None,
                 valuation_price: Decimal | None = None,
                 source: str = "daily_bar",
                 allow_network: bool = True) -> Settlement | None:
    """为单笔成交写入结算快照；已结算时直接返回原记录。"""
    if trade.settlement:
        return trade.settlement

    bar = None
    if valuation_date is None or valuation_price is None:
        bar = _next_bar(trade.stock, trade.trade_date)
        if bar is None and allow_network:
            _load_next_valuation(trade.stock, trade.trade_date)
            bar = _next_bar(trade.stock, trade.trade_date)
        if bar is None:
            return None

    final_date = valuation_date or bar.trade_date
    final_price = valuation_price or _decimal(bar.close, "估值价格")
    if final_price <= 0:
        raise PortfolioError("结算价格必须大于 0")

    gross_value = _money(Decimal(trade.quantity) * final_price)
    if trade.side == "buy":
        net_pnl = _money(gross_value - Decimal(trade.net_amount))
    else:
        # 卖出收益在成交时已经锁定，结算记录展示该笔已实现收益。
        net_pnl = _money(Decimal(trade.realized_pnl))

    settlement = Settlement(
        user_id=trade.user_id,
        stock_id=trade.stock_id,
        trade_id=trade.id,
        valuation_date=final_date,
        valuation_price=_quantity(final_price),
        gross_value=gross_value,
        net_pnl=net_pnl,
        source=source,
    )
    trade.status = "settled"
    db.session.add(settlement)
    db.session.flush()
    return settlement


def settle_pending_trades(user_id: int | None = None,
                          allow_network: bool = True) -> dict:
    """批量处理待结算成交；单笔缺行情不会阻断其他成交。"""
    query = Trade.query.filter(Trade.status == "pending")
    if user_id is not None:
        query = query.filter(Trade.user_id == user_id)
    trades = query.order_by(Trade.trade_date.asc(), Trade.id.asc()).all()

    settled = 0
    skipped: list[dict] = []
    for trade in trades:
        try:
            result = settle_trade(trade, allow_network=allow_network)
            if result:
                settled += 1
            else:
                skipped.append({
                    "trade_id": trade.id,
                    "code": display_code(trade.stock.code, trade.stock.asset_type),
                    "reason": "尚无下一估值日行情",
                })
            # 每笔单独提交，防止后一笔并发冲突把前面已结算记录整体回滚。
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            log.warning("[trade=%s] 结算失败: %s", trade.id, exc)
            skipped.append({
                "trade_id": trade.id,
                "code": display_code(trade.stock.code, trade.stock.asset_type),
                "reason": str(exc),
            })
    return {"settled": settled, "skipped": skipped}


def record_dividend(user_id: int, payload: dict) -> tuple[Dividend, bool]:
    """登记现金分红或红利再投，并同步持仓收益。"""
    client_ref = _client_ref(payload)
    existing = Dividend.query.filter_by(
        user_id=user_id, client_ref=client_ref,
    ).first()
    if existing:
        return existing, True

    stock = _resolve_asset(user_id, payload)
    holding = Holding.query.filter_by(stock_id=stock.id).first()
    if not holding or Decimal(holding.quantity) <= 0:
        raise PortfolioError("该资产当前没有持仓")

    amount_per_unit = _decimal(payload.get("amount_per_unit"), "每份分红")
    if amount_per_unit <= 0:
        raise PortfolioError("每份分红必须大于 0")
    entitled_quantity = (
        _quantity(_decimal(payload["quantity"], "分红数量"))
        if payload.get("quantity") not in (None, "")
        else Decimal(holding.quantity)
    )
    if entitled_quantity <= 0:
        raise PortfolioError("分红数量必须大于 0")

    ex_date = _parse_date(payload.get("ex_date"), "除权日期")
    pay_date = _parse_date(payload.get("pay_date"), "派息日期",
                           default=ex_date)
    if pay_date < ex_date:
        raise PortfolioError("派息日期不能早于除权日期")
    fees = _decimal(payload.get("fees", 0), "分红费用")
    if fees < 0:
        raise PortfolioError("分红费用不能为负数")
    gross = _money(amount_per_unit * entitled_quantity)
    net_amount = _money(gross - fees)
    if net_amount < 0:
        raise PortfolioError("分红费用不能超过分红金额")

    reinvested = _parse_bool(payload.get("reinvested"))
    reinvest_price = None
    reinvest_quantity = ZERO
    if reinvested:
        reinvest_price = _decimal(payload.get("reinvest_price"), "再投价格")
        if reinvest_price <= 0:
            raise PortfolioError("再投价格必须大于 0")
        reinvest_quantity = _quantity(net_amount / reinvest_price)
        holding.quantity = _quantity(
            Decimal(holding.quantity) + reinvest_quantity
        )
        # 再投金额本质上是新的持仓成本，避免收益被重复计算。
        holding.cost_basis = _money(
            Decimal(holding.cost_basis) + net_amount
        )

    holding.dividend_income = _money(
        Decimal(holding.dividend_income) + net_amount
    )
    dividend = Dividend(
        user_id=user_id,
        stock_id=stock.id,
        client_ref=client_ref,
        ex_date=ex_date,
        pay_date=pay_date,
        amount_per_unit=_quantity(amount_per_unit),
        gross_amount=gross,
        fees=_money(fees),
        net_amount=net_amount,
        reinvested=reinvested,
        reinvest_price=(
            _quantity(reinvest_price) if reinvest_price is not None else None
        ),
        reinvest_quantity=reinvest_quantity,
        note=str(payload.get("note") or "").strip()[:256],
    )
    db.session.add(dividend)
    db.session.flush()
    return dividend, False


def _latest_bar(code: str) -> DailyBar | None:
    return (
        DailyBar.query.filter(DailyBar.code == code, DailyBar.close > 0)
        .order_by(DailyBar.trade_date.desc())
        .first()
    )


def _holding_payload(holding: Holding) -> dict:
    stock = holding.stock
    latest = _latest_bar(stock.code)
    quantity = Decimal(holding.quantity or 0)
    cost_basis = Decimal(holding.cost_basis or 0)
    realized = Decimal(holding.realized_pnl or 0)
    dividends = Decimal(holding.dividend_income or 0)

    latest_price = Decimal(latest.close) if latest else None
    market_value = (
        _money(quantity * latest_price) if latest_price is not None else None
    )
    unrealized = (
        _money(market_value - cost_basis)
        if market_value is not None else None
    )
    total_pnl = (
        _money(realized + dividends + unrealized)
        if unrealized is not None else _money(realized + dividends)
    )
    average_cost = (
        _quantity(cost_basis / quantity) if quantity > 0 else ZERO
    )

    pending_trades = [
        trade.to_dict()
        for trade in sorted(holding.stock.trades, key=lambda item: item.id)
        if trade.status == "pending"
    ]
    latest_settlement = None
    settled_trades = [
        trade for trade in holding.stock.trades
        if trade.status == "settled" and trade.settlement
    ]
    if settled_trades:
        latest_settlement = max(
            settled_trades,
            key=lambda item: (item.settlement.valuation_date, item.id),
        ).settlement.to_dict()

    return {
        "id": holding.id,
        "stock_id": stock.id,
        "code": display_code(stock.code, stock.asset_type),
        "internal_code": stock.code,
        "name": stock.name or display_code(stock.code, stock.asset_type),
        "asset_type": stock.asset_type,
        "asset_type_label": {
            "stock": "股票", "etf": "ETF", "fund": "基金",
        }.get(stock.asset_type, stock.asset_type),
        "market": stock.market,
        "quantity": float(quantity),
        "average_cost": float(average_cost),
        "cost_basis": float(_money(cost_basis)),
        "latest_price": float(latest_price) if latest_price is not None else None,
        "latest_price_date": latest.trade_date.isoformat() if latest else None,
        "market_value": float(market_value) if market_value is not None else None,
        "unrealized_pnl": float(unrealized) if unrealized is not None else None,
        "realized_pnl": float(_money(realized)),
        "dividend_income": float(_money(dividends)),
        "total_pnl": float(total_pnl),
        "pending_trades": pending_trades,
        "latest_settlement": latest_settlement,
    }


def portfolio_snapshot(user_id: int) -> dict:
    """生成持仓页面所需的持仓、汇总与待结算列表。"""
    holdings = (
        Holding.query.join(Stock)
        .filter(Holding.user_id == user_id)
        .order_by(Holding.id.desc())
        .all()
    )
    all_items = [_holding_payload(item) for item in holdings]
    items = [
        item for item, holding in zip(all_items, holdings)
        if Decimal(holding.quantity or 0) > 0
    ]

    total_cost = sum(
        (Decimal(str(item["cost_basis"])) for item in items), ZERO,
    )
    total_market = sum(
        (
            Decimal(str(item["market_value"]))
            for item in items if item["market_value"] is not None
        ),
        ZERO,
    )
    total_unrealized = sum(
        (
            Decimal(str(item["unrealized_pnl"]))
            for item in items if item["unrealized_pnl"] is not None
        ),
        ZERO,
    )
    total_realized = sum(
        (Decimal(str(item["realized_pnl"])) for item in all_items), ZERO,
    )
    total_dividends = sum(
        (Decimal(str(item["dividend_income"])) for item in all_items), ZERO,
    )
    pending_count = sum(len(item["pending_trades"]) for item in all_items)

    trade_fees = (
        db.session.query(func.coalesce(func.sum(Trade.fees), 0))
        .filter(Trade.user_id == user_id)
        .scalar()
    )
    dividend_fees = (
        db.session.query(func.coalesce(func.sum(Dividend.fees), 0))
        .filter(Dividend.user_id == user_id)
        .scalar()
    )

    return {
        "holdings": items,
        "summary": {
            "holding_count": len(items),
            "total_cost": float(_money(total_cost)),
            "total_market_value": float(_money(total_market)),
            "unrealized_pnl": float(_money(total_unrealized)),
            "realized_pnl": float(_money(total_realized)),
            "dividend_income": float(_money(total_dividends)),
            "total_pnl": float(_money(
                total_realized + total_dividends + total_unrealized
            )),
            "total_fees": float(_money(
                Decimal(trade_fees or 0) + Decimal(dividend_fees or 0)
            )),
            "pending_settlements": pending_count,
            "valuation_complete": all(
                item["market_value"] is not None for item in items
            ),
        },
    }


def run_portfolio_job(app) -> dict:
    """盘后补基金净值并结算待处理成交。"""
    with app.app_context():
        now = datetime.now(BJ).replace(tzinfo=None)
        # 基金净值通常在交易日 16:00 后更新。节假日没有新净值，任务会安全跳过。
        if now.weekday() >= 5 or now.time() < time(16, 0):
            return {"settled": 0, "skipped": []}

        funds = Stock.query.filter_by(asset_type="fund", enabled=True).all()
        for stock in funds:
            latest = _latest_bar(stock.code)
            if latest and latest.trade_date >= now.date():
                continue
            attempt_key = (stock.code, now.date())
            last_attempt = _FUND_SYNC_ATTEMPTS.get(attempt_key)
            # 节假日上游不会发布新净值；同一基金每小时最多重试一次。
            if last_attempt and (now - last_attempt).total_seconds() < 3600:
                continue
            _FUND_SYNC_ATTEMPTS[attempt_key] = now
            try:
                rows = fetch_fund_daily(stock.code, days=60)
                store_daily_rows(stock.code, rows)
            except Exception as exc:
                log.warning("[%s] 盘后净值采集失败: %s", stock.code, exc)

        result = settle_pending_trades(allow_network=True)
        db.session.commit()
        return result


@bp.get("/api/portfolio")
@login_required
def api_portfolio():
    return jsonify(portfolio_snapshot(current_user.id))


@bp.get("/api/trades")
@login_required
def api_trades():
    limit = min(max(int(request.args.get("limit", 100)), 1), 500)
    trades = (
        Trade.query.filter_by(user_id=current_user.id)
        .order_by(Trade.trade_date.desc(), Trade.id.desc())
        .limit(limit)
        .all()
    )
    return jsonify([trade.to_dict() for trade in trades])


@bp.get("/api/dividends")
@login_required
def api_dividends():
    limit = min(max(int(request.args.get("limit", 100)), 1), 500)
    dividends = (
        Dividend.query.filter_by(user_id=current_user.id)
        .order_by(Dividend.pay_date.desc(), Dividend.id.desc())
        .limit(limit)
        .all()
    )
    return jsonify([dividend.to_dict() for dividend in dividends])


@bp.post("/api/trades")
@login_required
def api_add_trade():
    payload = request.get_json(silent=True) or {}
    try:
        trade, holding, duplicate = record_trade(current_user.id, payload)
        db.session.commit()
        log.info(
            "成交入账 user=%s code=%s side=%s qty=%s duplicate=%s",
            current_user.id, trade.stock.code, trade.side,
            trade.quantity, duplicate,
        )
        return jsonify({
            "trade": trade.to_dict(),
            "holding": _holding_payload(holding),
            "duplicate": duplicate,
        }), 200 if duplicate else 201
    except PortfolioError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    except IntegrityError:
        # 并发双击时，唯一约束保证只入账一次。
        db.session.rollback()
        existing = Trade.query.filter_by(
            user_id=current_user.id,
            client_ref=str(payload.get("client_ref") or ""),
        ).first()
        if existing:
            return jsonify({
                "trade": existing.to_dict(),
                "holding": _holding_payload(existing.stock.holding),
                "duplicate": True,
            }), 200
        raise


@bp.post("/api/dividends")
@login_required
def api_add_dividend():
    payload = request.get_json(silent=True) or {}
    try:
        dividend, duplicate = record_dividend(current_user.id, payload)
        db.session.commit()
        return jsonify({
            "dividend": dividend.to_dict(),
            "duplicate": duplicate,
        }), 200 if duplicate else 201
    except PortfolioError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400


@bp.post("/api/settlements/run")
@login_required
def api_run_settlements():
    payload = request.get_json(silent=True) or {}
    allow_network = _parse_bool(payload.get("allow_network"), True)
    result = settle_pending_trades(
        user_id=current_user.id,
        allow_network=allow_network,
    )
    db.session.commit()
    return jsonify(result)


@bp.post("/api/settlements/<int:trade_id>")
@login_required
def api_manual_settlement(trade_id: int):
    """手工结算入口，用于行情源延迟或用户核对账目。"""
    trade = db.session.get(Trade, trade_id)
    if not trade or trade.user_id != current_user.id:
        return jsonify({"error": "成交不存在"}), 404
    if trade.settlement:
        return jsonify({"settlement": trade.settlement.to_dict(), "duplicate": True})

    payload = request.get_json(silent=True) or {}
    try:
        valuation_date = _parse_date(
            payload.get("valuation_date"), "估值日期",
            default=_next_business_day(trade.trade_date),
        )
        price_value = payload.get("valuation_price")
        if price_value in (None, ""):
            settlement = settle_trade(
                trade,
                allow_network=True,
            )
        else:
            settlement = settle_trade(
                trade,
                valuation_date=valuation_date,
                valuation_price=_decimal(price_value, "估值价格"),
                source="manual",
                allow_network=False,
            )
        if settlement is None:
            db.session.rollback()
            return jsonify({"error": "尚无可用的下一估值日行情"}), 422
        db.session.commit()
        return jsonify({"settlement": settlement.to_dict(), "duplicate": False})
    except PortfolioError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
