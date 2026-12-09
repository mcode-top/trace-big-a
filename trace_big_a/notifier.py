"""通知模块：企业微信 / 钉钉 / 飞书 Webhook + SMTP 邮件。

每种通道独立判断 enabled → 发送 → 返回通道名。
"""
from __future__ import annotations

import logging

import requests

from .models import Alert

log = logging.getLogger("trace.notifier")


def _format_alert_text(a: Alert) -> str:
    type_map = {
        "price_lt": "跌破 {v}",
        "price_gt": "突破 {v}",
        "pct_change_lt": "跌幅 {v}%",
        "pct_change_gt": "涨幅 {v}%",
        "volume_ratio_gt": "量比超过 {v}",
    }
    tmpl = type_map.get(a.condition_type, a.condition_type)
    threshold_str = tmpl.format(v=f"{a.threshold:g}")
    return (f"【大A监控】{a.stock_name}({a.stock_code})\n"
            f"触发条件: {threshold_str}\n"
            f"当前价格: {a.price}\n"
            f"触发值: {a.actual_value}\n"
            f"时间: {a.triggered_at}")


def _send_wecom(url: str, alert: Alert) -> bool:
    payload = {
        "msgtype": "markdown",
        "markdown": {
            "content": (f"### 大A监控告警\n"
                        f"> **股票**: {alert.stock_name} ({alert.stock_code})\n"
                        f"> **条件**: {alert.condition_type} → {alert.threshold}\n"
                        f"> **当前价**: {alert.price}\n"
                        f"> **实际值**: {alert.actual_value}\n"
                        f"> **时间**: {alert.triggered_at}"),
        },
    }
    try:
        r = requests.post(url, json=payload, timeout=5)
        return r.status_code == 200 and r.json().get("errcode") == 0
    except Exception:
        log.exception("企业微信推送失败")
        return False


def _send_dingtalk(url: str, alert: Alert) -> bool:
    payload = {
        "msgtype": "markdown",
        "markdown": {
            "title": "大A监控告警",
            "text": _format_alert_text(alert),
        },
    }
    try:
        r = requests.post(url, json=payload, timeout=5)
        return r.status_code == 200 and r.json().get("errcode") == 0
    except Exception:
        log.exception("钉钉推送失败")
        return False


def _send_feishu(url: str, alert: Alert) -> bool:
    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": "大A监控告警"}},
            "elements": [{
                "tag": "div",
                "text": {"tag": "lark_md",
                         "content": (f"**股票**: {alert.stock_name} ({alert.stock_code})\n"
                                     f"**条件**: {alert.condition_type} → {alert.threshold}\n"
                                     f"**当前价**: {alert.price}\n"
                                     f"**实际值**: {alert.actual_value}\n"
                                     f"**时间**: {alert.triggered_at}")}
            }],
        },
    }
    try:
        r = requests.post(url, json=payload, timeout=5)
        return r.status_code == 200
    except Exception:
        log.exception("飞书推送失败")
        return False


def _send_email(smtp: str, user: str, pwd: str, to: str, alert: Alert) -> bool:
    import smtplib
    from email.mime.text import MIMEText
    from email.header import Header

    host, port = smtp.split(":") if ":" in smtp else (smtp, "465")
    port = int(port)
    msg = MIMEText(_format_alert_text(alert), _charset="utf-8")
    msg["From"] = Header(user)
    msg["To"] = Header(to)
    msg["Subject"] = Header(f"大A监控 - {alert.stock_name} 触发告警")
    try:
        with smtplib.SMTP_SSL(host, port, timeout=10) as server:
            server.login(user, pwd)
            server.sendmail(user, [t.strip() for t in to.split(",")], msg.as_string())
        return True
    except Exception:
        log.exception("邮件推送失败")
        return False


def send_alert(app, alert: Alert) -> list[str]:
    """按 app.config 里配置的 Webhook 依次尝试发送，返回成功的通道名列表。"""
    channels: list[str] = []
    cfg = app.config

    wecom = cfg.get("NOTIFIER_WECOM_WEBHOOK")
    if wecom:
        if _send_wecom(wecom, alert):
            channels.append("wecom")

    dingtalk = cfg.get("NOTIFIER_DINGTALK_WEBHOOK")
    if dingtalk:
        if _send_dingtalk(dingtalk, alert):
            channels.append("dingtalk")

    feishu = cfg.get("NOTIFIER_FEISHU_WEBHOOK")
    if feishu:
        if _send_feishu(feishu, alert):
            channels.append("feishu")

    smtp = cfg.get("NOTIFIER_EMAIL_SMTP")
    if smtp and cfg.get("NOTIFIER_EMAIL_USER") and cfg.get("NOTIFIER_EMAIL_TO"):
        if _send_email(smtp, cfg["NOTIFIER_EMAIL_USER"],
                       cfg.get("NOTIFIER_EMAIL_PASS", ""),
                       cfg["NOTIFIER_EMAIL_TO"], alert):
            channels.append("email")

    return channels
