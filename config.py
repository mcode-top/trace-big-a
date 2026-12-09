"""应用配置。全部走环境变量，生产部署只改 .env 或 export。

必须配置：
    TRACE_ADMIN_USERNAME / TRACE_ADMIN_PASSWORD  唯一管理员账号

可选覆盖：
    TRACE_SECRET          Flask SECRET_KEY
    TRACE_SCAN_INTERVAL   扫描间隔（秒），默认 60
    TRACE_ALERT_COOLDOWN  告警冷却（秒），默认 300
    TRACE_DATABASE_URI    数据库连接；默认 data/trace.db
    TRACE_SCHEDULER_ENABLED  是否在当前进程启动后台任务，默认 true
    TRACE_PORTFOLIO_JOB_INTERVAL  盘后持仓任务间隔（秒），默认 900
    TRACE_DEFAULT_COMMISSION_RATE  股票/ETF 默认费率（%），默认 0.03
    TRACE_DEFAULT_FUND_SUBSCRIPTION_RATE  场外基金默认费率（%），默认 0.10
    TRACE_DEFAULT_STAMP_DUTY_RATE  股票卖出印花税率（%），默认 0.05
    TRACE_WECOM_WEBHOOK   企业微信通知
    TRACE_DINGTALK_WEBHOOK 钉钉通知
    TRACE_FEISHU_WEBHOOK  飞书通知
    TRACE_EMAIL_SMTP/USER/PASS/TO  邮件通知
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

# === Flask ===
SECRET_KEY = os.environ.get("TRACE_SECRET", "dev-secret-change-me")
JSON_AS_ASCII = False

# === 时区 === 全项目统一东八区
TZ_NAME = "Asia/Shanghai"

# === 唯一管理员账号（从环境变量读） ===
ADMIN_USERNAME = os.environ.get("TRACE_ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("TRACE_ADMIN_PASSWORD", "admin123")

# === 数据库 ===
SQLALCHEMY_DATABASE_URI = os.environ.get(
    "TRACE_DATABASE_URI",
    f"sqlite:///{BASE_DIR / 'data' / 'trace.db'}",
)
SQLALCHEMY_TRACK_MODIFICATIONS = False

# === 定时扫描 ===
SCAN_INTERVAL_SECONDS = int(os.environ.get("TRACE_SCAN_INTERVAL", "60"))
ALERT_COOLDOWN_SECONDS = int(os.environ.get("TRACE_ALERT_COOLDOWN", "300"))
PORTFOLIO_JOB_INTERVAL_SECONDS = int(
    os.environ.get("TRACE_PORTFOLIO_JOB_INTERVAL", "900")
)
SCHEDULER_ENABLED = _env_bool("TRACE_SCHEDULER_ENABLED", True)
SCHEDULER_LOCK_FILE = os.environ.get(
    "TRACE_SCHEDULER_LOCK_FILE",
    str(BASE_DIR / "data" / "trace_scheduler.lock"),
)

# === 交易费用默认值（百分比，按成交额计算；每笔 API 可覆盖） ===
DEFAULT_COMMISSION_RATE = float(
    os.environ.get("TRACE_DEFAULT_COMMISSION_RATE", "0.03")
)
DEFAULT_MIN_COMMISSION = float(
    os.environ.get("TRACE_DEFAULT_MIN_COMMISSION", "0")
)
DEFAULT_STAMP_DUTY_RATE = float(
    os.environ.get("TRACE_DEFAULT_STAMP_DUTY_RATE", "0.05")
)
DEFAULT_FUND_SUBSCRIPTION_RATE = float(
    os.environ.get("TRACE_DEFAULT_FUND_SUBSCRIPTION_RATE", "0.10")
)

# === 通知通道 ===
NOTIFIER_WECOM_WEBHOOK = os.environ.get("TRACE_WECOM_WEBHOOK", "")
NOTIFIER_DINGTALK_WEBHOOK = os.environ.get("TRACE_DINGTALK_WEBHOOK", "")
NOTIFIER_FEISHU_WEBHOOK = os.environ.get("TRACE_FEISHU_WEBHOOK", "")
NOTIFIER_EMAIL_SMTP = os.environ.get("TRACE_EMAIL_SMTP", "")
NOTIFIER_EMAIL_USER = os.environ.get("TRACE_EMAIL_USER", "")
NOTIFIER_EMAIL_PASS = os.environ.get("TRACE_EMAIL_PASS", "")
NOTIFIER_EMAIL_TO = os.environ.get("TRACE_EMAIL_TO", "")
