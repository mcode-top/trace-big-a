// 大A监控前端逻辑 —— lightweight-charts K线图版
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const h = (tag, attrs = {}, ...children) => {
  const el = document.createElement(tag);
  Object.entries(attrs).forEach(([k, v]) => {
    if (k === "class") el.className = v;
    else if (k === "onclick") el.addEventListener("click", v);
    else if (k === "innerHTML") el.innerHTML = v;
    else if (v !== undefined && v !== null) el.setAttribute(k, v);
  });
  children.flat().forEach(c => { if (c != null) el.append(c.nodeType ? c : document.createTextNode(c)); });
  return el;
};

const api = {
  async get(url) { const r = await fetch(url, { credentials: "same-origin" }); return r.json(); },
  async post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                 credentials: "same-origin", body: JSON.stringify(body) });
    return r.ok ? r.json() : Promise.reject(await r.json());
  },
  async put(url, body) {
    const r = await fetch(url, { method: "PUT", headers: { "Content-Type": "application/json" },
                                 credentials: "same-origin", body: JSON.stringify(body) });
    return r.ok ? r.json() : Promise.reject(await r.json());
  },
  async del(url) {
    const r = await fetch(url, { method: "DELETE", credentials: "same-origin" });
    return r.ok ? r.json() : Promise.reject(await r.json());
  },
};

const A_STYLE = {
  up: "#e63946",     // 涨红
  down: "#2a9d8f",   // 跌绿
};

// ============ Dashboard ============
class Dashboard {
  constructor() {
    this.stocks = [];
    this.quotes = [];
    this.portfolio = { holdings: [], summary: {} };
    this.selectedStock = null;
    this.chartRange = "minute";     // minute | daily
    this.chart = null;              // LightweightCharts chart instance
    this.priceSeries = null;        // 当前 price / candles series
    this.volumeSeries = null;       // 当前 histogram
    this._resizeHandler = null;
    this._tradeRef = null;
    this._tradeStockId = null;
    this._dividendHolding = null;
    this.bindEvents();
    this.initChart();
    this.loadAll();
    setInterval(() => this.loadAll(), 15000);
  }

  bindEvents() {
    $("#btn-add-stock").onclick = () => this.openStockModal();
    $("#btn-add-trade").onclick = () => this.openTradeModal();
    $("#btn-run-settlement").onclick = () => this.runSettlement();
    $("#btn-stock-cancel").onclick = () => $("#modal-stock").classList.add("hidden");
    $("#btn-stock-save").onclick = () => this.saveStock();
    $("#btn-trade-cancel").onclick = () => $("#modal-trade").classList.add("hidden");
    $("#btn-trade-save").onclick = () => this.saveTrade();
    $("#trade-asset-type").onchange = () => {
      $("#trade-fee-rate").value = $("#trade-asset-type").value === "fund" ? "0.10" : "0.03";
    };
    $("#btn-dividend-cancel").onclick = () => $("#modal-dividend").classList.add("hidden");
    $("#btn-dividend-save").onclick = () => this.saveDividend();
    $("#dividend-reinvest").onchange = (e) => {
      $("#reinvest-price-wrap").classList.toggle("hidden", !e.target.checked);
    };
    $("#btn-cond-cancel").onclick = () => $("#modal-condition").classList.add("hidden");
    $("#btn-cond-save").onclick = () => this.saveCondition();
    // K线切换 tab
    $$(".chart-tab").forEach(tab => {
      tab.onclick = () => {
        $$(".chart-tab").forEach(t => t.classList.remove("active"));
        tab.classList.add("active");
        this.chartRange = tab.dataset.range;
        this.loadChart();
      };
    });
  }

  // ============ Lightweight Charts ============
  initChart() {
    if (typeof LightweightCharts === "undefined") {
      $("#chart-info").textContent = "⚠️ lightweight-charts 未加载，请检查网络";
      return;
    }
    const container = $("#tv-chart");
    this.chart = LightweightCharts.createChart(container, {
      width: container.clientWidth,
      height: container.clientHeight || 420,
      layout: {
        background: { type: "solid", color: "#ffffff" },
        textColor: "#555",
        fontFamily: "-apple-system, PingFang SC, Microsoft YaHei",
      },
      grid: {
        vertLines: { color: "#f0f2f5" },
        horzLines: { color: "#f0f2f5" },
      },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
      },
      rightPriceScale: {
        borderColor: "#e8ecf1",
      },
      timeScale: {
        borderColor: "#e8ecf1",
        timeVisible: true,
        secondsVisible: false,
      },
    });

