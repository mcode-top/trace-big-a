"""认证蓝图：只有一个管理员账号，从环境变量读，不支持注册。

环境变量：TRACE_ADMIN_USERNAME / TRACE_ADMIN_PASSWORD
"""
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_user, logout_user, login_required, current_user
from urllib.parse import urljoin, urlsplit

from . import db
from .models import User

# config.py 在包外，从根目录 import
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import config as _root_config
ADMIN_USERNAME = _root_config.ADMIN_USERNAME
ADMIN_PASSWORD = _root_config.ADMIN_PASSWORD

bp = Blueprint("auth", __name__)


def _is_safe_redirect(target: str | None) -> bool:
    """只允许站内相对跳转，防止登录 next 参数被用于开放重定向。"""
    if not target:
        return False
    host = urlsplit(request.host_url)
    candidate = urlsplit(urljoin(request.host_url, target))
    return (
        candidate.scheme in {"http", "https"}
        and candidate.netloc == host.netloc
    )


def ensure_admin() -> User:
    """启动时调用，确保唯一管理员存在（密码更新跟随环境变量）。"""
    u = User.query.filter_by(username=ADMIN_USERNAME).first()
    if not u:
        u = User(username=ADMIN_USERNAME)
        u.set_password(ADMIN_PASSWORD)
        db.session.add(u)
        db.session.commit()
    elif not u.check_password(ADMIN_PASSWORD):
        u.set_password(ADMIN_PASSWORD)
        db.session.commit()
    return u


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.home"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        u = User.query.filter_by(username=username).first()
        if u and u.check_password(password):
            login_user(u, remember=True)
            next_url = request.args.get("next")
            return redirect(
                next_url if _is_safe_redirect(next_url)
                else url_for("dashboard.home")
            )
        flash("用户名或密码错误", "error")

    return render_template("login.html")


@bp.post("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@bp.get("/api/me")
@login_required
def api_me():
    return {
        "id": current_user.id,
        "username": current_user.username,
    }
