import os
import plistlib
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from string import Formatter
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QLabel, QRadioButton, QWidget
from shiboken6 import delete, isValid

from app.config import AppSettings
from app.core_adapter import CoreEventBridge
from app.core_updater import CoreVersionInfo
from app.i18n import KEXT_DESC_ZH, STRINGS, Translator
from app.ui import main_window
from app.ui.dialogs import CorePromptDialog, DetailErrorDialog
from app.ui.pages.build_page import BuildPage
from app.ui.pages.customize_page import CustomizePage
from app.ui.pages.macos_page import MacOSPage
from app.ui.pages.report_page import ReportPage
from app.ui.pages.settings_page import SettingsPage
from app.ui.widgets import config_diff_viewer as config_diff
from core.Scripts.datasets import os_data


WAIT_SECONDS = 5


def setUpModule():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if QApplication.instance() is None:
        app = QApplication([])
        unittest.addModuleCleanup(app.shutdown)


class TranslationTests(unittest.TestCase):
    def test_chinese_and_english_keys_and_placeholders_match(self):
        chinese = STRINGS["zh_CN"]
        english = STRINGS["en_US"]
        self.assertEqual(chinese.keys(), english.keys())
        self.assertTrue(chinese)
        formatter = Formatter()

        def placeholders(text):
            fields = Counter()
            for _, field, spec, _ in formatter.parse(text):
                if field is not None:
                    fields[field] += 1
                    fields.update(placeholders(spec))
            return fields

        for key in chinese:
            with self.subTest(key=key):
                self.assertTrue(chinese[key].strip())
                self.assertTrue(english[key].strip())
                self.assertEqual(placeholders(chinese[key]), placeholders(english[key]))

    def test_every_core_kext_has_a_chinese_description(self):
        dataset_path = Path(__file__).resolve().parents[1] / "core" / "Scripts" / "datasets" / "kext_data.py"
        spec = spec_from_file_location("oc_studio_test_kext_data", dataset_path)
        dataset = module_from_spec(spec)
        with patch.dict(sys.modules, {"Scripts.datasets": SimpleNamespace(os_data=os_data)}):
            spec.loader.exec_module(dataset)

        self.assertTrue(dataset.kexts)
        for kext in dataset.kexts:
            with self.subTest(name=kext.name):
                self.assertIn(kext.name, KEXT_DESC_ZH)
                self.assertRegex(KEXT_DESC_ZH[kext.name], r"[\u3400-\u9fff]")


class QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance()

    def own(self, widget):
        self.addCleanup(self.dispose, widget)
        return widget

    def dispose(self, widget):
        if isValid(widget):
            delete(widget)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def wait_until(self, predicate):
        deadline = time.monotonic() + WAIT_SECONDS
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(predicate(), "timed out waiting for Qt events")


