"""资产识别、持仓成本、分红与 N+1 结算回归测试。"""
from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

from trace_big_a import create_app, db
from trace_big_a.assets import canonicalize_asset
from trace_big_a.models import DailyBar, Holding, Stock, Trade


class PortfolioTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "SCHEDULER_ENABLED": False,
            },
            start_background_jobs=False,
        )
        self.client = self.app.test_client()
        response = self.client.post("/login", data={
            "username": self.app.config["ADMIN_USERNAME"],
            "password": self.app.config["ADMIN_PASSWORD"],
        })
        self.assertEqual(response.status_code, 302)

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()

    def test_asset_market_and_namespace(self):
        self.assertEqual(canonicalize_asset("159915", "etf").market, "SZ")
        self.assertEqual(canonicalize_asset("510300", "etf").market, "SH")
        fund = canonicalize_asset("000001.OF", "fund")
        stock = canonicalize_asset("000001", "stock")
        self.assertEqual(fund.code, "OF000001")
        self.assertEqual(stock.code, "000001")
        self.assertEqual(fund.market, "OF")

    def test_dashboard_renders_portfolio_controls(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("持仓与 N+1 结算", html)
        self.assertIn("记录买入", html)

    @patch("trace_big_a.stocks._collect_minute_bars", return_value=0)
    def test_add_shenzhen_etf_uses_sz_market(self, _collect):
        response = self.client.post("/api/stocks", json={
            "code": "159915",
            "name": "创业板ETF",
            "asset_type": "etf",
            "market": "auto",
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.get_json()["market"], "SZ")

    def test_amount_input_converts_to_quantity(self):
        response = self.client.post("/api/trades", json={
            "client_ref": "amount-mode",
            "asset_type": "fund",
            "code": "000001",
            "amount": 5000,
            "price": 1.25,
            "fee_rate": 0,
            "trade_date": "2026-12-07",
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        trade = response.get_json()["trade"]
        self.assertEqual(trade["quantity"], 4000.0)
        self.assertEqual(trade["gross_amount"], 5000.0)

    def test_fund_n_plus_one_settlement_after_fee(self):
        response = self.client.post("/api/trades", json={
            "client_ref": "fund-buy-1",
            "asset_type": "fund",
            "code": "000001",
            "name": "测试基金",
            "quantity": 5000,
            "price": 1.2,
            "fee_rate": 0.1,
            "trade_date": "2026-12-07",
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        trade_data = response.get_json()["trade"]
        self.assertEqual(trade_data["fees"], 6.0)
        self.assertEqual(trade_data["net_amount"], 6006.0)
        self.assertEqual(trade_data["status"], "pending")

        with self.app.app_context():
            # 模拟下一交易日已经发布 1.25 的单位净值。
            db.session.add(DailyBar(
                code="OF000001",
                trade_date=date(2026, 12, 8),
                open=1.25, high=1.25, low=1.25, close=1.25, volume=0,
            ))
            db.session.commit()

        result = self.client.post(
            "/api/settlements/run",
            json={"allow_network": False},
        ).get_json()
        self.assertEqual(result["settled"], 1)

        portfolio = self.client.get("/api/portfolio").get_json()
        self.assertEqual(portfolio["summary"]["total_cost"], 6006.0)
        self.assertEqual(portfolio["summary"]["total_market_value"], 6250.0)
        self.assertEqual(portfolio["summary"]["unrealized_pnl"], 244.0)
        settlement = portfolio["holdings"][0]["latest_settlement"]
        self.assertEqual(settlement["valuation_date"], "2026-12-08")
        self.assertEqual(settlement["net_pnl"], 244.0)

    def test_trade_idempotency(self):
        payload = {
            "client_ref": "same-request",
            "asset_type": "stock",
            "code": "600519",
            "quantity": 10,
            "price": 1500,
            "fee_rate": 0,
            "trade_date": "2026-12-07",
        }
        first = self.client.post("/api/trades", json=payload)
        second = self.client.post("/api/trades", json=payload)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.get_json()["duplicate"])

        with self.app.app_context():
            self.assertEqual(Trade.query.count(), 1)
            holding = Holding.query.one()
            self.assertEqual(float(holding.quantity), 10.0)

    def test_partial_sell_uses_weighted_cost(self):
        self.client.post("/api/trades", json={
            "client_ref": "buy-100",
            "asset_type": "stock",
            "code": "600000",
            "quantity": 100,
            "price": 10,
            "fee_rate": 0,
            "trade_date": "2026-12-07",
        })
        response = self.client.post("/api/trades", json={
            "client_ref": "sell-40",
            "side": "sell",
            "stock_id": 1,
            "quantity": 40,
            "price": 12,
            "fee_rate": 0,
            "stamp_duty_rate": 0,
            "trade_date": "2026-12-08",
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        portfolio = self.client.get("/api/portfolio").get_json()
        holding = portfolio["holdings"][0]
        self.assertEqual(holding["quantity"], 60.0)
        self.assertEqual(holding["cost_basis"], 600.0)
        self.assertEqual(holding["realized_pnl"], 80.0)

    def test_closed_position_realized_pnl_remains_in_summary(self):
        self.client.post("/api/trades", json={
            "client_ref": "closed-buy",
            "asset_type": "stock",
            "code": "600036",
            "quantity": 10,
            "price": 10,
            "fee_rate": 0,
            "trade_date": "2026-12-07",
        })
        with self.app.app_context():
            stock = Stock.query.one()
            stock_id = stock.id
        self.client.post("/api/trades", json={
            "client_ref": "closed-sell",
            "side": "sell",
            "stock_id": stock_id,
            "quantity": 10,
            "price": 12,
            "fee_rate": 0,
            "stamp_duty_rate": 0,
            "trade_date": "2026-12-08",
        })
        portfolio = self.client.get("/api/portfolio").get_json()
        self.assertEqual(portfolio["holdings"], [])
        self.assertEqual(portfolio["summary"]["realized_pnl"], 20.0)
        self.assertEqual(portfolio["summary"]["total_pnl"], 20.0)

    def test_cash_dividend_and_reinvestment(self):
        self.client.post("/api/trades", json={
            "client_ref": "dividend-buy",
            "asset_type": "stock",
            "code": "601318",
            "quantity": 100,
            "price": 1,
            "fee_rate": 0,
            "trade_date": "2026-12-07",
        })
        with self.app.app_context():
            stock_id = Stock.query.one().id
        response = self.client.post("/api/dividends", json={
            "client_ref": "dividend-reinvest",
            "stock_id": stock_id,
            "amount_per_unit": 0.2,
            "quantity": 100,
            "ex_date": "2026-12-08",
            "pay_date": "2026-12-08",
            "fees": 0,
            "reinvested": True,
            "reinvest_price": 2,
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        portfolio = self.client.get("/api/portfolio").get_json()
        holding = portfolio["holdings"][0]
        self.assertEqual(holding["quantity"], 110.0)
        self.assertEqual(holding["cost_basis"], 120.0)
        self.assertEqual(holding["dividend_income"], 20.0)

    def test_stock_and_fund_with_same_display_code_coexist(self):
        self.client.post("/api/trades", json={
            "client_ref": "same-code-stock",
            "asset_type": "stock",
            "code": "000001",
            "quantity": 1,
            "price": 10,
            "fee_rate": 0,
        })
        self.client.post("/api/trades", json={
            "client_ref": "same-code-fund",
            "asset_type": "fund",
            "code": "000001",
            "quantity": 1,
            "price": 1,
            "fee_rate": 0,
        })
        with self.app.app_context():
            codes = sorted(stock.code for stock in Stock.query.all())
            self.assertEqual(codes, ["000001", "OF000001"])


if __name__ == "__main__":
    unittest.main()