    // 成交量 histogram（v4.2.0 直接用 addHistogramSeries）
    this.volumeSeries = this.chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
      color: "#aaa",
    });
    this.chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.8, bottom: 0 },
    });

    // 窗口 resize 自适应
    this._resizeHandler = () => {
      if (this.chart) {
        this.chart.applyOptions({ width: container.clientWidth, height: container.clientHeight || 420 });
      }
    };
    window.addEventListener("resize", this._resizeHandler);
  }

  destroyChart() {
    if (this._resizeHandler) window.removeEventListener("resize", this._resizeHandler);
    if (this.chart) this.chart.remove();
    this.chart = null; this.priceSeries = null; this.volumeSeries = null;
  }

  async loadChart() {
    if (!this.selectedStock) {
      $("#chart-info").textContent = "— 选择左侧资产查看 —";
      return;
    }
    if (!this.chart) return;

    const { code, name } = this.selectedStock;
    $("#chart-title-k").textContent = `📊 ${name || code} K线图`;
    $("#chart-info").textContent = "加载中...";

    // 清掉旧的 price series（保留 volume，复用更简单的做法是重设）
    if (this.priceSeries) {
      try { this.chart.removeSeries(this.priceSeries); } catch (e) {}
      this.priceSeries = null;
    }

    try {
      const endpoint = this.chartRange === "minute"
        ? `/api/history/minute/${code}`
        : `/api/history/daily/${code}`;
      const resp = await api.get(endpoint);
      if (resp.error) throw new Error(resp.error);
      const raw = resp.data || [];

      if (!raw.length) {
        $("#chart-info").textContent = "⚠️ 暂无数据（可能是非交易时段）";
        return;
      }

      if (this.chartRange === "minute") {
        this._renderMinute(code, raw);
      } else {
        this._renderDaily(code, raw);
      }
      $("#chart-info").textContent = `${this.chartRange === "minute" ? "今日分时" : "日K"} · 共 ${raw.length} 条`;

    } catch (e) {
      $("#chart-info").textContent = "❌ 加载失败: " + (e.message || e);
    }
  }

  _renderMinute(code, raw) {
    // raw: [{time: "0930", price: 1489.88, volume: 726}]
    // areaSeries: { time: HHMMSS, value }
    // histogram: { time, value, color }
    const priceData = raw.map(r => ({
      time: parseInt(r.time),                    // 0930 → 930
      value: Number(r.price),
    }));
    const firstPrice = Number(raw[0].price);
    const histData = raw.map(r => ({
      time: parseInt(r.time),
      value: Number(r.volume),
      color: Number(r.price) >= firstPrice ? A_STYLE.up : A_STYLE.down,
    }));

    this.priceSeries = this.chart.addAreaSeries({
      lineColor: "#0f3460",
      topColor: "rgba(15,52,96,0.2)",
      bottomColor: "rgba(15,52,96,0.02)",
      lineWidth: 2,
      priceLineVisible: true,
      priceLineColor: "#0f3460",
    });
    this.priceSeries.setData(priceData);
    this.volumeSeries.setData(histData);

    this.chart.timeScale().fitContent();
  }

  _renderDaily(code, raw) {
    // raw: [{time: "2026-12-04", open, high, low, close, volume}]
    const klineData = raw.map(r => ({
      time: r.time,
      open: Number(r.open),
      high: Number(r.high),
      low: Number(r.low),
      close: Number(r.close),
    }));
    const histData = raw.map(r => ({
      time: r.time,
      value: Number(r.volume),
      color: Number(r.close) >= Number(r.open) ? A_STYLE.up : A_STYLE.down,
    }));

    this.priceSeries = this.chart.addCandlestickSeries({
      upColor: A_STYLE.up, downColor: A_STYLE.down,
      borderUpColor: A_STYLE.up, borderDownColor: A_STYLE.down,
      wickUpColor: A_STYLE.up, wickDownColor: A_STYLE.down,
    });
    this.priceSeries.setData(klineData);
    this.volumeSeries.setData(histData);

    this.chart.timeScale().fitContent();
  }

  // ============ 主流程 ============
  async loadAll() {
    try {
      const [stocks, quotes, portfolio] = await Promise.all([
        api.get("/api/stocks"),
        api.get("/api/quotes"),
        api.get("/api/portfolio"),
      ]);
      this.stocks = stocks;
      this.quotes = quotes.stocks;
      this.portfolio = portfolio;
      window._lastScanAt = quotes.last_scan_at;
      this.render();
    } catch (e) {}
  }

  render() {
    this.renderStatus();
    this.renderPortfolio();
    this.renderStockList();
    this.renderQuoteCards();
    this.renderConditionTable();
    this.renderAlerts();
  }

  renderPortfolio() {
    const summary = this.portfolio.summary || {};
    const summaryEl = $("#portfolio-summary");
    summaryEl.innerHTML = "";
    const items = [
      ["持仓成本", this.fmtMoney(summary.total_cost), ""],
      ["当前市值", this.fmtMoney(summary.total_market_value), ""],
      ["总净收益", this.fmtMoney(summary.total_pnl), this.pnlClass(summary.total_pnl)],
      ["累计分红", this.fmtMoney(summary.dividend_income), ""],
      ["累计费用", this.fmtMoney(summary.total_fees), ""],
      ["待结算", `${summary.pending_settlements || 0} 笔`, summary.pending_settlements ? "warn-text" : ""],
    ];
    items.forEach(([label, value, cls]) => {
      summaryEl.append(h("div", { class: "summary-item" },
        h("span", {}, label),
        h("strong", { class: cls }, value)
      ));
    });

    const list = $("#holdings-list");
    list.innerHTML = "";
    const holdings = this.portfolio.holdings || [];
    if (!holdings.length) {
      list.append(h("div", { class: "empty-msg" },
        "还没有持仓。点击“记录买入”录入数量、初始成交价和费率。"));
      return;
    }

    holdings.forEach(item => {
      const pending = item.pending_trades || [];
      const settlement = item.latest_settlement;
      const card = h("div", { class: "holding-card" },
        h("div", { class: "holding-head" },
          h("div", {},
            h("span", { class: "holding-name" }, item.name || item.code),
            h("span", { class: "asset-badge" }, item.asset_type_label),
            h("span", { class: "holding-code" }, item.code)
          ),
          h("div", { class: "holding-qty" },
            `${this.fmtQty(item.quantity)} ${item.asset_type === "fund" ? "份" : "股"}`)
        ),
        h("div", { class: "holding-metrics" },
          this.metric("最新价", this.fmtPrice(item.latest_price, item.asset_type), item.latest_price_date || ""),
          this.metric("持仓成本", this.fmtMoney(item.cost_basis), `均价 ${this.fmtPrice(item.average_cost, item.asset_type)}`),
          this.metric("当前市值", this.fmtMoney(item.market_value), ""),
          this.metric("未实现收益", this.fmtMoney(item.unrealized_pnl),
                      "", this.pnlClass(item.unrealized_pnl)),
          this.metric("已实现收益", this.fmtMoney(item.realized_pnl),
                      "", this.pnlClass(item.realized_pnl)),
          this.metric("分红收入", this.fmtMoney(item.dividend_income), "")
        ),
        h("div", { class: "holding-footer" },
          h("div", {},
            pending.length
              ? h("span", { class: "pill pill-warn" },
                  `N+1 待结算 ${pending.length} 笔 · 预计 ${pending[0].expected_settlement_date || "--"}`)
              : settlement
                ? h("span", { class: "pill pill-ok" },
                    `最近结算 ${settlement.valuation_date} · 净盈亏 ${this.fmtMoney(settlement.net_pnl)}`)
                : h("span", { class: "pill pill-ok" }, "已入账，等待下一估值日")
          ),
          h("div", { class: "holding-actions" },
            h("button", {
              class: "btn-small",
              onclick: () => this.openDividendModal(item),
            }, "记录分红"),
            h("button", {
              class: "btn-small",
              onclick: () => this.openSellModal(item),
            }, "卖出")
          )
        )
      );
      list.append(card);
    });
  }

  metric(label, value, sub = "", cls = "") {
    return h("div", { class: "metric" },
      h("span", { class: "metric-label" }, label),
      h("strong", { class: `metric-value ${cls}` }, value),
      sub ? h("small", {}, sub) : null
    );
  }

  renderStatus() {
    const last = window._lastScanAt;
    if (last) {
      $("#last-scan").textContent = "上次扫描: " + new Date(last * 1000).toLocaleTimeString();
      $("#scan-status").textContent = "扫描中 ✓";
      $("#scan-status").className = "pill pill-ok";
    } else {
      $("#scan-status").textContent = "等待首轮扫描";
      $("#scan-status").className = "pill pill-warn";
    }
  }

  renderStockList() {
    const list = $("#stock-list");
    list.innerHTML = "";
    if (!this.stocks.length) {
      list.append(h("div", { class: "empty-msg" }, "还没有自选资产，点击右上角 [+ 添加]"));
      return;
    }
    this.stocks.forEach(s => {
      const q = this.quotes.find(x => x.code === s.code) || {};
      const item = h("div", {
        class: "stock-item" + (!s.enabled ? " disabled" : "")
               + (this.selectedStock?.code === s.code ? " active" : ""),
        onclick: () => { this.selectedStock = s; this.render(); this.loadChart(); }
      },
        h("div", {},
          h("span", { class: "stock-code" }, s.display_code || s.code),
          h("span", { class: "asset-badge" }, s.asset_type_label || s.asset_type),
          h("span", { class: "stock-name" }, s.name || "")
        ),
        h("div", {},
          q.price != null
            ? h("span", { class: "stock-price" + (q.pct_change > 0 ? " up" : q.pct_change < 0 ? " down" : "") },
                this.fmtPrice(q.price, q.asset_type))
            : h("span", { class: "stock-price muted" }, "--"),
          q.pct_change != null
            ? h("div", { class: "stock-change" + (q.pct_change > 0 ? " up" : q.pct_change < 0 ? " down" : "") },
                (q.pct_change > 0 ? "+" : "") + q.pct_change.toFixed(2) + "%")
            : null
        )
      );
      const actions = h("div", { style: "display:flex;gap:2px;" });
      actions.append(
        h("button", { class: "icon-btn", onclick: (e) => { e.stopPropagation(); this.openConditionModal(s); },
                      title: "添加条件" }, "+条件"),
        h("button", { class: "icon-btn", onclick: (e) => { e.stopPropagation(); this.toggleStock(s); },
                      title: "启用/停用" }, s.enabled ? "⏸" : "▶"),
        h("button", { class: "icon-btn icon-btn-del", onclick: (e) => { e.stopPropagation(); this.delStock(s); },
                      title: "删除" }, "✕"),
      );
      item.append(actions);
      list.append(item);
    });
  }

  renderQuoteCards() {
    const container = $("#quote-cards");
    container.innerHTML = "";
    if (!this.quotes.length) { container.append(h("div", { class: "empty-msg", style: "grid-column:1/-1" }, "等待行情...")); return; }
    this.quotes.forEach(q => {
      const stock = this.stocks.find(s => s.code === q.code);
      const pct = q.pct_change;
      const card = h("div", {
        class: "quote-card" + (q.stale ? "" : ""),
        style: this.selectedStock?.code === q.code ? "border-color:var(--primary)" : "",
        onclick: () => { this.selectedStock = stock; this.render(); this.loadChart(); }
      },
        h("div", { class: "q-head" },
          h("div", {},
            h("span", { class: "q-name" }, q.name || q.display_code || q.code),
            h("span", { class: "asset-badge" }, q.asset_type === "fund" ? "基金" : q.asset_type === "etf" ? "ETF" : "股票"),
            h("span", { class: "q-code" }, " " + (q.display_code || q.code))
          ),
          q.stale
            ? h("span", { class: "q-stale" }, "数据过期")
            : h("span", { class: "muted", style: "font-size:11px" },
                q.quote_kind === "nav" ? "净值" : q.quote_kind === "daily" ? "日线" : "实时")
        ),
        q.price != null
          ? h("div", { class: "q-price " + (pct > 0 ? "up" : pct < 0 ? "down" : "") }, this.fmtPrice(q.price, q.asset_type))
          : h("div", { class: "q-price muted" }, "--"),
        h("div", { class: "q-sub" },
          h("span", { class: pct > 0 ? "up" : pct < 0 ? "down" : "" },
            pct != null ? ((pct > 0 ? "+" : "") + pct.toFixed(2) + "%") : "涨跌: --"),
          h("span", {}, "昨收 " + (q.prev_close ? this.fmtPrice(q.prev_close, q.asset_type) : "--")),
        ),
        h("div", { class: "q-sub" },
          h("span", {}, q.volume_ratio != null && q.volume_ratio > 0 ? "量比 " + q.volume_ratio.toFixed(2) : ""),
          h("span", {}, q.scanned_at ? "扫描 " + new Date(q.scanned_at * 1000).toLocaleTimeString() : "")
        )
      );
      container.append(card);
    });
  }

  renderConditionTable() {
    const tbl = $("#condition-table");
    tbl.innerHTML = "";
    tbl.append(h("tr", {},
      h("th", {}, "资产"), h("th", {}, "条件"), h("th", {}, "阈值"),
      h("th", {}, "状态"), h("th", {}, "操作")
    ));
    let any = false;
    this.stocks.forEach(s => {
      s.conditions.forEach(c => {
        any = true;
        tbl.append(h("tr", {},
          h("td", {}, s.name || s.code),
          h("td", {}, this.condLabel(c.type)),
          h("td", {}, String(c.value)),
          h("td", {}, c.enabled ? h("span", { class: "pill pill-ok" }, "启用") : h("span", { class: "pill pill-warn" }, "停用")),
          h("td", {},
            h("button", { class: "link-btn", onclick: () => this.toggleCondition(c) }, c.enabled ? "停用" : "启用"),
            h("button", { class: "link-btn", onclick: () => this.editCondition(s, c) }, "编辑"),
            h("button", { class: "link-btn", onclick: () => this.delCondition(c) }, "删除"),
          )
        ));
      });
    });
    if (!any) tbl.append(h("tr", {}, h("td", { class: "empty-msg", colspan: 5 }, "还没有条件，点股票旁的 [+条件] 添加")));
  }

  async renderAlerts() {
    const list = $("#alert-list");
    list.innerHTML = "";
    try {
      const alerts = await api.get("/api/alerts?limit=5");
      if (!alerts.length) {
        list.append(h("div", { class: "empty-msg" }, "暂无告警"));
        return;
      }
      alerts.forEach(a => {
        list.append(h("div", { class: "alert-item" },
          h("div", { class: "alert-time" }, a.triggered_at),
          h("div", { class: "alert-summary" },
            `${a.stock_name}(${a.stock_code}) ${this.condLabel(a.condition_type)} ${a.threshold} → 实际 ${a.actual_value}`
          )
        ));
      });
    } catch (e) {}
  }

  // ============ Modal ============
  openStockModal() {
    $("#inp-code").value = ""; $("#inp-name").value = "";
    $("#inp-asset-type").value = "stock";
    $("#inp-market").value = "auto"; $("#inp-note").value = "";
    $("#modal-stock").classList.remove("hidden");
  }
  async saveStock() {
    try {
      const s = await api.post("/api/stocks", {
        code: $("#inp-code").value.trim().toUpperCase(),
        name: $("#inp-name").value.trim(),
        asset_type: $("#inp-asset-type").value,
        market: $("#inp-market").value,
        note: $("#inp-note").value.trim(),
      });
      $("#modal-stock").classList.add("hidden");
      await this.loadAll();
      this.selectedStock = s;
      await this.loadChart();
    } catch (e) { this.showError(e, "保存失败"); }
  }

  openTradeModal() {
    this._tradeRef = this.newClientRef();
    this._tradeStockId = null;
    $("#trade-title").textContent = "记录买入";
    $("#trade-side").value = "buy";
    $("#trade-asset-type").value = "stock";
    $("#trade-code").value = "";
    $("#trade-name").value = "";
    $("#trade-date").value = this.today();
    $("#trade-quantity").value = "5000";
    $("#trade-price").value = "";
    $("#trade-amount").value = "";
    $("#trade-fee-rate").value = "0.03";
    $("#trade-fixed-fee").value = "0";
    $("#modal-trade").classList.remove("hidden");
  }

  async saveTrade() {
    const stockId = this._tradeStockId;
    const payload = {
      client_ref: this._tradeRef || this.newClientRef(),
      side: $("#trade-side").value,
      asset_type: $("#trade-asset-type").value,
      code: $("#trade-code").value.trim(),
      name: $("#trade-name").value.trim(),
      trade_date: $("#trade-date").value,
      quantity: $("#trade-quantity").value.trim()
        ? parseFloat($("#trade-quantity").value) : undefined,
      price: parseFloat($("#trade-price").value),
      amount: $("#trade-amount").value.trim()
        ? parseFloat($("#trade-amount").value) : undefined,
      fee_rate: parseFloat($("#trade-fee-rate").value || "0"),
      fixed_fee: parseFloat($("#trade-fixed-fee").value || "0"),
    };
    if (stockId) payload.stock_id = stockId;
    if (!payload.code && !stockId) { alert("请输入资产代码"); return; }
    if ((payload.quantity === undefined || !Number.isFinite(payload.quantity) || payload.quantity <= 0)
        && (payload.amount === undefined || !Number.isFinite(payload.amount) || payload.amount <= 0)) {
      alert("数量和成交金额至少填一项，且必须大于 0"); return;
    }
    if (!Number.isFinite(payload.price) || payload.price <= 0) {
      alert("成交价必须大于 0"); return;
    }

    const button = $("#btn-trade-save");
    button.disabled = true;
    try {
      const result = await api.post("/api/trades", payload);
      $("#modal-trade").classList.add("hidden");
      await this.loadAll();
      if (result.duplicate) alert("该笔成交已入账，未重复计算。");
    } catch (e) {
      this.showError(e, "入账失败");
    } finally {
      button.disabled = false;
    }
  }

  openSellModal(holding) {
    this._tradeRef = this.newClientRef();
    this._tradeStockId = holding.stock_id;
    $("#trade-title").textContent = `记录卖出 · ${holding.name || holding.code}`;
    $("#trade-side").value = "sell";
    $("#trade-asset-type").value = holding.asset_type;
    $("#trade-code").value = holding.code;
    $("#trade-name").value = holding.name || "";
    $("#trade-date").value = this.today();
    $("#trade-quantity").value = holding.quantity;
    $("#trade-price").value = holding.latest_price || "";
    $("#trade-amount").value = "";
    $("#trade-fee-rate").value = holding.asset_type === "fund" ? "0.10" : "0.03";
    $("#trade-fixed-fee").value = "0";
    $("#modal-trade").classList.remove("hidden");
  }

  async runSettlement() {
    const button = $("#btn-run-settlement");
    button.disabled = true;
    button.textContent = "结算中...";
    try {
      const result = await api.post("/api/settlements/run", { allow_network: true });
      const skipped = result.skipped || [];
      await this.loadAll();
      if (skipped.length) {
        alert(`已结算 ${result.settled} 笔，${skipped.length} 笔暂无下一估值日行情。`);
      } else {
        alert(`结算完成：${result.settled} 笔。`);
      }
    } catch (e) {
      this.showError(e, "结算失败");
    } finally {
      button.disabled = false;
      button.textContent = "立即结算";
    }
  }

  openDividendModal(holding) {
    this._dividendHolding = holding;
    $("#dividend-title").textContent = `记录分红 · ${holding.name || holding.code}`;
    $("#dividend-per-unit").value = "";
    $("#dividend-quantity").value = holding.quantity;
    $("#dividend-ex-date").value = this.today();
    $("#dividend-pay-date").value = this.today();
    $("#dividend-fees").value = "0";
    $("#dividend-reinvest").checked = false;
    $("#dividend-reinvest-price").value = holding.latest_price || "";
    $("#reinvest-price-wrap").classList.add("hidden");
    $("#modal-dividend").classList.remove("hidden");
  }

  async saveDividend() {
    if (!this._dividendHolding) return;
    const payload = {
      client_ref: this.newClientRef(),
      stock_id: this._dividendHolding.stock_id,
      amount_per_unit: parseFloat($("#dividend-per-unit").value),
      quantity: parseFloat($("#dividend-quantity").value),
      ex_date: $("#dividend-ex-date").value,
      pay_date: $("#dividend-pay-date").value,
      fees: parseFloat($("#dividend-fees").value || "0"),
      reinvested: $("#dividend-reinvest").checked,
      reinvest_price: parseFloat($("#dividend-reinvest-price").value || "0"),
    };
    if (!Number.isFinite(payload.amount_per_unit) || payload.amount_per_unit <= 0) {
      alert("每份分红必须大于 0"); return;
    }
    if (payload.reinvested &&
        (!Number.isFinite(payload.reinvest_price) || payload.reinvest_price <= 0)) {
      alert("红利再投时，再投价格必须大于 0"); return;
    }
    try {
      await api.post("/api/dividends", payload);
      $("#modal-dividend").classList.add("hidden");
      await this.loadAll();
    } catch (e) {
      this.showError(e, "分红入账失败");
    }
  }

  async toggleStock(s) { await api.put(`/api/stocks/${s.id}`, { enabled: !s.enabled }); await this.loadAll(); }
  async delStock(s) {
    if (!confirm(`删除 ${s.name || s.code} 及其所有条件？`)) return;
    await api.del(`/api/stocks/${s.id}`);
    if (this.selectedStock?.id === s.id) this.selectedStock = null;
    await this.loadAll(); if (!this.selectedStock) { if (this.chart) this.chart.remove(); this.initChart(); }
  }
  openConditionModal(stock) {
    this._condStock = stock;
    $("#inp-cond-type").value = "price_lt"; $("#inp-cond-value").value = "";
    $("#modal-condition").classList.remove("hidden");
  }
  async saveCondition() {
    if (!this._condStock) return;
    try {
      await api.post(`/api/stocks/${this._condStock.id}/conditions`, {
        type: $("#inp-cond-type").value,
        value: parseFloat($("#inp-cond-value").value),
      });
      $("#modal-condition").classList.add("hidden");
      await this.loadAll();
    } catch (e) { alert(e.error || "保存失败"); }
  }
  async toggleCondition(c) { await api.put(`/api/conditions/${c.id}`, { enabled: !c.enabled }); await this.loadAll(); }
  async editCondition(stock, c) {
    await api.put(`/api/conditions/${c.id}`, {
      type: prompt("条件类型", c.type) || c.type,
      value: parseFloat(prompt("阈值", c.value) || c.value),
    });
    await this.loadAll();
  }
  async delCondition(c) { if (!confirm("删除该条件？")) return; await api.del(`/api/conditions/${c.id}`); await this.loadAll(); }

  fmtPrice(p, assetType = "stock") {
    if (p === null || p === undefined || !Number.isFinite(Number(p))) return "--";
    return Number(p).toFixed(assetType === "fund" ? 4 : 2);
  }
  fmtMoney(v) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "--";
    return "¥" + Number(v).toLocaleString("zh-CN", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }
  fmtQty(v) {
    return Number(v || 0).toLocaleString("zh-CN", { maximumFractionDigits: 6 });
  }
  pnlClass(v) {
    const n = Number(v);
    return n > 0 ? "up" : n < 0 ? "down" : "";
  }
  today() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }
  newClientRef() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }
  showError(error, fallback) {
    alert((error && (error.error || error.message)) || fallback);
  }
  condLabel(t) {
    const m = { price_lt: "跌破", price_gt: "突破", pct_change_lt: "跌幅", pct_change_gt: "涨幅", volume_ratio_gt: "量比超" };
    return m[t] || t;
  }
}

