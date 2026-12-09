"""APScheduler 调度器。

调度器由应用工厂控制，可关闭以支持测试和外部单进程任务进程。生产环境
若使用多个 WSGI worker，应只在一个进程中开启，避免重复请求外部行情。
"""
import logging
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

log = logging.getLogger("trace.scheduler")

_scheduler: BackgroundScheduler | None = None
_scheduler_lock = None


def _acquire_scheduler_lock(app) -> bool:
    """获取跨进程独占锁，确保多 WSGI worker 只有一个运行任务。

    Windows 使用 ``msvcrt``，类 Unix 使用 ``fcntl``。文件句柄保存在模块
    全局中，进程退出时由操作系统自动释放。
    """
    global _scheduler_lock
    if _scheduler_lock is not None:
        return True

    lock_path = Path(app.config.get(
        "SCHEDULER_LOCK_FILE",
        Path(app.root_path).parent / "data" / "trace_scheduler.lock",
    ))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        try:
            import msvcrt
            handle.seek(0)
            if not handle.read(1):
                handle.write("0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        log.info("已有进程运行调度器，本进程不再重复启动")
        return False

    _scheduler_lock = handle
    return True


def start_scheduler(app) -> BackgroundScheduler | None:
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    if not _acquire_scheduler_lock(app):
        return None

    interval = app.config.get("SCAN_INTERVAL_SECONDS", 60)

    def _job():
        try:
            from .scanner import run_scan
            run_scan(app)
        except Exception:
            log.exception("扫描任务异常")

    def _portfolio_job():
        try:
            from .portfolio import run_portfolio_job
            result = run_portfolio_job(app)
            if result.get("settled") or result.get("skipped"):
                log.info(
                    "盘后持仓任务：结算 %s 笔，跳过 %s 笔",
                    result.get("settled", 0), len(result.get("skipped", [])),
                )
        except Exception:
            log.exception("盘后持仓任务异常")

    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _scheduler.add_job(_job, IntervalTrigger(seconds=interval),
                       id="trace_scan", replace_existing=True,
                       coalesce=True, max_instances=1, misfire_grace_time=30)
    portfolio_interval = app.config.get(
        "PORTFOLIO_JOB_INTERVAL_SECONDS", 900,
    )
    _scheduler.add_job(
        _portfolio_job,
        IntervalTrigger(seconds=portfolio_interval),
        id="trace_portfolio",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=300,
    )
    _scheduler.start()
    log.info(
        "调度器启动，扫描间隔 %ds，盘后持仓间隔 %ds",
        interval, portfolio_interval,
    )

    # 启动时先跑一轮
    try:
        from .scanner import run_scan
        run_scan(app)
    except Exception:
        log.exception("首轮扫描异常")

    try:
        _portfolio_job()
    except Exception:
        log.exception("首轮盘后持仓任务异常")

    return _scheduler
