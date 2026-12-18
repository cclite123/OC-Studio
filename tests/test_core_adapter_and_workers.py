import io
import os
import plistlib
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt

from app import core_adapter
from app.config import AppSettings
from app.core_adapter import CoreAbortError, CoreAdapter, CoreCancelledError, CoreEventBridge, PromptRequest
from app.workers import TaskWorker, UiEventRelay
from core.Scripts.datasets import os_data


WAIT_SECONDS = 5
DIRECT = Qt.ConnectionType.DirectConnection


class CoreAdapterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.tools = self.root / "tools"
        self.ock_dir = self.root / "OCK_Files"
        self.output = self.root / "custom-output"
        self.enterContext(patch.object(core_adapter, "get_data_dir", return_value=self.root))
        self.enterContext(patch.object(core_adapter, "get_tools_dir", return_value=self.tools))
        self.enterContext(patch.object(core_adapter, "get_core_dir", return_value=self.root / "core"))
        self.enterContext(patch.object(CoreAdapter, "_ensure_core_loaded"))

        self.batp = SimpleNamespace(name="BATP", function_name="patch_battery", checked=True)
        self.ec_enabler = SimpleNamespace(checked=True)
        self.acpi = SimpleNamespace(
            patches=[self.batp], dsdt_patches=[], acpi_directory="original-acpi",
            patch_battery=Mock(return_value=False), get_lpc_name=Mock(return_value="LPCB"),
            apply_acpi_patches=Mock(side_effect=lambda patches: patches),
        )
        self.collector = SimpleNamespace(kext=SimpleNamespace(), gather_bootloader_kexts=Mock())
        self.configurator = SimpleNamespace(
            select_audio_codec_layout=Mock(), smbios=object(), g=object(), genarate=Mock(),
        )
        self.kexts = SimpleNamespace(
            kexts=[self.ec_enabler], install_kexts_to_efi=Mock(), load_kexts=Mock(return_value=[]),
        )
        self.smbios = SimpleNamespace(script_dir="bundled-scripts", g=object())
        self.utils = SimpleNamespace(progress_bar=Mock(), read_file=self.read_plist, write_file=self.write_plist)
        scripts = ModuleType("Scripts")
        for module_name, constructor, instance in (
            ("acpi_guru", "ACPIGuru", self.acpi),
            ("compatibility_checker", "CompatibilityChecker", object()),
            ("config_prodigy", "ConfigProdigy", self.configurator),
            ("gathering_files", "gatheringFiles", self.collector),
            ("hardware_customizer", "HardwareCustomizer", object()),
            ("kext_maestro", "KextMaestro", self.kexts),
            ("report_validator", "ReportValidator", SimpleNamespace(u=SimpleNamespace())),
            ("run", "Run", object()),
            ("smbios", "SMBIOS", self.smbios),
            ("utils", "Utils", self.utils),
        ):
            setattr(scripts, module_name, SimpleNamespace(**{constructor: Mock(return_value=instance)}))
        datasets = ModuleType("Scripts.datasets")
        for name in ("chipset_data", "codec_layouts", "mac_model_data", "os_data"):
            setattr(datasets, name, SimpleNamespace())
        datasets.kext_data = SimpleNamespace(kext_index_by_name={"ECEnabler": 0})
        with patch.dict(sys.modules, {"Scripts": scripts, "Scripts.datasets": datasets}):
            self.adapter = CoreAdapter(AppSettings(output_dir=str(self.output)), CoreEventBridge())

    @staticmethod
    def read_plist(path):
        with Path(path).open("rb") as source:
            return plistlib.load(source)

    @staticmethod
    def write_plist(path, contents):
        with Path(path).open("wb") as destination:
            plistlib.dump(contents, destination)

    def prepare_build(self):
        template = self.ock_dir / "OpenCorePkg" / "EFI" / "OC" / "config.plist"
        template.parent.mkdir(parents=True)
        self.write_plist(template, {"ACPI": {}, "Kernel": {}, "TestRevision": "template"})
        self.keep_files = {
            self.output / "notes.txt": b"unrelated",
            self.output / "other" / "nested.txt": b"nested",
            self.output / "manifest.json": b'{"owner": "user"}',
        }
        for path, content in self.keep_files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        self.old_efi = self.output / "EFI" / "old.efi"
        self.old_efi.parent.mkdir()
        self.old_efi.write_bytes(b"previous EFI")
        self.adapter.customized_hardware = {"CPU": {"Processor Name": "Test CPU"}}
        self.adapter.macos_version = "24.0.0"
        self.adapter.smbios_model = "MacPro7,1"
        self.enterContext(patch.object(self.adapter, "has_loaded_dsdt", return_value=True))
        self.enterContext(patch.object(self.adapter, "check_bios_requirements", return_value=[]))

        def generate_config(*args):
            args[-1]["TestRevision"] = "generated"

        self.configurator.genarate.side_effect = generate_config

    def assert_output_preserved(self):
        for path, content in self.keep_files.items():
            self.assertEqual(path.read_bytes(), content, path)
        self.assertEqual({path.name for path in self.output.iterdir()}, {"notes.txt", "other", "manifest.json", "EFI"})

    def test_adapter_shares_the_smbios_and_writable_cache_locations(self):
        self.assertIs(self.adapter.co.smbios, self.adapter.s)
        self.assertIs(self.adapter.co.g, self.adapter.o)
        self.assertIs(self.adapter.s.g, self.adapter.o)
        self.assertIs(self.adapter.o, self.collector)
        self.assertTrue(self.tools.is_dir())
        self.assertEqual(Path(self.adapter.co.smbios.script_dir), self.tools)
        for collector in (self.adapter.co.g, self.adapter.s.g, self.adapter.o.kext, self.adapter.k):
            self.assertEqual(Path(collector.ock_files_dir), self.ock_dir)
        self.assertEqual(Path(self.adapter.co.g.download_history_file), self.ock_dir / "history.json")
        (self.tools / "write-check").touch()
        self.ock_dir.mkdir(exist_ok=True)
        (self.ock_dir / "write-check").touch()

    def prepare_version_selection(self):
        self.adapter.hardware_report = {"CPU": {"Processor Name": "Test CPU"}}
        self.adapter.native_macos_version = ("21.2.3", "23.99.99")
        self.adapter.ocl_patched_macos_version = ("25.8.0", "24.2.3")
        self.adapter.os_data = os_data
        self.utils.parse_darwin_version = lambda version: tuple(map(int, version.split(".")))

    def test_custom_darwin_version_requires_report_and_native_range(self):
        self.assertEqual(self.adapter.validate_custom_darwin_version("23.6.0"), (False, "", "no_report"))
        self.prepare_version_selection()
        self.adapter.native_macos_version = None
        self.assertEqual(self.adapter.validate_custom_darwin_version("23.6.0"), (False, "", "no_report"))

    def test_custom_darwin_version_rejects_invalid_formats(self):
        self.prepare_version_selection()
        for raw in ("", "Sonoma", "23.", "23..6", "23.6.0.1", "23.-1.0"):
            with self.subTest(raw=raw):
                self.assertEqual(self.adapter.validate_custom_darwin_version(raw), (False, "", "invalid_format"))

    def test_custom_darwin_version_normalizes_one_two_and_three_segments(self):
        self.prepare_version_selection()
        for raw, normalized in (("23", "23.99.99"), (" 23.6 ", "23.6.99"), ("23.6.0", "23.6.0")):
            with self.subTest(raw=raw):
                self.assertEqual(self.adapter.validate_custom_darwin_version(raw), (True, normalized, ""))

    def test_custom_darwin_version_enforces_native_and_oclp_boundaries(self):
        self.prepare_version_selection()
        for version in ("21.2.3", "23.99.99", "24.2.3", "25.8.0"):
            with self.subTest(version=version):
                self.assertEqual(self.adapter.validate_custom_darwin_version(version), (True, version, ""))
        for version in ("21.2.2", "24.0.0", "24.2.2", "25.8.1", "26.0.0", "23.100.0", "23.6.100"):
            with self.subTest(version=version):
                self.assertEqual(self.adapter.validate_custom_darwin_version(version), (False, "", "out_of_range"))

    def test_available_versions_selects_major_row_for_exact_darwin_version(self):
        self.prepare_version_selection()
        self.adapter.macos_version = "23.6.0"
        self.adapter.suggested_macos_version = "24.99.99"

        rows = self.adapter.get_available_macos_versions()

        self.assertEqual([row["darwin_major"] for row in rows], [25, 24, 23, 22, 21])
        self.assertEqual([row["darwin_version"] for row in rows if row["is_selected"]], ["23.99.99"])
        self.assertEqual([row["darwin_major"] for row in rows if row["is_suggested"]], [24])

    def prepare_reports(self):
        adapter = self.adapter
        adapter.os_data = os_data
        adapter.ac.acpi = SimpleNamespace(acpi_tables={}, get_dsdt=lambda: adapter.ac.acpi.acpi_tables.get("DSDT"))
        adapter.ac.select_acpi_patches = Mock()
        adapter.v.validate_report = lambda path: (True, [], [path], adapter.v.u.read_file(path))
        adapter.c = SimpleNamespace(check_compatibility=lambda data: (data, None, None, "24.0.0"))
        adapter.h = SimpleNamespace(hardware_customization=lambda data, version: (data, {}, False))
        adapter.s.select_smbios_model = Mock(return_value="MacPro7,1")
        adapter.s.smbios_specific_options = Mock()
        adapter.k.select_required_kexts = Mock(return_value=False)

        def read_tables(path):
            if Path(path).name == "ACPI":
                adapter.ac.acpi.acpi_tables = {"DSDT": {"raw": b"machine A"}}
                adapter.ac.dsdt_patches = [{"Comment": "A only"}]

        adapter.ac.read_acpi_tables = read_tables
        first, second = self.root / "A", self.root / "B"
        (first / "ACPI").mkdir(parents=True)
        second.mkdir()
        (first / "Report.json").write_text('{"CPU":"中文设备"}', encoding="utf-8-sig")
        (second / "Report.json").write_text('{"CPU":"机器B"}', encoding="utf-8")
        return str(first), str(second)

    def test_report_switch_reads_utf8_and_discards_old_prepatches(self):
        first, second = self.prepare_reports()
        a = self.adapter.load_hardware_report(first)
        self.assertEqual(a["hardware_report"]["CPU"], "中文设备")
        self.assertTrue(a["acpi_loaded"])
        self.assertTrue(self.adapter.ac.dsdt_patches)
        b = self.adapter.load_hardware_report(second)
        self.assertEqual(b["hardware_report"]["CPU"], "机器B")
        self.assertFalse(b["acpi_loaded"])
        self.assertIsNone(b["acpi_dir"])
        self.assertEqual(self.adapter.ac.dsdt_patches, [])

    def test_manual_acpi_noop_preserves_previous_tables_without_claiming_success(self):
        first, second = self.prepare_reports()
        before = self.adapter.load_hardware_report(first)
        self.assertFalse(self.adapter.load_acpi_tables(second))
        self.assertEqual(self.adapter.get_state_snapshot(), before)
        self.assertEqual(self.adapter.ac.dsdt_patches, [{"Comment": "A only"}])

    def test_failed_report_rolls_back_compatibility_and_mutable_recommendations(self):
        first, second = self.prepare_reports()
        adapter = self.adapter
        adapter.load_hardware_report(first)
        adapter.last_generated_config = {"previous": True}
        adapter.bridge.notices.append("machine A")
        before = adapter.get_state_snapshot()

        def fail(*args):
            adapter.ac.patches[0].checked = False
            adapter.k.kexts[0].checked = False
            raise RuntimeError("interrupted")

        for obj, method in ((adapter.c, "check_compatibility"), (adapter.s, "smbios_specific_options")):
            with self.subTest(method=method), patch.object(obj, method, side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    adapter.load_hardware_report(second)
                self.assertEqual(adapter.get_state_snapshot(), before)
                self.assertEqual(adapter.last_generated_config, {"previous": True})
                self.assertEqual(adapter.ac.dsdt_patches, [{"Comment": "A only"}])

    def test_native_input_paths_preserve_unc_or_literal_backslashes(self):
        path = r"\\server\share\报告\Report.json" if os.name == "nt" else r"/tmp/a\b/Report.json"
        self.assertEqual(core_adapter._input_path(f'"{path}"'), path)

    def test_applealc_disabled_blocks_layout_and_injection(self):
        adapter = self.adapter
        adapter.kext_data.kext_index_by_name["AppleALC"] = 0
        adapter.codec_layouts.data = {"codec": [SimpleNamespace(id=2, comment="test")]}
        adapter.u.contains_any = Mock(return_value=False)
        adapter.customized_hardware = {"Sound": {"speaker": {"Device ID": "codec"}}}
        adapter.ac.acpi = SimpleNamespace(acpi_tables={})
        self.assertTrue(adapter.set_audio_layout_id(2))
        self.assertEqual(adapter.get_state_snapshot()["audio_layout_id"], 2)
        self.ec_enabler.checked = False
        self.assertFalse(adapter.set_audio_layout_id(3))
        self.assertFalse(adapter.get_audio_codec_info()["enabled"])
        self.assertIsNone(adapter.get_state_snapshot()["audio_layout_id"])
        self.assertEqual(adapter._patched_select_audio_codec_layout(adapter.customized_hardware), (None, None))

    def test_build_ignores_prepatches_without_dsdt(self):
        self.prepare_build()
        self.adapter.has_loaded_dsdt.return_value = False
        self.acpi.dsdt_patches = [{"Comment": "stale"}]
        self.assertEqual(self.adapter.build_efi()["generated_config"]["ACPI"]["Patch"], [])

    def test_failed_validation_retains_diagnostics_and_does_not_publish(self):
        self.prepare_build()
        self.make_validation_tool()
        with patch.object(core_adapter.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "Invalid")):
            result = self.adapter.build_efi()
        self.assertFalse(result["published"])
        self.assertEqual(self.old_efi.read_bytes(), b"previous EFI")
        diagnostics = Path(result["result_dir"])
        self.assertNotEqual(diagnostics, self.output)
        config = diagnostics / "EFI" / "OC" / "config.plist"
        self.assertEqual(Path(result["config_file"]), config)
        self.assertEqual(self.read_plist(config), self.adapter.last_generated_config)
        self.assertEqual(self.adapter.last_original_config["TestRevision"], "template")
        self.assertTrue(self.batp.checked and self.ec_enabler.checked)
        self.assertEqual(self.acpi.acpi_directory, "original-acpi")

    def test_build_replaces_only_efi_in_custom_output_directory(self):
        self.prepare_build()

        result = self.adapter.build_efi()

        config_file = self.output / "EFI" / "OC" / "config.plist"
        self.assertEqual(Path(result["config_file"]), config_file)
        self.assertEqual(Path(result["result_dir"]), self.output)
        self.assertEqual(self.read_plist(config_file)["TestRevision"], "generated")
        self.assertEqual(result["original_config"]["TestRevision"], "template")
        self.assertEqual(result["generated_config"]["TestRevision"], "generated")
        self.assertFalse(self.old_efi.exists())
        self.assert_output_preserved()
        self.assertFalse(self.batp.checked)
        self.assertFalse(self.ec_enabler.checked)

    def test_cancelled_build_keeps_old_efi_and_restores_patch_selections(self):
        self.prepare_build()
        self.kexts.install_kexts_to_efi.side_effect = lambda *args: self.adapter.request_cancel()

        with self.assertRaises(CoreCancelledError):
            self.adapter.build_efi()

        self.assert_failed_build_preserved()

    def test_failed_build_keeps_old_efi_and_restores_patch_selections(self):
        self.prepare_build()
        self.configurator.genarate.side_effect = OSError("generation failed")

        with self.assertRaisesRegex(OSError, "generation failed"):
            self.adapter.build_efi()

        self.assert_failed_build_preserved()

    def test_failed_efi_publish_restores_old_efi_after_moving_it_to_backup(self):
        self.prepare_build()
        replace = core_adapter.os.replace

        def fail_staged_move(source, destination):
            if destination == self.old_efi.parent and (source / "OC" / "config.plist").is_file():
                raise PermissionError("publish failed")
            return replace(source, destination)

        with (
            patch.object(core_adapter.os, "replace", side_effect=fail_staged_move),
            self.assertRaisesRegex(PermissionError, "publish failed"),
        ):
            self.adapter.build_efi()

        self.assert_failed_build_preserved()

    def assert_failed_build_preserved(self):
        self.acpi.patch_battery.assert_called_once()
        self.assertEqual(list(self.old_efi.parent.iterdir()), [self.old_efi])
        self.assertEqual(self.old_efi.read_bytes(), b"previous EFI")
        self.assert_output_preserved()
        self.assertTrue(self.batp.checked)
        self.assertTrue(self.ec_enabler.checked)
        self.assertEqual(self.acpi.acpi_directory, "original-acpi")
        self.assertIsNone(self.adapter.last_generated_config)

    def make_validation_tool(self):
        binary = self.tools / core_adapter._platform_tool_names("ocvalidate")[0]
        binary.write_bytes(b"stub")
        binary.chmod(0o755)
        return binary

    def test_ocvalidate_reports_success_and_nonzero_issue_count(self):
        binary = self.make_validation_tool()
        config_file = str(self.root / "config.plist")
        for code, stdout, stderr, count in ((0, "Valid", "", 0), (1, "Config output", "Found 3 issues", 3)):
            with self.subTest(code=code):
                process = subprocess.CompletedProcess([], code, stdout, stderr)
                with patch.object(core_adapter.subprocess, "run", return_value=process) as run:
                    result = self.adapter.validate_config_with_ocvalidate(config_file)
                self.assertEqual(
                    result,
                    {"available": True, "passed": code == 0, "exit_code": code,
                     "output": "\n".join(filter(None, (stdout, stderr))), "issue_count": count},
                )
                self.assertEqual(run.call_args.args[0], [str(binary.resolve()), config_file])

    def test_ocvalidate_timeout_and_start_failure_are_inconclusive(self):
        binary = self.make_validation_tool()
        for failure in (subprocess.TimeoutExpired([str(binary)], 30), OSError("cannot start tool")):
            with self.subTest(failure=type(failure).__name__):
                with patch.object(core_adapter.subprocess, "run", side_effect=failure) as run:
                    result = self.adapter.validate_config_with_ocvalidate("config.plist")
                run.assert_called_once()
                self.assertEqual(result, {"available": True, "passed": None, "exit_code": None,
                                          "timed_out": isinstance(failure, subprocess.TimeoutExpired),
                                          "output": str(failure), "issue_count": 0})

    def test_missing_ocvalidate_is_unavailable_and_never_started(self):
        with patch.object(core_adapter.subprocess, "run") as run:
            result = self.adapter.validate_config_with_ocvalidate("config.plist")
        run.assert_not_called()
        self.assertEqual(result, {"available": False, "passed": None, "exit_code": None,
                                  "output": "", "issue_count": 0})