// ============ Alerts Page ============
class AlertsPage {
  constructor() { this.hours = 24; this.bindEvents(); this.load(); }
  bindEvents() {
    $("#hours-filter").addEventListener("change", (e) => { this.hours = parseInt(e.target.value); this.load(); });
    $("#btn-clear-alerts").addEventListener("click", async () => {
      if (!confirm("清空全部告警记录？此操作不可撤销。")) return;
      await api.del("/api/alerts"); await this.load();
    });
  }
  async load() {
    const tbody = $("#alert-tbody"); tbody.innerHTML = "";
    const alerts = await api.get(`/api/alerts${this.hours ? `?hours=${this.hours}` : ""}`);
    if (!alerts.length) { tbody.append(h("tr", {}, h("td", { class: "empty-msg", colspan: 7 }, "暂无告警"))); return; }
    alerts.forEach(a => {
      tbody.append(h("tr", {},
        h("td", {}, a.triggered_at),
        h("td", {}, `${a.stock_name} (${a.stock_code})`),
        h("td", {}, a.condition_type),
        h("td", {}, String(a.threshold)),
        h("td", {}, a.actual_value != null ? String(a.actual_value) : "--"),
        h("td", {}, a.price != null ? Number(a.price).toFixed(2) : "--"),
        h("td", {},
          a.notified ? h("span", { class: "pill pill-ok" }, a.notified_channels || "是")
                     : h("span", { class: "pill pill-warn" }, "未通知")
        )
      ));
    });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  if ($("#stock-list")) new Dashboard();
  if ($("#alert-tbody")) new AlertsPage();
});
