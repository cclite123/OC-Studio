import json
import platform
import sys
import tempfile
import threading
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from app import APP_VERSION, config, logging_utils
from app.config import AppSettings


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app_root = self.root / "app"
        self.app_root.mkdir()
        self.data_dir = self.root / "data"
        self.settings_path = self.data_dir / "oc_studio_settings.json"
        self.enterContext(patch.object(config, "get_app_root", return_value=self.app_root))
        self.enterContext(patch.object(config.sys, "frozen", False, create=True))
        config.clear_path_cache()
        self.addCleanup(config.clear_path_cache)

    def test_save_atomically_replaces_settings(self):
        self.enterContext(patch.object(config, "get_data_dir", return_value=self.data_dir))
        self.data_dir.mkdir()
        old_content = '{"theme": "light"}'
        self.settings_path.write_text(old_content, encoding="utf-8")
        settings = AppSettings(theme="dark", output_dir="测试目录")
        replace = config.os.replace

        def verify_staged_file(source, destination):
            self.assertEqual(destination, self.settings_path)
            self.assertNotEqual(source, destination)
            self.assertEqual(source.parent, destination.parent)
            self.assertEqual(destination.read_text(encoding="utf-8"), old_content)
            self.assertEqual(json.loads(source.read_text(encoding="utf-8")), asdict(settings))
            replace(source, destination)

        with patch.object(config.os, "replace", side_effect=verify_staged_file) as atomic_replace:
            self.assertIs(settings.save(), True)
        atomic_replace.assert_called_once()
        self.assertEqual(AppSettings.load(), settings)
        self.assertEqual(list(self.data_dir.iterdir()), [self.settings_path])

    def test_save_returns_false_and_keeps_old_settings_if_replace_fails(self):
        self.enterContext(patch.object(config, "get_data_dir", return_value=self.data_dir))
        self.data_dir.mkdir()
        old_content = '{"theme": "light"}'
        self.settings_path.write_text(old_content, encoding="utf-8")

        with patch.object(config.os, "replace", side_effect=PermissionError("read-only")) as replace:
            self.assertIs(AppSettings(theme="dark").save(), False)

        replace.assert_called_once()
        self.assertEqual(self.settings_path.read_text(encoding="utf-8"), old_content)
        self.assertEqual(list(self.data_dir.iterdir()), [self.settings_path])

    def test_load_falls_back_to_legacy_path_only_if_new_path_is_missing(self):
        self.enterContext(patch.object(config, "get_data_dir", return_value=self.data_dir))
        legacy_path = self.app_root / self.settings_path.name
        legacy_path.write_text('{"theme":"dark","auto_check_core":false,"old_key":"ignored"}', encoding="utf-8")

        self.assertFalse(self.settings_path.exists())
        self.assertEqual(AppSettings.load(), AppSettings(theme="dark", auto_check_core=False))
        self.assertFalse(self.settings_path.exists())
        self.data_dir.mkdir()
        self.settings_path.write_text('{"language":"en_US"}', encoding="utf-8")
        self.assertEqual(AppSettings.load(), AppSettings(language="en_US"))

    def test_frozen_windows_data_dir_probe_is_cached_until_cleared(self):
        with (
            patch.object(config.sys, "frozen", True),
            patch.object(config.sys, "platform", "win32"),
            patch.dict(config.os.environ, LOCALAPPDATA=str(self.data_dir)),
            patch.object(config.tempfile, "NamedTemporaryFile", wraps=tempfile.NamedTemporaryFile) as probe,
        ):
            self.assertEqual(config.get_data_dir(), self.app_root)
            probe.side_effect = PermissionError("read-only")
            self.assertEqual(config.get_data_dir(), self.app_root)
            probe.assert_called_once_with(prefix=".ocs-write-", dir=self.app_root)

            config.clear_path_cache()
            self.assertEqual(config.get_data_dir(), self.data_dir / "OC-Studio")
            self.assertEqual(config.get_data_dir(), self.data_dir / "OC-Studio")
            self.assertEqual(probe.call_count, 2)
        self.assertEqual(list(self.app_root.iterdir()), [])

    def test_frozen_macos_data_dir_uses_application_support_after_cache_clear(self):
        home = self.root / "home"
        with (
            patch.object(config.sys, "frozen", True),
            patch.object(config.sys, "platform", "darwin"),
            patch.object(config.Path, "home", return_value=home) as home_path,
            patch.object(config.tempfile, "NamedTemporaryFile") as probe,
        ):
            config.clear_path_cache()
            self.assertEqual(config.get_data_dir(), home / "Library" / "Application Support" / "OC-Studio")
            home_path.assert_called_once_with()
            probe.assert_not_called()

    def test_source_asset_path_ignores_a_bundle_directory(self):
        bundled = self.root / "bundle" / "assets" / "icon.png"
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(b"bundle icon")

        with patch.object(config.sys, "_MEIPASS", str(bundled.parent.parent), create=True):
            self.assertEqual(config.get_asset_path("icon.png"), self.app_root / "assets" / "icon.png")

    def test_frozen_asset_path_prefers_bundle_and_falls_back_to_app_root(self):
        bundled = self.root / "bundle" / "assets" / "icon.png"
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(b"bundle icon")
        fallback = self.app_root / "assets" / "icon.ico"
        fallback.parent.mkdir(parents=True)
        fallback.write_bytes(b"app icon")

        with (
            patch.object(config.sys, "frozen", True),
            patch.object(config.sys, "_MEIPASS", str(bundled.parent.parent), create=True),
        ):
            self.assertEqual(config.get_asset_path("icon.png"), bundled)
            self.assertEqual(config.get_asset_path("icon.ico"), fallback)
            with patch.object(config.sys, "_MEIPASS", None):
                self.assertEqual(config.get_asset_path("icon.ico"), fallback)

    def test_repository_icons_exist_and_are_nonempty(self):
        assets = Path(config.__file__).resolve().parent.parent / "assets"
        for name in ("icon.png", "icon.ico"):
            with self.subTest(name=name):
                icon = assets / name
                self.assertTrue(icon.is_file(), icon)
                self.assertGreater(icon.stat().st_size, 0)

    def test_core_dir_pins_selected_version_then_cleans_it_on_bundled_restart(self):
        self.enterContext(patch.object(config, "get_data_dir", return_value=self.data_dir))
        bundled = self.make_core(self.app_root / "core")
        selected = self.make_core(self.data_dir / "core_versions" / "current")
        stale = self.make_core(self.data_dir / "core_versions" / "stale")
        legacy = self.make_core(self.data_dir / "core_override")
        unrelated = self.data_dir / "keep.txt"
        unrelated.write_text("keep", encoding="utf-8")
        active_file = config.get_core_active_file()
        active_file.write_text('{"path":"core_versions/current"}', encoding="utf-8")

        self.assertEqual(config.get_core_dir(), selected)
        self.assertFalse(stale.exists())
        self.assertFalse(legacy.exists())
        self.assertTrue((selected / "Scripts" / "utils.py").is_file())

        active_file.write_text('{"mode":"bundled"}', encoding="utf-8")
        self.assertEqual(config.get_core_target(), (bundled, "bundled"))
        self.assertEqual(config.get_core_dir(), selected)
        self.assertTrue(selected.is_dir())

        config.clear_path_cache()
        self.assertEqual(config.get_core_dir(), bundled)
        self.assertFalse(selected.exists())
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")

    def make_core(self, directory):
        scripts = directory / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "utils.py").touch()
        return directory