class BridgeAndWorkerTests(unittest.TestCase):
    def test_prompt_parsing_preserves_neutral_values_and_menu_default(self):
        bridge = CoreEventBridge()
        for prompt, default in (("Enable UEFI? (Yes/no)", "yes"), ("Enable UEFI? (yes/No)", "no")):
            with self.subTest(prompt=prompt):
                request = bridge._parse_prompt(prompt, ["context"])
                self.assertEqual(request.kind, "yes_no")
                self.assertEqual(request.options, [("yes", "yes"), ("no", "no")])
                self.assertEqual(request.default_value, default)
                self.assertEqual(bridge.handle_request_input(prompt), default)

        menu = ["9. Old option", "*** Devices", "1. Ethernet", "2. Wi-Fi"]
        choice = bridge._parse_prompt("Choose (default: Wi-Fi)", menu)
        self.assertEqual(choice.kind, "choice")
        self.assertEqual(choice.context_lines, menu[1:])
        self.assertEqual(choice.options, [("1", "1. Ethernet"), ("2", "2. Wi-Fi")])
        self.assertEqual(choice.default_value, "2")
        text = bridge._parse_prompt("Enter model name", ["context"])
        self.assertEqual((text.kind, text.default_value, text.options), ("text", "", []))

    def test_mirror_rewrites_only_supported_github_downloads(self):
        for url, mirrored in (
            ("https://raw.githubusercontent.com/owner/repo/main/README", True),
            ("https://github.com/owner/repo/releases/download/v1/file.zip", True),
            ("https://github.com/owner/repo/archive/commit.zip", True),
            ("https://github.com/owner/repo/raw/main/file", True),
            ("https://github.com/owner/repo/releases/latest", False),
            ("https://github.com/owner/repo/blob/main/README", False),
            ("https://api.github.com/repos/owner/repo/releases", False),
            ("https://example.invalid/archive/file.zip", False),
        ):
            with self.subTest(url=url):
                self.assertIs(core_adapter._should_use_mirror(url), mirrored)

    def test_stdout_capture_isolates_concurrent_threads(self):
        original = io.StringIO()
        first = CoreEventBridge()
        second = CoreEventBridge()
        ready = threading.Barrier(3)
        main_written = threading.Event()
        errors = queue.Queue()

        def write_in_thread(bridge, message):
            try:
                with core_adapter._ThreadLocalStdout.capture(bridge):
                    ready.wait(WAIT_SECONDS)
                    if not main_written.wait(WAIT_SECONDS):
                        raise TimeoutError("main thread did not write")
                    sys.stdout.writelines([message, "\n", f"{message} tail"])
            except Exception as exc:
                errors.put(exc)

        with patch.object(sys, "stdout", original):
            threads = [threading.Thread(target=write_in_thread, args=(bridge, message))
                       for bridge, message in ((first, "first"), (second, "second"))]
            for thread in threads:
                thread.start()
            try:
                ready.wait(WAIT_SECONDS)
                sys.stdout.write("main")
            finally:
                main_written.set()
                for thread in threads:
                    thread.join(WAIT_SECONDS)
            self.assertIs(sys.stdout, original)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertTrue(errors.empty(), list(errors.queue))
        self.assertEqual(original.getvalue(), "main")
        self.assertEqual(first.get_recent_lines(), ["first", "first tail"])
        self.assertEqual(second.get_recent_lines(), ["second", "second tail"])

    def test_windowed_stdout_handles_missing_original_stream(self):
        bridge = CoreEventBridge()
        with patch.object(sys, "stdout", None):
            with core_adapter._ThreadLocalStdout.capture(bridge):
                self.assertFalse(sys.stdout.isatty())
                self.assertIsNone(sys.stdout.encoding)
                sys.stdout.writelines(["line\n", "tail"])
            self.assertIsNone(sys.stdout)
        self.assertEqual(bridge.get_recent_lines(), ["line", "tail"])
        proxy = core_adapter._ThreadLocalStdout(None)
        self.assertIsNone(getattr(proxy, "encoding", None))
        self.assertEqual(proxy.write("hidden"), 6)
        proxy.writelines(["ignored"])
        proxy.flush()

    def test_relay_cancellation_wakes_prompt_and_stale_answer_cannot_complete_new_prompt(self):
        relay = UiEventRelay()
        request = PromptRequest("Input", [], "text", default_value="default")
        prompts = queue.Queue()
        outcomes = queue.Queue()
        release_first_emit = threading.Event()
        threads = []

        def on_prompt(prompt_id, req):
            prompts.put((prompt_id, req))
            release_first_emit.wait(WAIT_SECONDS)

        relay.prompt_requested.connect(on_prompt, DIRECT)

        def ask():
            try:
                outcomes.put(relay.ask_user_blocking(request))
            except Exception as exc:
                outcomes.put(exc)

        def start_prompt():
            thread = threading.Thread(target=ask, daemon=True)
            threads.append(thread)
            thread.start()
            prompt_id, emitted_request = prompts.get(timeout=WAIT_SECONDS)
            self.assertEqual(emitted_request, request)
            self.assertTrue(relay.is_prompt_active(prompt_id))
            return prompt_id

        try:
            old_id = start_prompt()
            relay.cancel_pending_prompt()
            relay.reset_cancel()
            release_first_emit.set()
            self.assertIsInstance(outcomes.get(timeout=WAIT_SECONDS), CoreCancelledError)
            self.assertFalse(relay.is_prompt_active(old_id))

            new_id = start_prompt()
            self.assertGreater(new_id, old_id)
            relay.submit_prompt_answer("stale", old_id)
            self.assertTrue(relay.is_prompt_active(new_id))
            relay.submit_prompt_answer("fresh", new_id)
            self.assertEqual(outcomes.get(timeout=WAIT_SECONDS), "fresh")
        finally:
            relay.cancel_pending_prompt()
            release_first_emit.set()
            for thread in threads:
                thread.join(WAIT_SECONDS)
        self.assertTrue(all(not thread.is_alive() for thread in threads))

    def test_task_worker_emits_exactly_one_terminal_outcome_for_each_error(self):
        for failure, expected in (
            (CoreCancelledError("cancelled"), "cancelled"),
            (CoreAbortError("unsupported"), "worker.err_abort"),
            (RuntimeError("unexpected"), "worker.err_failed"),
        ):
            with self.subTest(failure=type(failure).__name__):
                worker = TaskWorker(Mock(side_effect=failure))
                events = []
                worker.cancelled.connect(lambda: events.append(("cancelled", None)), DIRECT)
                worker.failed.connect(lambda key, detail: events.append((key, detail)), DIRECT)
                worker.finished_ok.connect(lambda result: events.append(("ok", result)), DIRECT)
                worker.start()
                self.assertTrue(worker.wait(int(WAIT_SECONDS * 1000)))
                self.assertEqual([key for key, detail in events], [expected])
                detail = events[0][1]
                if expected == "cancelled":
                    self.assertIsNone(detail)
                elif expected == "worker.err_abort":
                    self.assertEqual(detail, str(failure))
                else:
                    self.assertIn(str(failure), detail)
                    self.assertIn("Traceback", detail)
