"""Flask 应用工厂。"""
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import config as CFG

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

# SQLAlchemy + LoginManager —— 模块级对象
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from sqlalchemy.orm import DeclarativeBase


class _Base(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=_Base)
login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "请先登录后继续"


def create_app(test_config: dict | None = None,
               start_background_jobs: bool = True):
    from flask import Flask

    app = Flask(
        __name__,
        instance_relative_config=False,
        template_folder=str(_ROOT / "templates"),
        static_folder=str(_ROOT / "static"),
    )

    # ===== 注入所有配置（config.py 在包外）=====
    for key in dir(CFG):
        if key.isupper():
            app.config[key] = getattr(CFG, key)
    if test_config:
        app.config.update(test_config)

    # SQLAlchemy / LoginManager 绑定到 app
    db.init_app(app)
    login_manager.init_app(app)

    from .models import User

    @login_manager.user_loader
    def load_user(uid):
        return db.session.get(User, int(uid))

    # ===== 蓝图 =====
    from .auth import bp as auth_bp, ensure_admin
    app.register_blueprint(auth_bp)

    from .stocks import bp as stocks_bp
    app.register_blueprint(stocks_bp)

    from .dashboard import bp as dashboard_bp
    app.register_blueprint(dashboard_bp)

    from .portfolio import bp as portfolio_bp
    app.register_blueprint(portfolio_bp)

    from .history import bp as history_bp
    app.register_blueprint(history_bp)

    from .alerts import bp as alerts_bp
    app.register_blueprint(alerts_bp)

    @app.get("/api/health")
    def health():
        return {"ok": True}

    # ===== 启动 =====
    with app.app_context():
        db.create_all()
        # create_all 不会给旧表补列，随后执行幂等增量迁移。
        from .migrations import ensure_runtime_schema
        ensure_runtime_schema()
        ensure_admin()

    # ===== 扫描调度器 =====
    if start_background_jobs and app.config.get("SCHEDULER_ENABLED", True):
        from .scheduler import start_scheduler
        start_scheduler(app)

    return app
