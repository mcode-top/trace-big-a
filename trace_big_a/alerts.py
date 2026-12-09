"""告警历史查询。"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from flask import Blueprint, request, jsonify, render_template
from flask_login import login_required, current_user

from . import db
from .models import Alert

bp = Blueprint("alerts", __name__)
_BJ = ZoneInfo("Asia/Shanghai")


@bp.get("/alerts")
@login_required
def page():
    return render_template("alerts.html")


@bp.get("/api/alerts")
@login_required
def list_alerts():
    try:
        limit = min(max(int(request.args.get("limit", 100)), 1), 500)
    except (TypeError, ValueError):
        return jsonify({"error": "limit 必须是正整数"}), 400
    hours = request.args.get("hours", type=int)
    q = Alert.query.filter_by(user_id=current_user.id)
    if hours:
        if hours < 0:
            return jsonify({"error": "hours 不能为负数"}), 400
        # Alert.triggered_at 是东八区 naive datetime，过滤基准也必须同区。
        since = datetime.now(_BJ).replace(tzinfo=None) - timedelta(hours=hours)
        q = q.filter(Alert.triggered_at >= since)
    q = q.order_by(Alert.triggered_at.desc()).limit(limit)
    return jsonify([a.to_dict() for a in q.all()])


@bp.delete("/api/alerts")
@login_required
def clear_alerts():
    Alert.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    return jsonify({"ok": True})
