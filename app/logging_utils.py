"""Record uncaught exceptions when a console may not be available."""

from __future__ import annotations

import platform
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from app import APP_VERSION
from app.config import get_logs_dir


MAX_LOG_BYTES = 2 * 1024 * 1024
_log_lock = threading.Lock()


def get_log_file_path() -> Path:
    return get_logs_dir() / "oc-studio.log"


def log_exception(exc_type, exc_value, exc_tb, context: str = "") -> Optional[Path]:
    try:
        path = get_log_file_path()
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                log_size = path.stat().st_size
            except FileNotFoundError:
                log_size = 0
            if log_size > MAX_LOG_BYTES:
                path.replace(path.with_suffix(".log.1"))
            with path.open("a", encoding="utf-8", errors="backslashreplace") as log:
                log.write(
                    f"[{timestamp}] OC-Studio {APP_VERSION} | "
                    f"Python {platform.python_version()} | {platform.platform()}\n"
                    f"Context: {context}\n{detail}\n"
                )
        return path
    except OSError:
        return None


def install_global_exception_hooks(
    on_unhandled: Optional[Callable[[str, str, Optional[Path]], None]] = None,
) -> None:
    original_sys_hook = sys.excepthook
    original_thread_hook = threading.excepthook

    def handle(exc_type, exc_value, exc_tb, context: str) -> None:
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            return

        log_path = None
        try:
            log_path = log_exception(exc_type, exc_value, exc_tb, context)
        except Exception:
            pass

        if on_unhandled is not None and threading.current_thread() is threading.main_thread():
            try:
                summary = f"{exc_type.__name__}: {exc_value}"
                detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                on_unhandled(summary, detail, log_path)
            except BaseException:
                pass

    def sys_hook(exc_type, exc_value, exc_tb) -> None:
        handle(exc_type, exc_value, exc_tb, "sys.excepthook")
        try:
            original_sys_hook(exc_type, exc_value, exc_tb)
        except BaseException:
            pass

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not None:
            thread_name = args.thread.name if args.thread is not None else "unknown"
            handle(args.exc_type, args.exc_value, args.exc_traceback, f"Thread: {thread_name}")
        try:
            original_thread_hook(args)
        except BaseException:
            pass

    sys.excepthook = sys_hook
    threading.excepthook = thread_hook
