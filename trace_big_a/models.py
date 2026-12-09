"""数据模型。单用户、资产自选、告警、行情、持仓与结算。"""
from datetime import datetime

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from . import db
from .assets import display_code


# ===== 用户 =====
# 单用户：admin，账号密码从环境变量初始化，不支持注册
class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    stocks = db.relationship("Stock", backref="user", cascade="all, delete-orphan")
    alerts = db.relationship("Alert", backref="user", cascade="all, delete-orphan")
    holdings = db.relationship("Holding", back_populates="user",
                               cascade="all, delete-orphan")
    trades = db.relationship("Trade", back_populates="user",
                             cascade="all, delete-orphan")
    dividends = db.relationship("Dividend", back_populates="user",
                                cascade="all, delete-orphan")

    def set_password(self, pwd: str):
        self.password_hash = generate_password_hash(pwd)

    def check_password(self, pwd: str) -> bool:
        return check_password_hash(self.password_hash, pwd)


# ===== 自选股 =====
class Stock(db.Model):
    __tablename__ = "stocks"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    code = db.Column(db.String(8), nullable=False)
    name = db.Column(db.String(64), default="")
    market = db.Column(db.String(8), default="auto")   # auto / SH / SZ / BJ / OF
    asset_type = db.Column(db.String(16), nullable=False, default="stock",
                           server_default="stock", index=True)  # stock / etf / fund
    note = db.Column(db.String(256), default="")
    enabled = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    conditions = db.relationship("Condition", backref="stock", cascade="all, delete-orphan")
    holding = db.relationship("Holding", back_populates="stock", uselist=False,
                              cascade="all, delete-orphan")
    trades = db.relationship("Trade", back_populates="stock",
                             cascade="all, delete-orphan")
    dividends = db.relationship("Dividend", back_populates="stock",
                                cascade="all, delete-orphan")

    __table_args__ = (db.UniqueConstraint("user_id", "code"),)

    def to_dict(self):
        return {
            "id": self.id, "code": self.code, "name": self.name,
            "display_code": display_code(self.code, self.asset_type),
            "market": self.market, "asset_type": self.asset_type,
            "asset_type_label": {
                "stock": "股票", "etf": "ETF", "fund": "基金",
            }.get(self.asset_type, self.asset_type),
            "note": self.note, "enabled": self.enabled,
            "conditions": [c.to_dict() for c in self.conditions],
        }


# ===== 告警条件 =====
class Condition(db.Model):
    __tablename__ = "conditions"
    id = db.Column(db.Integer, primary_key=True)
    stock_id = db.Column(db.Integer, db.ForeignKey("stocks.id"), nullable=False)
    type = db.Column(db.String(32), nullable=False)
    # type: price_lt / price_gt / pct_change_lt / pct_change_gt / volume_ratio_gt
    value = db.Column(db.Float, nullable=False)
    enabled = db.Column(db.Boolean, default=True)
    last_triggered_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id, "type": self.type, "value": self.value,
            "enabled": self.enabled,
            "last_triggered_at": self.last_triggered_at.isoformat() if self.last_triggered_at else None,
        }


# ===== 告警历史 =====
class Alert(db.Model):
    __tablename__ = "alerts"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    stock_id = db.Column(db.Integer, db.ForeignKey("stocks.id"))
    condition_id = db.Column(db.Integer, db.ForeignKey("conditions.id"))
    stock_code = db.Column(db.String(8), nullable=False)
    stock_name = db.Column(db.String(64), default="")
    condition_type = db.Column(db.String(32))
    threshold = db.Column(db.Float)
    actual_value = db.Column(db.Float)
    price = db.Column(db.Float)
    triggered_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    notified = db.Column(db.Boolean, default=False)
    notified_channels = db.Column(db.String(128))

    def to_dict(self):
        t = self.triggered_at.strftime("%Y-%m-%d %H:%M:%S") if self.triggered_at else ""
        return {
            "id": self.id,
            "stock_code": self.stock_code,
            "stock_name": self.stock_name,
            "condition_type": self.condition_type,
            "threshold": self.threshold,
            "actual_value": self.actual_value,
            "price": self.price,
            "triggered_at": t,
            "notified": self.notified,
            "notified_channels": self.notified_channels or "",
        }