class ConfigDiffTests(QtTestCase):
    def make_plist(self, name, values):
        path = self.plist_dir / name
        path.write_bytes(plistlib.dumps(values))
        return str(path)

    def setUp(self):
        self.plist_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def load_single_plist(self, dialog):
        path = self.make_plist("single.plist", {"Kernel": {"Example": True}})
        with patch.object(config_diff.QFileDialog, "getOpenFileName", return_value=(path, "")):
            dialog.viewer.open_plist_btn.click()
        return path

    def test_dialog_title_subtitle_and_change_statistics_are_localized(self):
        for language, title, subtitle, stats in (
            (
                "zh_CN", "config.plist 配置树形对比查看器", "config.plist 对比视图（模板 vs 最终生成）",
                "变更统计：新增 1 项  |  修改 1 项  |  删除 1 项",
            ),
            (
                "en_US", "config.plist Tree Diff Viewer", "config.plist Diff (Sample vs Generated)",
                "Changes: 1 added  |  1 modified  |  1 removed",
            ),
        ):
            with self.subTest(language=language):
                dialog = self.own(config_diff.ConfigDiffDialog(
                    {"Removed": 1, "Edited": 2}, {"Edited": 3, "Added": 4}, translator=Translator(language),
                ))
                self.assertEqual(dialog.windowTitle(), title)
                self.assertEqual(dialog.subtitle_label.text(), subtitle)
                self.assertEqual(dialog.viewer.stats_label.text(), stats)

    def test_light_and_dark_themes_apply_distinct_colors_to_each_change(self):
        viewer = self.own(config_diff.ConfigDiffViewer(Translator("en_US")))
        palettes = []
        for dark in (False, True):
            with self.subTest(dark=dark), patch.object(config_diff, "isDarkTheme", return_value=dark):
                viewer.load_configs({"removed": 1, "modified": 2}, {"modified": 3, "added": 4})
                palette = {change: color.name() for change, color in viewer.CHANGE_COLORS.items()}
                self.assertEqual(set(palette), {"added", "modified", "removed"})
                self.assertEqual(len(set(palette.values())), 3)
                self.assertEqual(viewer.tree.topLevelItemCount(), 3)
                for index in range(viewer.tree.topLevelItemCount()):
                    item = viewer.tree.topLevelItem(index)
                    change = item.text(config_diff.COL_KEY)
                    value_col = config_diff.COL_OLD if change == "removed" else config_diff.COL_NEW
                    for column in (config_diff.COL_KEY, config_diff.COL_CHANGE, value_col):
                        self.assertEqual(item.foreground(column).color().name(), palette[change])
                palettes.append(palette)
        for change in ("added", "modified", "removed"):
            self.assertNotEqual(palettes[0][change], palettes[1][change], change)

    def test_single_plist_hides_change_and_old_value_columns(self):
        dialog = self.own(config_diff.ConfigDiffDialog({}, {}, translator=Translator("en_US")))
        viewer = dialog.viewer

        path = self.load_single_plist(dialog)

        self.assertEqual(viewer.mode, "single")
        self.assertTrue(viewer.tree.isColumnHidden(config_diff.COL_CHANGE))
        self.assertTrue(viewer.tree.isColumnHidden(config_diff.COL_OLD))
        self.assertFalse(viewer.tree.isColumnHidden(config_diff.COL_NEW))
        self.assertFalse(viewer.only_changed_cb.isEnabled())
        self.assertEqual(dialog.subtitle_label.text(), "Viewing a Single .plist File")
        self.assertEqual(viewer.stats_label.text(), f"Viewing single file: {path}")
        self.assertEqual(viewer.tree.topLevelItemCount(), 1)
        item = viewer.tree.topLevelItem(0)
        self.assertEqual(item.text(config_diff.COL_KEY), "Kernel")
        self.assertEqual(item.child(0).text(config_diff.COL_NEW), "True")

    def test_single_plist_rows_are_not_classified_as_additions(self):
        dialog = self.own(config_diff.ConfigDiffDialog({}, {}, translator=Translator("en_US")))
        self.load_single_plist(dialog)

        section = dialog.viewer.tree.topLevelItem(0)
        changes = [item.text(config_diff.COL_CHANGE) for item in (section, section.child(0))]
        self.assertNotIn("Added", changes)

    def test_external_plist_comparison_defaults_to_showing_only_changes(self):
        dialog = self.own(config_diff.ConfigDiffDialog({}, {}, translator=Translator("en_US")))
        viewer = dialog.viewer
        viewer.only_changed_cb.setChecked(False)
        self.load_single_plist(dialog)
        old_path = self.make_plist("before.plist", {"Stable": 1, "Kernel": {"Stable": 2, "Edited": 3, "Removed": 4}})
        new_path = self.make_plist("after.plist", {"Stable": 1, "Kernel": {"Stable": 2, "Edited": 5, "Added": 6}})

        with patch.object(config_diff.QFileDialog, "getOpenFileName", side_effect=[(old_path, ""), (new_path, "")]):
            viewer.compare_plist_btn.click()

        self.assertEqual(viewer.mode, "files")
        self.assertFalse(viewer.tree.isColumnHidden(config_diff.COL_CHANGE))
        self.assertFalse(viewer.tree.isColumnHidden(config_diff.COL_OLD))
        self.assertTrue(viewer.only_changed_cb.isEnabled())
        self.assertTrue(viewer.only_changed_cb.isChecked())
        self.assertEqual(dialog.subtitle_label.text(), "External .plist Comparison (Old vs New)")
        self.assertEqual(
            viewer.stats_label.text(),
            "Comparing: before.plist  →  after.plist    |    1 added  |  1 modified  |  1 removed",
        )
        self.assertEqual(viewer.tree.topLevelItemCount(), 1)
        section = viewer.tree.topLevelItem(0)
        self.assertEqual(section.text(config_diff.COL_KEY), "Kernel")
        self.assertEqual(
            {section.child(index).text(config_diff.COL_KEY) for index in range(section.childCount())},
            {"Added", "Edited", "Removed"},
        )
        viewer.only_changed_cb.setChecked(False)
        self.assertEqual(viewer.tree.topLevelItemCount(), 2)
        self.assertEqual(viewer.tree.topLevelItem(0).childCount(), 4)

    def test_array_type_changes_and_one_sided_arrays_expand_both_sides(self):
        viewer = self.own(config_diff.ConfigDiffViewer(Translator("en_US")))
        old = [1, {"old": 2}, [[3]], {"before": 4}]
        new = [{"new": 1}, 2, {"after": 3}, [[4]], [[5]]]
        viewer.load_configs({"Items": old}, {"Items": new})
        items = viewer.tree.topLevelItem(0)
        self.assertEqual(items.childCount(), 5)
        self.assertEqual(viewer._stats["modified"], 4)
        self.assertEqual(items.child(0).child(0).raw_new, 1)
        self.assertEqual(items.child(1).child(0).raw_old, 2)
        self.assertEqual(items.child(2).child(0).child(0).raw_old, 3)
        self.assertEqual(items.child(2).child(1).raw_new, 3)
        self.assertEqual(items.child(3).child(1).child(0).raw_new, 4)
        self.assertEqual(items.child(4).child(0).child(0).raw_new, 5)

    def test_search_coalesces_edits_and_restores_repainting(self):
        viewer = self.own(config_diff.ConfigDiffViewer())
        viewer.load_configs({}, {"A": 1, "B": 2})
        with patch.object(viewer, "_apply_search", wraps=viewer._apply_search) as search:
            viewer.search_edit.setText("A")
            viewer.search_edit.setText("B")
            search.assert_not_called()
            self.wait_until(lambda: search.called)
            search.assert_called_once_with("B")
        self.assertTrue(viewer.tree.topLevelItem(0).isHidden())
        self.assertFalse(viewer.tree.topLevelItem(1).isHidden())
        self.assertTrue(viewer.tree.updatesEnabled())

    def test_menu_lives_until_hidden_then_releases_actions(self):
        viewer = self.own(config_diff.ConfigDiffViewer())
        viewer.load_configs({}, {"A": 1})
        with patch.object(viewer.tree, "itemAt", return_value=viewer.tree.topLevelItem(0)):
            viewer._show_context_menu(QPoint())
        menu = viewer.findChild(config_diff.RoundMenu)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertTrue(menu.isVisible())
        menu.hide()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(isValid(menu))

    def test_context_menu_copies_full_text_and_data_hex_instead_of_display_preview(self):
        viewer = self.own(config_diff.ConfigDiffViewer(Translator("en_US")))
        long_text = "boot-args " * 20 + "last-flag"
        data = bytes(range(32))
        viewer.load_configs({"Value": long_text}, {"Value": data})
        item = viewer.tree.topLevelItem(0)
        self.assertTrue(item.text(config_diff.COL_OLD).endswith("..."))
        self.assertIn("...", item.text(config_diff.COL_NEW))
        self.assertEqual(item.text(config_diff.COL_TYPE), "Data")
        clipboard = Mock()

        def choose_copy_actions(menu, _position):
            actions = {action.text(): action for action in menu.menuActions()}
            actions["Copy Old Value"].trigger()
            actions["Copy New Value"].trigger()

        with (
            patch.object(viewer.tree, "itemAt", return_value=item),
            patch.object(config_diff.RoundMenu, "exec", autospec=True, side_effect=choose_copy_actions) as menu,
            patch.object(QApplication, "clipboard", return_value=clipboard),
            patch.object(config_diff.InfoBar, "success"),
        ):
            viewer.tree.customContextMenuRequested.emit(QPoint())

        menu.assert_called_once()
        self.assertEqual(
            [call.args[0] for call in clipboard.setText.call_args_list],
            [long_text, data.hex().upper()],
        )