class LoggingTests(unittest.TestCase):
    def setUp(self):
        self.logs_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "logs"
        self.log_path = self.logs_dir / "oc-studio.log"
        self.enterContext(patch.object(logging_utils, "get_logs_dir", return_value=self.logs_dir))

    @staticmethod
    def sample_exception(error):
        try:
            raise error
        except (RuntimeError, KeyboardInterrupt):
            return sys.exc_info()

    def install_hooks(self):
        original_sys = self.enterContext(patch.object(sys, "excepthook"))
        original_thread = self.enterContext(patch.object(threading, "excepthook"))
        callback = Mock()
        logging_utils.install_global_exception_hooks(callback)
        return callback, original_sys, original_thread

    def test_log_exception_records_version_platform_and_traceback(self):
        exception = self.sample_exception(RuntimeError("failed fixture"))

        self.assertEqual(logging_utils.log_exception(*exception, "build"), self.log_path)

        entry = self.log_path.read_text(encoding="utf-8")
        self.assertIn(f"OC-Studio {APP_VERSION}", entry)
        self.assertIn(f"Python {platform.python_version()} | {platform.platform()}", entry)
        self.assertIn("Context: build", entry)
        self.assertIn("Traceback (most recent call last):", entry)
        self.assertIn("in sample_exception", entry)
        self.assertIn("RuntimeError: failed fixture", entry)

    def test_oversized_log_rotates_to_log_1(self):
        self.logs_dir.mkdir()
        old_log = b"previous log" * 10
        self.log_path.write_bytes(old_log)
        rotated = self.logs_dir / "oc-studio.log.1"
        rotated.write_bytes(b"older backup")
        exception = self.sample_exception(RuntimeError("new log entry"))

        with patch.object(logging_utils, "MAX_LOG_BYTES", len(old_log) - 1):
            self.assertEqual(logging_utils.log_exception(*exception), self.log_path)

        self.assertEqual(rotated.read_bytes(), old_log)
        new_log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("RuntimeError: new log entry", new_log)
        self.assertNotIn("previous log", new_log)

    def test_log_write_failure_returns_none_without_raising(self):
        exception = self.sample_exception(RuntimeError("failed fixture"))

        with patch.object(Path, "open", side_effect=PermissionError("read-only")) as opened:
            self.assertIsNone(logging_utils.log_exception(*exception))

        opened.assert_called_once()
        self.assertFalse(self.log_path.exists())

    def test_main_thread_hook_logs_and_notifies_with_traceback(self):
        callback, original_sys, original_thread = self.install_hooks()
        exception = self.sample_exception(RuntimeError("main failure"))

        sys.excepthook(*exception)

        callback.assert_called_once()
        summary, detail, log_path = callback.call_args.args
        self.assertEqual(summary, "RuntimeError: main failure")
        self.assertIn("in sample_exception", detail)
        self.assertEqual(log_path, self.log_path)
        entry = self.log_path.read_text(encoding="utf-8")
        self.assertIn("Context: sys.excepthook", entry)
        self.assertIn(detail.strip(), entry)
        original_sys.assert_called_once_with(*exception)
        original_thread.assert_not_called()

    def test_background_thread_hook_logs_without_ui_notification(self):
        callback, original_sys, original_thread = self.install_hooks()

        def fail():
            raise RuntimeError("background failure")

        thread = threading.Thread(target=fail, name="log-fixture")
        thread.start()
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        entry = self.log_path.read_text(encoding="utf-8")
        self.assertIn("Context: Thread: log-fixture", entry)
        self.assertIn("RuntimeError: background failure", entry)
        callback.assert_not_called()
        original_sys.assert_not_called()
        original_thread.assert_called_once()

    def test_hooks_ignore_keyboard_interrupt(self):
        callback, original_sys, original_thread = self.install_hooks()
        interrupt = self.sample_exception(KeyboardInterrupt())
        sys.excepthook(*interrupt)

        def interrupt_thread():
            raise KeyboardInterrupt()

        thread = threading.Thread(target=interrupt_thread)
        thread.start()
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        self.assertFalse(self.log_path.exists())
        callback.assert_not_called()
        original_sys.assert_called_once_with(*interrupt)
        original_thread.assert_called_once()