# ===== 服务端永久存储的行情数据 =====

class MinuteTick(db.Model):
    """每分钟数据。两种写入方式共存：
      1) 60s 行情快照 → 只填 price/prev_close/pct_change/volume_ratio（volume/amount 为 None）
      2) 腾讯分钟线全量 upsert → 每根 HHMM 都带 volume/amount
    唯一键：code + tick_at。
    """
    __tablename__ = "minute_ticks"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(8), nullable=False, index=True)
    # 东八区 时间戳（naive datetime，无 tz info，约定为 Asia/Shanghai）
    tick_at = db.Column(db.DateTime, nullable=False, index=True)
    price = db.Column(db.Float, default=0)
    prev_close = db.Column(db.Float, default=0)
    pct_change = db.Column(db.Float, default=0)
    volume_ratio = db.Column(db.Float, default=0)
    volume = db.Column(db.Float, nullable=True)     # 新增：成交量（来自分钟线）
    amount = db.Column(db.Float, nullable=True)     # 新增：成交额（来自分钟线）

    __table_args__ = (
        db.Index("ix_minute_code_time", "code", "tick_at"),
        db.UniqueConstraint("code", "tick_at", name="uq_minute_code_tick"),
    )


class DailyBar(db.Model):
    """每日 K 线（UTC+8 自然日）。"""
    __tablename__ = "daily_bars"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(8), nullable=False, index=True)
    trade_date = db.Column(db.Date, nullable=False, index=True)
    open = db.Column(db.Float, default=0)
    high = db.Column(db.Float, default=0)
    low = db.Column(db.Float, default=0)
    close = db.Column(db.Float, default=0)
    volume = db.Column(db.Float, default=0)

    __table_args__ = (db.UniqueConstraint("code", "trade_date"),)


# ===== 持仓与结算 =====

class Holding(db.Model):
    """当前持仓。

    cost_basis 是包含买入费用的剩余总成本；均价按 cost_basis / quantity
    实时计算，不单独保存，避免两个字段不一致。
    """
    __tablename__ = "holdings"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    stock_id = db.Column(db.Integer, db.ForeignKey("stocks.id"), nullable=False)
    quantity = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    cost_basis = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    realized_pnl = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    dividend_income = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow,
                           onupdate=datetime.utcnow)

    user = db.relationship("User", back_populates="holdings")
    stock = db.relationship("Stock", back_populates="holding")

    __table_args__ = (db.UniqueConstraint("stock_id", name="uq_holding_stock"),)


