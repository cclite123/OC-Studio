import io
import json
import ssl
import stat
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from unittest.mock import Mock, patch

from app import UPSTREAM_REPO, config, core_updater
from app.config import AppSettings


LOCAL_SHA = "a" * 40
REMOTE_SHA = "b" * 40
UPSTREAM_DATE = "2026-01-02 03:04:05"
UPSTREAM_SUBJECT = "Fix fixture"


class CoreUpdaterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.data_dir = self.root / "data"
        self.app_root = self.root / "app"
        self.enterContext(patch.object(config, "get_app_root", return_value=self.app_root))
        self.enterContext(patch.object(config, "get_data_dir", return_value=self.data_dir))
        self.enterContext(patch.object(config.sys, "frozen", True, create=True))
        self.enterContext(patch.object(config.sys, "_MEIPASS", None, create=True))
        self.git = self.enterContext(patch.object(core_updater, "_run_git", side_effect=AssertionError("unexpected Git call")))
        config.clear_path_cache()
        self.addCleanup(config.clear_path_cache)
        self.bundled = self.make_core(self.app_root / "core")
        self.settings = AppSettings(language="en_US")

    def make_core(self, directory, sha=None):
        scripts = directory / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "utils.py").write_text("fixture", encoding="utf-8")
        if sha is not None:
            (directory / core_updater.CORE_META_FILE).write_text(
                json.dumps({"sha": sha, "date": "2026-01-01", "subject": "Local fixture"}),
                encoding="utf-8",
            )
        return directory

    def select_override(self, directory):
        config.get_core_active_file().write_text(json.dumps({"path": str(directory)}), encoding="utf-8")

    def upstream_response(self, sha=REMOTE_SHA):
        payload = {"sha": sha, "commit": {"committer": {"date": "2026-01-02T03:04:05Z"},
                                         "message": f"{UPSTREAM_SUBJECT}\n\nBody"}}
        return io.BytesIO(json.dumps(payload).encode())

    def test_frozen_core_reads_metadata_even_when_git_directory_exists(self):
        (self.bundled / ".git").mkdir()
        marker = self.bundled / core_updater.CORE_META_FILE
        marker.write_text(
            json.dumps({"sha": LOCAL_SHA, "date": "2026-01-01", "subject": "Bundled fixture"}),
            encoding="utf-8",
        )

        info = core_updater.get_local_core_info()

        self.assertEqual((info.local_sha, info.local_date, info.local_subject),
                         (LOCAL_SHA, "2026-01-01", "Bundled fixture"))
        self.assertEqual(info.source, "bundled")
        self.assertFalse(info.is_git_repo)
        marker.write_text("{invalid json", encoding="utf-8")
        self.assertEqual(core_updater.get_local_core_info().local_sha, "bundled")
        self.git.assert_not_called()

    def test_check_upstream_distinguishes_new_same_and_unknown_versions(self):
        version = self.make_core(self.data_dir / "core_versions" / "existing", LOCAL_SHA.upper())
        for local, remote, expected in (
            (version, REMOTE_SHA, True),
            (version, LOCAL_SHA, False),
            (self.bundled, REMOTE_SHA, None),
        ):
            with self.subTest(expected=expected):
                if local == self.bundled:
                    config.get_core_active_file().write_text('{"mode":"bundled"}', encoding="utf-8")
                else:
                    self.select_override(local)
                opener = Mock()
                opener.open.return_value = self.upstream_response(remote)
                with patch.object(core_updater, "_build_opener", return_value=opener):
                    info = core_updater.check_upstream_core_update(self.settings)
                self.assertIs(info.has_update, expected)
                self.assertEqual(info.remote_sha, remote)
                self.assertEqual(info.remote_date, UPSTREAM_DATE)
                self.assertEqual(info.remote_subject, UPSTREAM_SUBJECT)
                self.assertIsNone(info.error)
                request = opener.open.call_args.args[0]
                self.assertEqual(request.full_url, f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/main")

    def test_probe_runs_all_presets_and_custom_in_parallel_and_sorts_results(self):
        settings = AppSettings(mirror_mode="direct", custom_mirror_url=" https://custom.invalid/prefix/// ")
        prefixes = {**config.GITHUB_MIRROR_PRESETS, "custom": "https://custom.invalid/prefix/"}
        fixtures = {
            "direct": (0.10, 200, b"# Readme"),
            "ghfast": (0.01, 206, b"# Readme"),
            "ghproxy_net": (0.03, 200, b" \r\n"),
            "ghproxy_cc": (0.02, 200, b"\xef\xbb\xbf \n<!DOCTYPE html><html>Gateway error</html>"),
            "custom": (0.05, 206, b"# Readme"),
        }
        keys_by_url = {prefix + core_updater.PROBE_TARGET_URL: key for key, prefix in prefixes.items()}
        all_requests_started = threading.Barrier(len(keys_by_url), timeout=5)
        clock = threading.local()

        def open_response(request, *, timeout):
            all_requests_started.wait()
            clock.elapsed, status, body = fixtures[keys_by_url[request.full_url]]
            response = io.BytesIO(body)
            response.getcode = lambda: status
            response.headers = {"Content-Type": "text/plain; charset=utf-8"}
            return response

        def perf_counter():
            return getattr(clock, "elapsed", 0.0)

        opener = Mock(open=Mock(side_effect=open_response))
        with (
            patch.object(core_updater, "_build_opener", return_value=opener) as build_opener,
            patch.object(core_updater, "time", SimpleNamespace(perf_counter=perf_counter)),
        ):
            results = core_updater.probe_github_mirrors(settings, timeout=1.25)

        self.assertEqual(
            [(row["key"], row["ok"], row["error"]) for row in results],
            [
                ("ghfast", True, ""),
                ("custom", True, ""),
                ("direct", True, ""),
                ("ghproxy_cc", False, "Unexpected response"),
                ("ghproxy_net", False, "Empty response"),
            ],
        )
        self.assertEqual([row["latency_ms"] for row in results], [10, 50, 100, 20, 30])
        self.assertEqual({row["key"]: row["prefix"] for row in results}, prefixes)
        self.assertEqual(build_opener.call_count, len(prefixes))
        self.assertEqual(opener.open.call_count, len(prefixes))
        self.assertEqual({call.args[0].full_url for call in opener.open.call_args_list}, set(keys_by_url))
        for call in opener.open.call_args_list:
            self.assertEqual(call.args[0].get_header("Range"), "bytes=0-255")
            self.assertEqual(call.kwargs, {"timeout": 1.25})

    def test_probe_keeps_other_results_when_request_raises_network_error(self):
        def open_response(request, *, timeout):
            if request.full_url == core_updater.PROBE_TARGET_URL:
                raise URLError("fixture connection failed")
            response = io.BytesIO(b"# Readme")
            response.getcode = lambda: 200
            return response

        opener = Mock(open=Mock(side_effect=open_response))
        with patch.object(core_updater, "_build_opener", return_value=opener):
            results = core_updater.probe_github_mirrors(self.settings)

        self.assertEqual({row["key"] for row in results[:-1]}, set(config.GITHUB_MIRROR_PRESETS) - {"direct"})
        self.assertTrue(all(row["ok"] for row in results[:-1]))
        failure = results[-1]
        self.assertEqual(failure["key"], "direct")
        self.assertFalse(failure["ok"])
        self.assertIsNone(failure["latency_ms"])
        self.assertIn("fixture connection failed", failure["error"])

    def test_archive_rejects_unsafe_members_before_writing_any_files(self):
        symlink = zipfile.ZipInfo("fixture/link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        destination = self.root / "extract"
        destination.mkdir()
        sentinel = self.root / "evil.txt"
        sentinel.write_text("outside fixture", encoding="utf-8")
        archive = self.root / "core.zip"

        for member in ("../evil.txt", "/fixture/evil.txt", r"C:\fixture\evil.txt", symlink):
            with self.subTest(member=member):
                with zipfile.ZipFile(archive, "w") as package:
                    package.writestr("fixture/Scripts/utils.py", "safe")
                    package.writestr(member, "evil.txt")
                with (
                    patch.object(Path, "mkdir") as mkdir,
                    patch.object(zipfile.ZipFile, "open") as open_member,
                    self.assertRaisesRegex(ValueError, "unsafe path"),
                ):
                    core_updater._extract_core_archive(archive, destination, english=True)
                mkdir.assert_not_called()
                open_member.assert_not_called()
                self.assertEqual(list(destination.iterdir()), [])
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "outside fixture")

    def test_packaged_sync_downloads_the_commit_and_preserves_running_core(self):
        running = self.make_core(self.data_dir / "core_versions" / "running", LOCAL_SHA)
        self.select_override(running)
        self.assertEqual(config.get_core_dir(), running)
        contents = io.BytesIO()
        with zipfile.ZipFile(contents, "w") as package:
            package.writestr("core-commit/Scripts/utils.py", "new fixture")
        opener = Mock()
        opener.open.side_effect = [self.upstream_response(REMOTE_SHA.upper()), io.BytesIO(contents.getvalue())]

        with patch.object(core_updater, "_build_opener", return_value=opener):
            success, message = core_updater.sync_upstream_core(self.settings)

        self.assertTrue(success, message)
        self.assertIn(REMOTE_SHA[:7], message)
        self.assertEqual(
            [call.args[0].full_url for call in opener.open.call_args_list],
            [
                f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/main",
                f"https://github.com/{UPSTREAM_REPO}/archive/{REMOTE_SHA}.zip",
            ],
        )
        pointer = json.loads(config.get_core_active_file().read_text(encoding="utf-8"))
        selected = Path(pointer["path"])
        self.assertEqual(pointer["sha"], REMOTE_SHA)
        self.assertEqual(selected.parent, config.get_core_versions_dir())
        self.assertNotEqual(selected, running)
        self.assertEqual((selected / "Scripts" / "utils.py").read_text(encoding="utf-8"), "new fixture")
        self.assertEqual(config.get_core_target(), (selected, "override"))
        info = core_updater.get_local_core_info()
        self.assertEqual((info.local_sha, info.local_date, info.local_subject), (REMOTE_SHA, UPSTREAM_DATE, UPSTREAM_SUBJECT))
        self.assertEqual(config.get_core_dir(), running)
        self.assertTrue((running / "Scripts" / "utils.py").is_file())
        self.assertEqual(set(self.data_dir.iterdir()), {config.get_core_active_file(), config.get_core_versions_dir()})

    def test_reset_is_localized_and_defers_cleanup_until_next_process(self):
        for language, restart_text in (("en_US", "Restart the app"), ("zh_CN", "重启应用")):
            with self.subTest(language=language):
                running = self.make_core(self.data_dir / "core_versions" / language, LOCAL_SHA)
                self.select_override(running)
                config.clear_path_cache()
                self.assertEqual(config.get_core_dir(), running)

                success, message = core_updater.reset_core_override(language)

                self.assertTrue(success, message)
                self.assertIn(restart_text, message)
                self.assertEqual(json.loads(config.get_core_active_file().read_text(encoding="utf-8")), {"mode": "bundled"})
                self.assertEqual(config.get_core_target(), (self.bundled, "bundled"))
                self.assertEqual(config.get_core_dir(), running)
                self.assertTrue(running.is_dir())
                config.clear_path_cache()
                self.assertEqual(config.get_core_dir(), self.bundled)
                self.assertFalse(running.exists())

    def test_build_opener_installs_ssl_context_and_configured_proxy(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        proxy_url = "http://127.0.0.1:8123"
        with patch.object(core_updater, "_get_ssl_context", return_value=context):
            opener = core_updater._build_opener(AppSettings(http_proxy=f"  {proxy_url} "))

        https = next(handler for handler in opener.handlers if isinstance(handler, urllib.request.HTTPSHandler))
        proxy = next(handler for handler in opener.handlers if isinstance(handler, urllib.request.ProxyHandler))
        self.assertIs(https._context, context)
        self.assertEqual(proxy.proxies, {"http": proxy_url, "https": proxy_url})
