"""扫描引擎。每 60s 一轮：

  1. 拉行情快照 → 写 MinuteTick（供告警条件判断）
  2. 拉腾讯分钟线 → upsert MinuteTick（266 根 HHMM，带 volume/amount）
  3. 条件判断 → 触发告警
  4. 日K采集（收盘后 / 首次启动）→ upsert DailyBar（真实 OHLCV）

K 线图完全由自己采集的数据驱动，history API 只读 DB 不调 feed。
时间约定：全部 UTC+8（Asia/Shanghai），naive datetime。
"""
from __future__ import annotations

import time
import logging
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from . import db
from .models import Stock, Condition, Alert, MinuteTick, DailyBar
from .dashboard import update_cache
from .notifier import send_alert
from .feed import fetch_snapshot, fetch_minute, fetch_daily

log = logging.getLogger("trace.scanner")

BJ = ZoneInfo("Asia/Shanghai")


def _bj_now() -> datetime:
    return datetime.now(BJ).replace(tzinfo=None)


def _should_collect(dt: datetime) -> bool:
    """采集窗口：工作日 09:25 ~ 15:35（集合竞价 ~ 收盘后缓冲）。"""
    if dt.weekday() >= 5:
        return False
    t = dt.time()
    start = datetime.strptime("09:25", "%H:%M").time()
    end = datetime.strptime("15:35", "%H:%M").time()
    return start <= t <= end


def _condition_hit(cond: Condition, quote: dict) -> tuple[bool, float]:
    price = quote["price"]
    pct = quote["pct_change"]
    vr = quote.get("volume_ratio", 0)
    val = cond.value
    mapping = {
        "price_lt": (price > 0 and price < val, price),
        "price_gt": (price > 0 and price > val, price),
        "pct_change_lt": (pct < val, pct),
        "pct_change_gt": (pct > val, pct),
        "volume_ratio_gt": (vr > 0 and vr > val, vr),
    }
    return mapping.get(cond.type, (False, 0.0))


def _hhmm_to_datetime(today: date, hhmm: str) -> datetime:
    """'0932' → datetime(today, 9, 32)"""
    if len(hhmm) != 4 or not hhmm.isdigit():
        raise ValueError(f"非法分钟时间: {hhmm}")
    h = int(hhmm[:2])
    m = int(hhmm[2:])
    if h > 23 or m > 59:
        raise ValueError(f"非法分钟时间: {hhmm}")
    return datetime.combine(today, datetime.min.time()).replace(hour=h, minute=m)


def _upsert_minute_tick(code: str, tick_at: datetime, price: float,
                        prev_close: float = 0, pct_change: float = 0,
                        volume_ratio: float = 0, volume: float | None = None,
                        amount: float | None = None):
    """SQLite upsert：按 code + tick_at 冲突则更新，否则插入。"""
    stmt = sqlite_insert(MinuteTick).values(
        code=code, tick_at=tick_at, price=price,
        prev_close=prev_close, pct_change=pct_change,
        volume_ratio=volume_ratio, volume=volume, amount=amount,
    ).on_conflict_do_update(
        index_elements=["code", "tick_at"],
        set_=dict(
            price=price, prev_close=prev_close, pct_change=pct_change,
            volume_ratio=volume_ratio,
            volume=volume if volume is not None else MinuteTick.volume,
            amount=amount if amount is not None else MinuteTick.amount,
        ),
    )
    db.session.execute(stmt)


def _upsert_daily_bar(code: str, trade_date: date,
                      open_: float, high: float, low: float,
                      close: float, volume: float):
    stmt = sqlite_insert(DailyBar).values(
        code=code, trade_date=trade_date,
        open=open_, high=high, low=low, close=close, volume=volume,
    ).on_conflict_do_update(
        index_elements=["code", "trade_date"],
        set_=dict(open=open_, high=high, low=low, close=close, volume=volume),
    )
    db.session.execute(stmt)


# ============ 采集核心 ============