class PageTests(QtTestCase):
    def make_macos_page(self, current):
        page = self.own(MacOSPage(Translator("en_US")))
        versions = [
            {
                "darwin_major": major,
                "darwin_version": f"{major}.99.99",
                "name": name,
                "is_selected": current.startswith(f"{major}."),
                "is_suggested": major == 23,
                "requires_oclp": False,
            }
            for major, name in ((24, "Sequoia"), (23, "Sonoma"))
        ]
        page.update_state(versions, {"macos_version": current})
        return page, versions

    def test_macos_exact_input_takes_precedence_until_radio_is_clicked(self):
        page, _ = self.make_macos_page("23.99.99")
        applied = QSignalSpy(page.version_applied)
        page.custom_version_edit.setText(" 23.6.0 ")
        page.apply_btn.click()

        self.assertEqual(applied.count(), 1)
        self.assertEqual(applied.at(0), ["23.6.0"])
        sequoia = next(
            button for button in page.versions_card.findChildren(QRadioButton)
            if button.property("darwin_version") == "24.99.99"
        )
        sequoia.click()
        self.assertEqual(page.custom_version_edit.text(), "")
        self.assertEqual(applied.count(), 1)
        page.apply_btn.click()
        self.assertEqual(applied.count(), 2)
        self.assertEqual(applied.at(1), ["24.99.99"])

    def test_macos_echoes_applied_exact_version_and_preserves_edits_on_refresh(self):
        page, versions = self.make_macos_page("23.6.0")
        self.assertEqual(page.custom_version_edit.text(), "23.6.0")
        page.custom_version_edit.setText("23.6.1")

        page.update_state(versions, {"macos_version": "23.6.0"})
        self.assertEqual(page.custom_version_edit.text(), "23.6.1")
        page.update_state(versions, {"macos_version": "23.6.99"})
        self.assertEqual(page.custom_version_edit.text(), "23.6.99")
        page.update_state(versions, {"macos_version": "23.99.99"})
        self.assertEqual(page.custom_version_edit.text(), "")

    def test_report_busy_blocks_drop_and_snapshot_refresh_keeps_buttons_disabled(self):
        page = self.own(ReportPage(Translator("en_US")))
        imported = QSignalSpy(page.import_requested)
        dropped = QSignalSpy(page.action_card.path_dropped)
        mime = QMimeData()
        url = QUrl.fromLocalFile("fixture/Report.json")
        mime.setUrls([url])

        def drag_event():
            args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            try:
                return QDragEnterEvent(QPointF(), *args)
            except TypeError:
                return QDragEnterEvent(QPoint(), *args)

        def drop_event():
            return QDropEvent(
                QPointF(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
            )

        snapshot = {"hardware_report": {"CPU": {"Processor Name": "Test CPU"}}, "report_path": url.toLocalFile()}
        operating_system_name = Mock(return_value="Fixture macOS")
        page.update_state(snapshot, operating_system_name)
        self.assertTrue(page.acpi_btn.isEnabled())
        self.assertTrue(page.next_btn.isEnabled())
        drag = drag_event()
        page.action_card.dragEnterEvent(drag)
        self.assertTrue(drag.isAccepted())
        page.action_card.dropEvent(drop_event())
        self.assertEqual(imported.count(), 1)
        self.assertEqual(imported.at(0), [url.toLocalFile()])

        page.set_busy(True)
        self.assertFalse(page.action_card.acceptDrops())
        drag = drag_event()
        page.action_card.dragEnterEvent(drag)
        self.assertFalse(drag.isAccepted())
        drop = drop_event()
        drop.acceptProposedAction()
        page.action_card.dropEvent(drop)
        self.assertFalse(drop.isAccepted())
        self.assertEqual(dropped.count(), 1)
        self.assertEqual(imported.count(), 1)

        page.update_state(snapshot, operating_system_name)
        self.assertFalse(page.acpi_btn.isEnabled())
        self.assertFalse(page.next_btn.isEnabled())
        page.set_busy(False)
        self.assertTrue(page.action_card.acceptDrops())
        self.assertTrue(page.acpi_btn.isEnabled())
        self.assertTrue(page.next_btn.isEnabled())

    def test_other_workflow_does_not_change_build_progress_or_offer_cancel(self):
        page = self.own(BuildPage(Translator("en_US")))
        page.on_build_progress("Build", ["Copy", "Apply", "Finish"], 1, False)
        page.on_download_progress(44, "1 MB/s", 4.4, 10.0)
        old_progress = (page.step_bar.value(), page.step_label.text(), page.download_bar.value(), page.download_label.text())

        page.set_busy(True, is_building=False)

        self.assertEqual(
            (page.step_bar.value(), page.step_label.text(), page.download_bar.value(), page.download_label.text()),
            old_progress,
        )
        self.assertTrue(page.cancel_btn.isHidden())
        page.set_busy(False)
        page.set_busy(True, is_building=True)
        self.assertFalse(page.cancel_btn.isHidden())
        self.assertTrue(page.cancel_btn.isEnabled())
        page.set_busy(False)
        self.assertTrue(page.cancel_btn.isHidden())

    def test_language_change_retranslates_live_build_and_download_progress(self):
        translator = Translator("zh_CN")
        page = self.own(BuildPage(translator))
        page.set_busy(True, is_building=True)
        page.on_build_progress("Building OpenCore EFI", ["Copy", "Applying ACPI patches"], 1, False)
        page.on_download_progress(42, "2.0 MB/s", 4.2, 10.0)
        self.assertIn("编译并写入 ACPI 补丁", page.step_label.text())
        self.assertIn("下载进度：42%", page.download_label.text())
        self.assertEqual((page.step_bar.value(), page.download_bar.value()), (50, 42))

        translator.set_language("en_US")
        page.retranslate_ui()

        self.assertEqual(page.step_label.text(), "Step 2/2: Applying ACPI patches...")
        self.assertEqual(page.download_label.text(), "Downloading: 42%  (4.2 / 10.0 MB)  Speed: 2.0 MB/s")
        self.assertEqual((page.step_bar.value(), page.download_bar.value()), (50, 42))
        self.assertEqual(page.cancel_btn.text(), "Cancel Build")

    def test_build_result_renders_each_ocvalidate_state_and_clears_old_result(self):
        translator = Translator("en_US")
        page = self.own(BuildPage(translator))
        output = "fixture-output"
        for available, passed, code, count, detail, key, fields in (
            (False, None, None, 0, "", "build.validation_unavailable", {}),
            (True, True, 0, 0, "Config passed", "build.validation_passed", {}),
            (True, False, 1, 3, "Found 3 issues", "build.validation_failed", {"count": 3}),
            (True, False, 2, 0, "Invalid config", "build.validation_failed_nocount", {"code": "2"}),
            (True, None, None, 0, "Timed out", "build.val_inconclusive", {"code": "-"}),
        ):
            with self.subTest(available=available, passed=passed, exit_code=code):
                page.show_build_result({
                    "result_dir": output,
                    "validation": {"available": available, "passed": passed, "exit_code": code,
                                   "issue_count": count, "output": detail},
                })
                self.assertFalse(page.validation_card.isHidden())
                self.assertEqual(page.validation_title.text(), translator.t(key, **fields))
                shows_detail = available and passed is not True
                self.assertEqual(page.validation_output.isHidden(), not shows_detail)
                self.assertEqual(page.validation_output.toPlainText(), detail if shows_detail else "")
                self.assertTrue(page.open_btn.isEnabled())

        opened = QSignalSpy(page.open_result_requested)
        page.open_btn.click()
        self.assertEqual(opened.at(0), [output])
        page.reset_build_output()
        page.retranslate_ui()
        self.assertFalse(page.open_btn.isEnabled())
        page.open_btn.click()
        self.assertEqual(opened.count(), 1)
        self.assertTrue(page.checklist_card.isHidden())
        self.assertEqual(page.checklist_body.text(), "")
        self.assertTrue(page.validation_card.isHidden())
        self.assertEqual(page.validation_title.text(), "")
        self.assertEqual(page.validation_output.toPlainText(), "")
        self.assertEqual((page.step_bar.value(), page.download_bar.value()), (0, 0))

    def test_audio_controls_follow_applealc_and_preserve_rows_on_restore(self):
        page = self.own(CustomizePage(Translator("en_US")))
        info = {
            "codec_name": "Audio", "codec_id": "ID", "enabled": False, "selected_id": 1,
            "layouts": [{"id": i, "selected": i == 1, "recommended": False, "comment": ""} for i in (1, 2)],
        }
        adapter = SimpleNamespace(get_audio_codec_info=lambda: info)
        page._render_audio_layouts(adapter)
        page.set_busy(True)
        page.set_busy(False)
        self.assertFalse(page.restore_audio_btn.isEnabled())
        self.assertFalse(page._audio_btn_group.button(1).isEnabled())
        self.assertIn("AppleALC", page.audio_tip_label.text())
        info["enabled"] = True
        page._render_audio_layouts(adapter)
        button = page._audio_btn_group.button(2)
        self.assertTrue(button.isEnabled())
        selected = QSignalSpy(page.audio_layout_selected)
        page.update_audio_selection(dict(info, selected_id=2))
        self.assertTrue(button.isChecked())
        self.assertEqual(selected.count(), 0)

    def test_destroyed_customize_page_drops_deferred_scroll_restore(self):
        page = self.own(CustomizePage(Translator("en_US")))
        adapter = SimpleNamespace(
            hardware_report={"CPU": {}}, macos_version="24.0.0", smbios_model="MacPro7,1",
            ac=SimpleNamespace(patches=[]), k=SimpleNamespace(kexts=[]),
            get_smbios_models=Mock(return_value=[]), get_audio_codec_info=Mock(return_value=None),
        )
        with patch.object(page, "_restore_scroll_positions", wraps=page._restore_scroll_positions) as restore:
            page.update_state(adapter)
            restore.assert_not_called()
            self.wait_until(lambda: restore.call_count > 0)
            restore.assert_called_once_with([0, 0, 0, 0])

            restore.reset_mock()
            page.update_state(adapter)
            delete(page)
            self.assertFalse(isValid(page))
            self.app.processEvents()
            restore.assert_not_called()

    def test_customize_retranslation_defers_adapter_reads_and_rebuilds_after_busy(self):
        reads = Mock()

        class ReadTrackingAdapter(SimpleNamespace):
            def __getattribute__(self, name):
                reads(name)
                return super().__getattribute__(name)

        translator = Translator("zh_CN")
        page = self.own(CustomizePage(translator))
        adapter = ReadTrackingAdapter(
            hardware_report={"CPU": {}}, macos_version="23.6.0", smbios_model="MacPro7,1",
            ac=SimpleNamespace(patches=[SimpleNamespace(name="BATP", checked=True, description="Battery fixture")]),
            k=SimpleNamespace(kexts=[]), get_smbios_models=Mock(return_value=[]),
            get_audio_codec_info=Mock(return_value=None),
        )
        page.update_state(adapter)
        original_card = page.acpi_list_layout.itemAt(0).widget()
        original_description = original_card.findChild(QLabel).text()
        self.assertIn("电池", original_description)
        reads.reset_mock()

        page.set_busy(True)
        translator.set_language("en_US")
        page.retranslate_ui()

        self.assertEqual(page.title_label.text(), translator.t("custom.title"))
        self.assertIs(page.acpi_list_layout.itemAt(0).widget(), original_card)
        self.assertEqual(original_card.findChild(QLabel).text(), original_description)
        reads.assert_not_called()

        page.set_busy(False)

        reads.assert_any_call("get_smbios_models")
        rebuilt_card = page.acpi_list_layout.itemAt(0).widget()
        self.assertIsNot(rebuilt_card, original_card)
        self.assertEqual(rebuilt_card.findChild(QLabel).text(), "Battery fixture")
        reads.reset_mock()
        page.set_busy(False)
        reads.assert_not_called()

    def test_dialogs_localize_buttons_and_yes_no_without_changing_answer_values(self):
        translator = Translator("en_US")
        parent = self.own(QWidget())
        request = CoreEventBridge()._parse_prompt("Enable UEFI? (yes/No)", [])
        prompt = self.own(CorePromptDialog(request, parent, translator=translator))
        detail = self.own(DetailErrorDialog("Error", "Failure detail", parent, translator=translator))
        self.assertEqual(prompt.titleLabel.text(), translator.t("prompt.title_uefi"))
        self.assertEqual(prompt.yesButton.text(), "OK")
        self.assertEqual(prompt.cancelButton.text(), "Use Recommended Default")
        options = {button.text(): button for button in prompt.findChildren(QRadioButton)}
        self.assertEqual(set(options), {"Yes", "No"})
        self.assertTrue(options["No"].isChecked())
        self.assertEqual(prompt.get_answer(), "no")
        options["Yes"].click()
        self.assertEqual(prompt.get_answer(), "yes")
        self.assertEqual(detail.yesButton.text(), "Got It")
        self.assertTrue(detail.cancelButton.isHidden())


class SettingsPageTests(QtTestCase):
    def setUp(self):
        self.settings = AppSettings(
            theme="dark", mirror_mode="ghfast", custom_mirror_url="https://mirror.invalid/",
            http_proxy="https://localhost:8443", output_dir="saved-output", auto_check_core=False,
        )
        self.translator = Translator(self.settings.language)
        self.save = self.enterContext(patch.object(AppSettings, "save", autospec=True, return_value=True))
        self.page = self.own(SettingsPage(self.settings, self.translator))

    def test_failed_save_rolls_back_controls_and_does_not_dirty_shared_settings(self):
        self.save.return_value = False
        changed = QSignalSpy(self.page.settings_changed)
        failed = QSignalSpy(self.page.save_failed)
        self.page.mirror_combo.setCurrentIndex(self.page.mirror_combo.findData("custom"))
        self.page.custom_mirror_edit.setText("https://unsaved.invalid/")
        self.page.proxy_edit.setText("localhost:8080")
        self.page.output_edit.setText("unsaved-output")

        self.page.save_btn.click()

        self.save.assert_called_once()
        candidate = self.save.call_args.args[0]
        self.assertIsNot(candidate, self.settings)
        self.assertEqual(candidate.http_proxy, "http://localhost:8080")
        self.assertEqual(candidate.mirror_mode, "custom")
        self.assertEqual(
            self.settings,
            AppSettings(theme="dark", mirror_mode="ghfast", custom_mirror_url="https://mirror.invalid/",
                        http_proxy="https://localhost:8443", output_dir="saved-output", auto_check_core=False),
        )
        self.assertEqual(self.page.mirror_combo.currentData(), self.settings.mirror_mode)
        self.assertEqual(self.page.custom_mirror_edit.text(), self.settings.custom_mirror_url)
        self.assertEqual(self.page.proxy_edit.text(), self.settings.http_proxy)
        self.assertEqual(self.page.output_edit.text(), self.settings.output_dir)
        self.assertFalse(self.page.custom_mirror_edit.isEnabled())
        self.assertEqual(failed.count(), 1)
        self.assertEqual(changed.count(), 0)

    def test_save_normalizes_proxy_and_updates_same_shared_settings(self):
        changed = QSignalSpy(self.page.settings_changed)
        self.page.proxy_edit.setText("  localhost:8080  ")

        self.page.save_btn.click()

        self.save.assert_called_once()
        self.assertEqual(self.save.call_args.args[0].http_proxy, "http://localhost:8080")
        self.assertEqual(self.page.proxy_edit.text(), "http://localhost:8080")
        self.assertEqual(self.settings.http_proxy, "http://localhost:8080")
        self.assertEqual(changed.count(), 1)
        self.assertIs(changed.at(0)[0], self.settings)

    def test_reset_defaults_restores_auto_update_and_other_settings(self):
        self.assertFalse(self.page.auto_check_cb.isChecked())
        self.page.reset_btn.click()

        self.save.assert_called_once()
        self.assertEqual(self.settings, AppSettings())
        self.assertEqual(self.page.mirror_combo.currentData(), "direct")
        self.assertTrue(self.page.auto_check_cb.isChecked())

    def test_probe_results_render_and_fastest_custom_mirror_updates_selection(self):
        results = [
            {"key": "direct", "prefix": "", "ok": True, "latency_ms": 85, "error": ""},
            {"key": "ghfast", "prefix": "https://ghfast.top/", "ok": False, "latency_ms": 5, "error": "timed out"},
            {"key": "custom", "prefix": "https://fast.invalid/", "ok": True, "latency_ms": 25, "error": ""},
        ]

        self.page.show_probe_results(results)

        self.assertFalse(self.page.probe_result_label.isHidden())
        text = self.page.probe_result_label.text()
        self.assertIn("直连 GitHub: 85 ms ✓", text)
        self.assertIn("ghfast.top: 超时 ✗", text)
        self.assertRegex(text, r"最快可用：.*\(fast\.invalid\)（25 ms）")
        self.assertEqual(self.page.apply_fastest_btn.text(), "采用最快可用源")
        self.assertFalse(self.page.apply_fastest_btn.isHidden())

        self.page.apply_fastest_btn.click()

        self.assertEqual(self.page.mirror_combo.currentData(), "custom")
        self.assertEqual(self.page.custom_mirror_edit.text(), "https://fast.invalid/")
        self.assertTrue(self.page.custom_mirror_edit.isEnabled())
        self.assertTrue(self.page.apply_fastest_btn.isHidden())
        self.assertFalse(self.page.unsaved_label.isHidden())
        self.assertEqual(self.settings.mirror_mode, "ghfast")
        self.save.assert_not_called()

    def test_unsaved_hint_tracks_network_and_output_until_save_or_reset(self):
        self.assertTrue(self.page.unsaved_label.isHidden())

        self.page.proxy_edit.setText("localhost:8080")
        self.assertFalse(self.page.unsaved_label.isHidden())
        self.assertEqual(self.page.unsaved_label.text(), "有未保存的网络/路径更改")
        self.page.save_btn.click()
        self.assertTrue(self.page.unsaved_label.isHidden())
        self.assertEqual(self.settings.http_proxy, "http://localhost:8080")

        self.page.output_edit.setText("unsaved-output")
        self.assertFalse(self.page.unsaved_label.isHidden())
        self.page.reset_btn.click()
        self.assertTrue(self.page.unsaved_label.isHidden())
        self.assertEqual(self.page.output_edit.text(), AppSettings().output_dir)
        self.assertEqual(self.save.call_count, 2)

    def test_switching_languages_preserves_unsaved_mirror_selection(self):
        def apply_language(language):
            self.translator.set_language(language)
            self.page.retranslate_ui()

        self.page.language_changed.connect(apply_language)
        self.page.mirror_combo.setCurrentIndex(self.page.mirror_combo.findData("custom"))
        self.page.custom_mirror_edit.setText("https://unsaved.invalid/")

        self.page.lang_combo.setCurrentIndex(self.page.lang_combo.findData("en_US"))

        self.save.assert_called_once()
        self.assertEqual(self.settings.language, "en_US")
        self.assertEqual(self.settings.mirror_mode, "ghfast")
        self.assertEqual(self.page.mirror_combo.currentData(), "custom")
        self.assertEqual(self.page.mirror_combo.currentText(), "Custom Mirror Prefix")
        self.assertEqual(self.page.custom_mirror_edit.text(), "https://unsaved.invalid/")
        self.assertTrue(self.page.custom_mirror_edit.isEnabled())

    def test_core_version_status_has_three_states_and_restore_is_for_overrides(self):
        for has_update, source, status in (
            (True, "override", "update"),
            (False, "git", "latest"),
            (None, "bundled", "unknown"),
        ):
            with self.subTest(has_update=has_update, source=source):
                self.page.update_core_info(CoreVersionInfo(
                    "a" * 40, "2026-01-01", "Local fixture", source == "git",
                    remote_sha="b" * 40, has_update=has_update, source=source,
                ))
                self.assertIn(self.translator.t(f"settings.core_status_{status}"), self.page.core_info_label.text())
                self.assertIn(self.translator.t(f"settings.core_source_{source}"), self.page.core_info_label.text())
                self.assertEqual(self.page.reset_core_btn.isHidden(), source != "override")
                self.assertTrue(self.page.sync_core_btn.isEnabled())


class ObservedMainWindow(main_window.MainWindow):
    def __init__(self):
        self.close_results = []
        super().__init__()

    def closeEvent(self, event):
        super().closeEvent(event)
        self.close_results.append(event.isAccepted())


class MainWindowTests(QtTestCase):
    def setUp(self):
        if sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.skipTest("qframelesswindow Cocoa NSWindow hooks require a WindowServer on macOS")
        self.enterContext(patch.object(AppSettings, "load", return_value=AppSettings(auto_check_core=False)))
        self.enterContext(patch.object(main_window, "CoreAdapter", autospec=True))
        self.enterContext(patch.object(main_window, "apply_theme"))
        self.enterContext(patch.object(main_window, "get_local_core_info", return_value=CoreVersionInfo(
            "bundled", "", "", False, source="bundled",
        )))
        self.window = self.own(ObservedMainWindow())

    def test_failed_validation_never_shows_success_and_keeps_diagnostic_path(self):
        window = self.window
        window.adapter.needs_oclp = False
        window.adapter.has_loaded_dsdt.return_value = True
        window.adapter.get_state_snapshot.return_value = {}
        with (
            patch.object(window, "_run_bg") as run,
            patch.object(window.customize_page, "update_state"),
            patch.object(window, "_toast") as toast,
        ):
            window._on_start_build()
            run.call_args.kwargs["on_ok"]({
                "result_dir": "diagnostics", "validation": {"available": True, "passed": False, "exit_code": 1},
            })
        self.assertEqual(toast.call_args.args[2], "error")
        self.assertIn("diagnostics", window.build_page.step_label.text())
        self.assertNotIn("✓", window.build_page.step_label.text())
        self.assertTrue(window.build_page.checklist_card.isHidden())

    def test_layout_selection_does_not_rebuild_other_lists(self):
        window = self.window
        window.adapter.get_state_snapshot.return_value = {"audio_codec": {"selected_id": 7}}
        with (
            patch.object(window.customize_page, "update_state") as rebuild,
            patch.object(window.customize_page, "update_audio_selection") as audio,
            patch.object(window.macos_page, "update_state") as versions,
            patch.object(window.build_page, "update_state") as summary,
            patch.object(window, "_toast") as toast,
        ):
            window.adapter.set_audio_layout_id.return_value = False
            window._on_audio_layout_selected(7)
            toast.assert_not_called()
            window.adapter.set_audio_layout_id.return_value = True
            window._on_audio_layout_selected(7)
            audio.assert_called_once_with({"selected_id": 7})
            summary.assert_called_once()
            rebuild.assert_not_called()
            versions.assert_not_called()
            self.assertNotIn("alcid=", toast.call_args.args[1])

    def test_diff_dialog_is_released_after_close(self):
        self.window.adapter.last_original_config = {}
        self.window.adapter.last_generated_config = {}
        with patch.object(config_diff.ConfigDiffDialog, "exec", return_value=0):
            self.window._on_open_diff_viewer()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertIsNone(self.window.findChild(config_diff.ConfigDiffDialog))

    def test_invalid_darwin_version_warns_without_starting_background_work(self):
        adapter = self.window.adapter
        for raw, reason, message_key, values in (
            ("23.6.0", "no_report", "no_report", {}),
            ("23.6.x", "invalid_format", "invalid", {"version": "23.6.x"}),
            ("26.0.0", "out_of_range", "out_of_range", {"version": "26.0.0"}),
        ):
            with self.subTest(reason=reason):
                adapter.validate_custom_darwin_version.reset_mock()
                adapter.validate_custom_darwin_version.return_value = (False, "", reason)
                with patch.object(self.window, "_run_bg") as run, patch.object(self.window, "_toast") as toast:
                    self.window._on_apply_macos_version(f" {raw} ")

                adapter.validate_custom_darwin_version.assert_called_once_with(raw)
                adapter.apply_macos_version.assert_not_called()
                run.assert_not_called()
                t = self.window.tr_mgr.t
                toast.assert_called_once_with(
                    t(f"macos.custom_{message_key}_title"), t(f"macos.custom_{message_key}_body", **values), "warning",
                )

    def start_blocked_worker(self, *, lock_ui=True, silent=False):
        entered = threading.Event()
        release = threading.Event()
        callback = Mock()

        def run():
            entered.set()
            if not release.wait(WAIT_SECONDS * 3):
                raise TimeoutError("test did not release worker")
            return "done"

        self.assertTrue(self.window._run_bg(run, on_ok=callback, lock_ui=lock_ui, silent=silent))
        worker = self.window._active_workers[-1]
        self.addCleanup(self.release_worker, worker, release)
        self.assertTrue(entered.wait(WAIT_SECONDS))
        self.assertTrue(worker.isRunning())
        return worker, release, callback

    def release_worker(self, worker, release):
        release.set()
        if isValid(worker):
            self.assertTrue(worker.wait(int(WAIT_SECONDS * 1000)))
        self.app.processEvents()

    def test_close_waits_for_finished_signal_from_every_active_thread(self):
        first, release_first, first_callback = self.start_blocked_worker()
        last, release_last, last_callback = self.start_blocked_worker(lock_ui=False, silent=True)
        finished_first = threading.Event()
        finished_last = threading.Event()
        first.finished.connect(finished_first.set, Qt.ConnectionType.DirectConnection)
        last.finished.connect(finished_last.set, Qt.ConnectionType.DirectConnection)
        with (
            patch.object(main_window, "MessageBox") as confirm,
            patch.object(main_window.InfoBar, "info") as waiting_notice,
        ):
            confirm.return_value.exec.return_value = True
            self.assertFalse(self.window.close())
            confirm.return_value.exec.assert_called_once()
            waiting_notice.assert_called_once()

        first.finished_ok.emit("early result")
        self.app.processEvents()
        self.assertEqual(self.window.close_results, [False])
        self.assertFalse(self.window.isEnabled())
        self.assertFalse(finished_first.is_set())
        self.assertTrue(first.isRunning())
        self.assertTrue(last.isRunning())
        self.window.adapter.request_cancel.assert_called_once()

        release_first.set()
        self.wait_until(lambda: finished_first.is_set() and self.window._active_workers == [last])
        self.assertTrue(last.isRunning())
        self.assertFalse(self.window.close())
        self.assertEqual(self.window.close_results, [False, False])

        release_last.set()
        self.wait_until(lambda: finished_last.is_set() and self.window.close_results == [False, False, True])
        self.assertEqual(self.window._active_workers, [])
        first_callback.assert_not_called()
        last_callback.assert_not_called()

    def test_workflow_lock_refuses_second_task_until_first_finishes(self):
        worker, release, callback = self.start_blocked_worker()
        competing_task = Mock()
        competing_callback = Mock()

        with patch.object(self.window, "_show_busy_hint") as hint:
            self.assertFalse(self.window._run_bg(competing_task, on_ok=competing_callback))
            hint.assert_called_once()
        competing_task.assert_not_called()
        competing_callback.assert_not_called()
        self.assertEqual(self.window._active_workers, [worker])

        release.set()
        self.wait_until(lambda: callback.called)
        callback.assert_called_once_with("done")
        self.assertFalse(self.window._workflow_busy)
        _, release_next, callback_next = self.start_blocked_worker()
        release_next.set()
        self.wait_until(lambda: callback_next.called)
        callback_next.assert_called_once_with("done")
