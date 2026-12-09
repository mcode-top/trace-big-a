# Trace Big A

面向个人使用的 A 股、ETF、场外基金监控与持仓结算工具。系统保留自选资产、实时行情、K 线、条件告警，并新增成交入账、费用、分红和 N+1 结算。

## 已实现能力

- 股票、ETF、场外基金统一自选与行情展示。
- 场外基金使用单位净值历史，股票/ETF 使用腾讯、东方财富等行情源。
- 记录买入、卖出、部分卖出和清仓，按移动加权成本计算。
- 买入费用进入持仓成本，卖出费用从卖出收入扣除。
- 支持现金分红与红利再投。
- 成交日之后第一个已发布估值日自动结算，跳过周末和节假日。
- 盘后自动补基金净值并处理待结算成交，也可在页面手工触发。
- 成交和分红具备幂等业务键，重复提交不会重复入账。
- 调度器使用跨进程文件锁，避免多个 WSGI worker 重复运行任务。

## 启动

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python run.py
```

默认访问地址为 `http://127.0.0.1:8765`。账号密码由 `TRACE_ADMIN_USERNAME` 和 `TRACE_ADMIN_PASSWORD` 配置。

配置项说明见 [config.py](config.py) 与 [.env.example](.env.example)。

## 持仓录入

页面顶部“持仓与 N+1 结算”面板支持：

- “记录买入”：可填写数量/份额，或填写成交金额后按成交价换算份额。
- “卖出”：按当前持仓数量发起卖出，股票卖出会自动计算印花税。
- “记录分红”：支持现金分红和红利再投。
- “立即结算”：立即检查下一估值日并生成结算快照。

示例：以 5000 份、初始净值 1.20 买入某场外基金，费率 0.10%。

```text
成交金额 = 5000 × 1.20 = 6000.00
买入费用 = 6000 × 0.10% = 6.00
持仓成本 = 6006.00

下一净值日净值为 1.25
结算市值 = 5000 × 1.25 = 6250.00
结算净盈亏 = 6250.00 - 6006.00 = 244.00
```

如果录入的是“投入 5000 元、成交价 1.25”，系统会换算为 4000 份，成交金额仍为 5000 元。

## N+1 口径

本项目把 N+1 定义为“成交日之后第一个已发布估值日”：

- 场外基金取下一基金净值日期。
- 股票/ETF 取下一根有效日 K。
- 周五成交自然跳过周末。
- 节假日没有新行情时会保持待结算，不按自然日强行估值。

该口径用于持仓估值与收益确认，不等同于券商资金实际到账日。

## 主要接口

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/api/portfolio` | 持仓、市值、收益、费用、待结算汇总 |
| POST | `/api/trades` | 记录买入或卖出 |
| GET | `/api/trades` | 查询成交流水 |
| POST | `/api/dividends` | 记录现金分红或红利再投 |
| GET | `/api/dividends` | 查询分红流水 |
| POST | `/api/settlements/run` | 批量处理待结算成交 |
| POST | `/api/settlements/<trade_id>` | 按手工价格结算单笔成交 |
| GET | `/api/quotes` | 股票、ETF、基金最新行情/净值 |

所有接口均要求先登录。

## 数据与迁移

- 默认数据库：`data/trace.db`。
- 启动时通过 `create_all()` 创建新表，并通过幂等 `ALTER TABLE` 给旧库补列。
- 旧自选、告警和行情数据不会被清空。
- 本次升级前的备份位于 `data/trace.db.bak-20261209-before-portfolio`。

生产环境升级前仍建议自行复制数据库文件。

## 测试

```powershell
python -m unittest discover -v
python -m compileall -q trace_big_a tests
node --check static/app.js
```

测试覆盖资产识别、基金 N+1、费用、金额换算份额、部分卖出、清仓收益、分红再投、重复提交和页面渲染。

## 运维注意事项

- AkShare 及其上游网页接口并非稳定商业行情服务，可能限流、改字段或临时不可用。
- 外部行情失败时，系统会保留最近数据库行情并显示“日线/净值”，不会把缺失价格伪造成 0。
- 分红目前由用户按实际到账记录；自动抓取公告并匹配除权持仓未纳入本次范围。
- 早期 `register.html` 为未使用模板；系统实际仍是单管理员账号模式。

## Docker 部署

项目提供 `Dockerfile`、`docker-compose.yml` 和 `deploy.sh`。容器使用单 Gunicorn Worker 和多线程，避免重复启动调度器；SQLite 数据通过 `./data` 挂载持久化。

服务器首次部署：

```bash
curl -fsSL https://raw.githubusercontent.com/mcode-top/trace-big-a/master/deploy.sh -o deploy.sh
sudo APP_DIR=/opt/trace-big-a PORT=3000 bash deploy.sh
```

已有部署更新：

```bash
sudo APP_DIR=/opt/trace-big-a PORT=3000 bash /opt/trace-big-a/deploy.sh
```

如果服务器上已有旧业务容器，可指定需要停止的容器名：

```bash
sudo OLD_CONTAINER=旧容器名 APP_DIR=/opt/trace-big-a PORT=3000 bash deploy.sh
```

首次没有 `.env` 时，脚本会自动生成随机 Flask Secret 和管理员密码，并在终端显示一次管理员密码。请立即保存。