def _collect_minute_bars(stock: Stock, today: date, snap_prev_close: float):
    """拉腾讯分钟线 → upsert MinuteTick（266 根，带 volume/amount）。"""
    try:
        raw = fetch_minute(stock.code, stock.market)
    except Exception as exc:
        log.warning("[%s] 分钟线拉取失败: %s", stock.code, exc)
        return 0

    if not raw:
        return 0

    # 只保留交易时段（集合竞价 09:25 ~ 收盘 15:00）
    morning_start = _hhmm_to_datetime(today, "0925")
    morning_end = _hhmm_to_datetime(today, "1130")
    afternoon_start = _hhmm_to_datetime(today, "1300")
    afternoon_end = _hhmm_to_datetime(today, "1500")

    written = 0
    for row in raw:
        hhmm = str(row.get("time", "")).zfill(4)
        try:
            dt = _hhmm_to_datetime(today, hhmm)
        except ValueError:
            continue
        if not ((morning_start <= dt <= morning_end) or
                (afternoon_start <= dt <= afternoon_end)):
            continue

        price = float(row["price"])
        volume = float(row.get("volume", 0))
        amount = float(row.get("amount", 0))
        pct = 0.0
        if snap_prev_close and snap_prev_close > 0:
            pct = round((price - snap_prev_close) / snap_prev_close * 100, 3)

        _upsert_minute_tick(
            code=stock.code, tick_at=dt, price=price,
            prev_close=snap_prev_close, pct_change=pct,
            volume_ratio=0, volume=volume, amount=amount,
        )
        written += 1

    return written


def _fund_snapshot_from_db(stock: Stock) -> dict | None:
    """交易时段内场外基金使用最近已采集净值，避免每分钟请求一次。"""
    bars = (
        DailyBar.query.filter(DailyBar.code == stock.code, DailyBar.close > 0)
        .order_by(DailyBar.trade_date.desc())
        .limit(2)
        .all()
    )
    if not bars:
        return None
    latest = bars[0]
    prev = bars[1] if len(bars) > 1 else latest
    prev_close = float(prev.close or 0)
    nav = float(latest.close or 0)
    pct = (
        round((nav - prev_close) / prev_close * 100, 4)
        if prev_close > 0 else 0.0
    )
    return {
        "name": stock.name or stock.code,
        "price": nav,
        "prev_close": prev_close,
        "pct_change": pct,
        "volume_ratio": 0.0,
        "nav_date": latest.trade_date.isoformat(),
        "_src": "fund_nav_db",
    }


def _collect_daily_bars(stock: Stock, days: int = 15):
    """拉腾讯日K → upsert DailyBar（最近 N 天，真实 OHLCV）。"""
    try:
        raw = fetch_daily(stock.code, stock.market, days=days)
    except Exception as exc:
        log.warning("[%s] 日K拉取失败: %s", stock.code, exc)
        return 0

    if not raw:
        return 0

    written = 0
    for row in raw[-days:]:
        trade_date = datetime.strptime(str(row["time"]), "%Y-%m-%d").date()
        _upsert_daily_bar(
            code=stock.code, trade_date=trade_date,
            open_=float(row["open"]), high=float(row["high"]),
            low=float(row["low"]), close=float(row["close"]),
            volume=float(row.get("volume", 0)),
        )
        written += 1

    return written


# ============ 主扫描 ============

