"""Qt worker threads and thread-safe prompt bridge for OC-Studio."""

from __future__ import annotations

import threading
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.core_adapter import CoreAbortError, CoreCancelledError, PromptRequest


class UiEventRelay(QObject):
    """Receives callbacks from background threads and emits Qt signals on the UI thread."""

    log_received = Signal(str)
    build_progress = Signal(str, list, int, bool)
    download_progress = Signal(int, str, float, float)
    prompt_requested = Signal(int, object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._prompt_event = threading.Event()
        self._prompt_answer: str = ""
        self._cancelled = False
        self._cancel_generation = 0
        self._prompt_seq = 0
        self._active_prompt_id: Optional[int] = None
        self._lock = threading.Lock()
        self._prompt_lock = threading.Lock()

    def reset_cancel(self) -> None:
        with self._lock:
            self._cancelled = False

    def cancel_pending_prompt(self) -> None:
        with self._lock:
            self._cancelled = True
            self._cancel_generation += 1
            self._active_prompt_id = None
            self._prompt_event.set()

    def ask_user_blocking(self, req: PromptRequest) -> str:
        """Called on worker thread; blocks until UI thread replies."""
        with self._lock:
            generation = self._cancel_generation
            if self._cancelled:
                raise CoreCancelledError("操作已取消")
        with self._prompt_lock:
            with self._lock:
                if self._cancelled or generation != self._cancel_generation:
                    raise CoreCancelledError("操作已取消")
                self._prompt_seq += 1
                prompt_id = self._prompt_seq
                self._active_prompt_id = prompt_id
                self._prompt_event.clear()
                self._prompt_answer = req.default_value
            try:
                self.prompt_requested.emit(prompt_id, req)
                self._prompt_event.wait()
                with self._lock:
                    if self._cancelled or generation != self._cancel_generation:
                        raise CoreCancelledError("操作已取消")
                    return self._prompt_answer
            finally:
                with self._lock:
                    self._active_prompt_id = None

    def is_prompt_active(self, prompt_id: int) -> bool:
        with self._lock:
            return not self._cancelled and prompt_id == self._active_prompt_id and not self._prompt_event.is_set()

    def submit_prompt_answer(self, answer: str, prompt_id: Optional[int] = None) -> None:
        with self._lock:
            if self._cancelled or self._active_prompt_id is None or self._prompt_event.is_set():
                return
            if prompt_id is not None and prompt_id != self._active_prompt_id:
                return
            self._prompt_answer = answer
            self._prompt_event.set()


class TaskWorker(QThread):
    """Generic background thread executing any callable and returning result or error."""

    finished_ok = Signal(object)
    failed = Signal(str, str)  # (title, detail)
    cancelled = Signal()

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        parent: Optional[QObject] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(parent)
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            result = self._fn(*self._args, **self._kwargs)
            self.finished_ok.emit(result)
        except CoreCancelledError:
            self.cancelled.emit()
        except CoreAbortError as exc:
            self.failed.emit("worker.err_abort", str(exc))
        except Exception as exc:
            detail = f"{exc}\n\n{traceback.format_exc()}"
            self.failed.emit("worker.err_failed", detail)
