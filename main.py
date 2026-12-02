"""OC-Studio entry point."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

from app.config import AppSettings, get_asset_path
from app.logging_utils import install_global_exception_hooks


CORE_MODULES = [
    "Scripts.acpi_guru",
    "Scripts.compatibility_checker",
    "Scripts.config_prodigy",
    "Scripts.dsdt",
    "Scripts.gathering_files",
    "Scripts.github",
    "Scripts.hardware_customizer",
    "Scripts.integrity_checker",
    "Scripts.kext_maestro",
    "Scripts.report_validator",
    "Scripts.resource_fetcher",
    "Scripts.run",
    "Scripts.smbios",
    "Scripts.utils",
    "Scripts.wifi_profile_extractor",
]


def _run_smoke_test() -> int:
    """Verify frozen bundle loads CoreAdapter and every upstream core module cleanly."""
    from app.core_adapter import CoreAdapter, CoreEventBridge

    settings = AppSettings.load()
    bridge = CoreEventBridge()
    CoreAdapter(settings, bridge)

    for mod in CORE_MODULES:
        importlib.import_module(mod)

    # On macOS offscreen CI runners, Cocoa NSWindow hooks inside qframelesswindow
    # cannot initialize without a real WindowServer; instantiate full MainWindow elsewhere.
    if not (sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM") == "offscreen"):
        from app.ui.main_window import MainWindow

        window = MainWindow()
        window.close()

    print("OC-Studio smoke test PASSED.")
    return 0


def _show_crash_dialog(summary: str, _detail: str, log_path: Path | None) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox

    app_inst = QApplication.instance()
    if app_inst is None:
        app_inst = QApplication(sys.argv)
    log_message = f"崩溃日志已保存至：\n{log_path}" if log_path is not None else "无法写入崩溃日志。"
    QMessageBox.critical(None, "OC-Studio 发生错误", f"应用遇到意外错误。\n\n{summary}\n\n{log_message}")


def main() -> int:
    smoke_test = "--smoke-test" in sys.argv
    install_global_exception_hooks(None if smoke_test else _show_crash_dialog)

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    import app._core_deps  # noqa: F401  Ensure PyInstaller bundles stdlib deps needed by core/

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app_inst = QApplication(sys.argv)
    app_inst.setApplicationName("OC-Studio")

    icon_path = get_asset_path("icon.png")
    if not icon_path.is_file() and sys.platform == "win32":
        icon_path = get_asset_path("icon.ico")
    if icon_path.is_file():
        app_inst.setWindowIcon(QIcon(str(icon_path)))

    if smoke_test:
        return _run_smoke_test()

    from app.ui.main_window import MainWindow

    window = MainWindow()
    window.show()
    return app_inst.exec()


if __name__ == "__main__":
    sys.exit(main())