def run_scan(app) -> int:
    now = _bj_now()

    # ===== 采集窗口 guard：不在 09:25~15:35 直接跳过 =====
    if not _should_collect(now):
        log.info("⏸ 不在采集窗口（09:25~15:35 工作日），跳过本轮")
        return 0

    log.info("=== 扫描开始 ===")
    t0 = time.time()
    today = now.date()

    with app.app_context():
        all_assets = Stock.query.filter_by(enabled=True).all()
        if not all_assets:
            log.info("无自选资产，跳过")
            return 0

        market_assets = [s for s in all_assets if s.asset_type != "fund"]
        fund_assets = [s for s in all_assets if s.asset_type == "fund"]
        watchlist = [s.code for s in market_assets]

    # ---- (1) 拉行情快照 ----
    snap = fetch_snapshot(watchlist) if watchlist else {}
    if fund_assets:
        with app.app_context():
            for stock in fund_assets:
                quote = _fund_snapshot_from_db(stock)
                if quote:
                    snap[stock.code] = quote
    if not snap:
        log.warning("快照为空，本轮跳过")
        return 0

    # ---- (2) 行情缓存 + 条件判断 ----
    triggered_count = 0
    cooldown = app.config.get("ALERT_COOLDOWN_SECONDS", 300)
    tick_writes = 0
    minute_bar_writes = 0
    daily_bar_writes = 0

    with app.app_context():
        # 为避免对每个 stock 都单独调 fetch_minute/fetch_daily（太慢），
        # 先构建一个 dict 缓存
        snap_cache: dict[str, dict] = {}
        for s in all_assets:
            q = snap.get(s.code)
            if not q:
                continue
            snap_cache[s.code] = q

            # 行情卡片内存缓存
            update_cache(s.user_id, s.code, {
                "name": q["name"] or s.name or s.code,
                "price": q["price"],
                "prev_close": q["prev_close"],
                "pct_change": q["pct_change"],
                "volume_ratio": q.get("volume_ratio", 0),
            })

            # 场外基金没有分钟成交；只把日内估值写入缓存。
            if s.asset_type != "fund":
                _upsert_minute_tick(
                    code=s.code, tick_at=now,
                    price=q["price"], prev_close=q["prev_close"],
                    pct_change=q["pct_change"],
                    volume_ratio=q.get("volume_ratio", 0),
                )
                tick_writes += 1

            # 条件判断 + 告警
            conds = Condition.query.filter_by(stock_id=s.id, enabled=True).all()
            for c in conds:
                hit, actual = _condition_hit(c, q)
                if not hit:
                    continue
                if (c.last_triggered_at
                        and (now - c.last_triggered_at).total_seconds() < cooldown):
                    continue
                c.last_triggered_at = now
                alert = Alert(
                    user_id=s.user_id, stock_id=s.id, condition_id=c.id,
                    stock_code=s.code,
                    stock_name=q["name"] or s.name or s.code,
                    condition_type=c.type, threshold=c.value,
                    actual_value=actual, price=q["price"],
                    triggered_at=now,
                )
                channels = send_alert(app, alert)
                alert.notified = bool(channels)
                alert.notified_channels = ",".join(channels)
                db.session.add(alert)
                triggered_count += 1

        # ---- (3) 分钟线 upsert（每个自选股拉一次完整分时） ----
        for s in market_assets:
            q = snap_cache.get(s.code, {})
            prev_close = q.get("prev_close", 0) or 0
            minute_bar_writes += _collect_minute_bars(s, today, prev_close)

        # ---- (4) 日K upsert ----
        # 按每个资产的最新日期判断，而不是用总条数阈值。原逻辑超过
        # “资产数 × 20” 后会永久停止更新当日日 K。
        daily_targets: list[Stock] = []
        for stock in market_assets:
            latest = (
                DailyBar.query.filter_by(code=stock.code)
                .order_by(DailyBar.trade_date.desc())
                .first()
            )
            if latest is None:
                daily_targets.append(stock)
                continue
            if now.time() >= datetime.strptime("15:00", "%H:%M").time() \
                    and latest.trade_date < today:
                daily_targets.append(stock)

        for stock in daily_targets:
            daily_bar_writes += _collect_daily_bars(stock, days=20)

        db.session.commit()

    src = next((v.get("_src", "?") for v in snap.values()), "?")
    log.info(
        "=== 扫描完成 · %.2fs · 行情源=%s · 资产数=%d · 触发=%d · "
        "快照点=%d · 分钟bar=%d · 日K=%d ===",
        time.time() - t0, src, len(all_assets), triggered_count,
        tick_writes, minute_bar_writes, daily_bar_writes,
    )
    return triggered_count