class Trade(db.Model):
    """不可重复入账的买入/卖出流水。"""
    __tablename__ = "trades"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    stock_id = db.Column(db.Integer, db.ForeignKey("stocks.id"), nullable=False, index=True)
    client_ref = db.Column(db.String(64), nullable=False)
    side = db.Column(db.String(8), nullable=False)  # buy / sell
    trade_date = db.Column(db.Date, nullable=False, index=True)
    expected_settlement_date = db.Column(db.Date)
    quantity = db.Column(db.Numeric(20, 6), nullable=False)
    price = db.Column(db.Numeric(20, 6), nullable=False)
    gross_amount = db.Column(db.Numeric(20, 6), nullable=False)
    fees = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    net_amount = db.Column(db.Numeric(20, 6), nullable=False)
    realized_pnl = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    status = db.Column(db.String(16), nullable=False, default="pending", index=True)
    note = db.Column(db.String(256), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", back_populates="trades")
    stock = db.relationship("Stock", back_populates="trades")
    settlement = db.relationship("Settlement", back_populates="trade",
                                 uselist=False, cascade="all, delete-orphan")

    __table_args__ = (
        db.UniqueConstraint("user_id", "client_ref", name="uq_trade_client_ref"),
    )

    def to_dict(self):
        settlement = self.settlement.to_dict() if self.settlement else None
        return {
            "id": self.id,
            "client_ref": self.client_ref,
            "stock_id": self.stock_id,
            "code": display_code(self.stock.code, self.stock.asset_type),
            "name": self.stock.name,
            "asset_type": self.stock.asset_type,
            "side": self.side,
            "trade_date": self.trade_date.isoformat() if self.trade_date else None,
            "expected_settlement_date": (
                self.expected_settlement_date.isoformat()
                if self.expected_settlement_date else None
            ),
            "quantity": float(self.quantity or 0),
            "price": float(self.price or 0),
            "gross_amount": float(self.gross_amount or 0),
            "fees": float(self.fees or 0),
            "net_amount": float(self.net_amount or 0),
            "realized_pnl": float(self.realized_pnl or 0),
            "status": self.status,
            "note": self.note or "",
            "settlement": settlement,
        }


class Settlement(db.Model):
    """成交后的下一估值日结算快照。"""
    __tablename__ = "settlements"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    stock_id = db.Column(db.Integer, db.ForeignKey("stocks.id"), nullable=False, index=True)
    trade_id = db.Column(db.Integer, db.ForeignKey("trades.id"), nullable=False)
    valuation_date = db.Column(db.Date, nullable=False)
    valuation_price = db.Column(db.Numeric(20, 6), nullable=False)
    gross_value = db.Column(db.Numeric(20, 6), nullable=False)
    net_pnl = db.Column(db.Numeric(20, 6), nullable=False)
    source = db.Column(db.String(32), default="daily_bar")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    trade = db.relationship("Trade", back_populates="settlement")

    __table_args__ = (
        db.UniqueConstraint("trade_id", name="uq_settlement_trade"),
    )

    def to_dict(self):
        return {
            "id": self.id,
            "valuation_date": self.valuation_date.isoformat(),
            "valuation_price": float(self.valuation_price or 0),
            "gross_value": float(self.gross_value or 0),
            "net_pnl": float(self.net_pnl or 0),
            "source": self.source,
        }


class Dividend(db.Model):
    """现金分红或红利再投记录。"""
    __tablename__ = "dividends"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    stock_id = db.Column(db.Integer, db.ForeignKey("stocks.id"), nullable=False, index=True)
    client_ref = db.Column(db.String(64), nullable=False)
    ex_date = db.Column(db.Date, nullable=False)
    pay_date = db.Column(db.Date, nullable=False)
    amount_per_unit = db.Column(db.Numeric(20, 6), nullable=False)
    gross_amount = db.Column(db.Numeric(20, 6), nullable=False)
    fees = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    net_amount = db.Column(db.Numeric(20, 6), nullable=False)
    reinvested = db.Column(db.Boolean, nullable=False, default=False)
    reinvest_price = db.Column(db.Numeric(20, 6))
    reinvest_quantity = db.Column(db.Numeric(20, 6), nullable=False, default=0)
    note = db.Column(db.String(256), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", back_populates="dividends")
    stock = db.relationship("Stock", back_populates="dividends")

    __table_args__ = (
        db.UniqueConstraint("user_id", "client_ref", name="uq_dividend_client_ref"),
    )

    def to_dict(self):
        return {
            "id": self.id,
            "code": display_code(self.stock.code, self.stock.asset_type),
            "name": self.stock.name,
            "asset_type": self.stock.asset_type,
            "ex_date": self.ex_date.isoformat(),
            "pay_date": self.pay_date.isoformat(),
            "amount_per_unit": float(self.amount_per_unit or 0),
            "gross_amount": float(self.gross_amount or 0),
            "fees": float(self.fees or 0),
            "net_amount": float(self.net_amount or 0),
            "reinvested": bool(self.reinvested),
            "reinvest_price": float(self.reinvest_price or 0) if self.reinvested else None,
            "reinvest_quantity": float(self.reinvest_quantity or 0),
            "note": self.note or "",
        }


