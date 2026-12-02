"""Tree-based config.plist diff viewer widget & dialog."""

from __future__ import annotations

import binascii
import os
import plistlib
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    CheckBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    SubtitleLabel,
    TreeWidget,
    isDarkTheme,
)

from app.i18n import Translator


COL_KEY, COL_CHANGE, COL_TYPE, COL_OLD, COL_NEW = range(5)


def _format_value(val: Any, tr: Translator) -> str:
    """Short display text for a tree cell (may be truncated)."""
    if val is None:
        return "—"
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, (bytes, bytearray)):
        hex_str = binascii.hexlify(val).decode("ascii").upper()
        if len(hex_str) > 40:
            hex_str = hex_str[:40] + "... (" + tr.t("diff.bytes_count", count=len(val)) + ")"
        return f"<{hex_str}>"
    if isinstance(val, dict):
        return "{...} (" + tr.t("diff.items_count", count=len(val)) + ")"
    if isinstance(val, list):
        return "[...] (" + tr.t("diff.items_count", count=len(val)) + ")"
    text = str(val)
    if len(text) > 120:
        return text[:117] + "..."
    return text


def _full_value_text(val: Any) -> str:
    """Untruncated text of a raw value, used for clipboard copies."""
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, (bytes, bytearray)):
        return binascii.hexlify(val).decode("ascii").upper()
    if isinstance(val, (dict, list)):
        try:
            return plistlib.dumps(val, fmt=plistlib.FMT_XML, sort_keys=False).decode("utf-8")
        except Exception:
            return repr(val)
    if val is None:
        return ""
    return str(val)


def _type_name(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "Boolean"
    if isinstance(val, int):
        return "Number"
    if isinstance(val, (bytes, bytearray)):
        return "Data"
    if isinstance(val, dict):
        return "Dictionary"
    if isinstance(val, list):
        return "Array"
    return "String"


def _values_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(_values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(_values_equal(x, y) for x, y in zip(a, b))
    return a == b


class _DiffItem(QTreeWidgetItem):
    """Tree row that keeps the raw (untruncated) values and its key path."""

    def __init__(
        self,
        texts: List[str],
        path: List[str],
        old: Any,
        new: Any,
        has_old: bool,
        has_new: bool,
    ) -> None:
        super().__init__(texts)
        self.key_path = path
        self.raw_old = old
        self.raw_new = new
        self.has_old = has_old
        self.has_new = has_new


class ConfigDiffViewer(QWidget):
    """Interactive tree diff viewer comparing two plist dictionaries.

    Modes:
      - "config": Sample.plist vs generated config.plist (default)
      - "files":  two external .plist files picked by the user
      - "single": browse a single external .plist
    """

    mode_changed = Signal(str)

    CHANGE_COLORS_LIGHT = {
        "added": "#107c10",
        "modified": "#ca5010",
        "removed": "#c50f1f",
    }
    CHANGE_COLORS_DARK = {
        "added": "#4ade80",
        "modified": "#fb923c",
        "removed": "#f87171",
    }

    def __init__(
        self,
        translator: Optional[Translator] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.tr_mgr = translator if translator is not None else Translator("zh_CN")
        self._original: Dict[str, Any] = {}
        self._generated: Dict[str, Any] = {}
        self._stats = {"added": 0, "modified": 0, "removed": 0}
        self._mode = "config"
        self._single_path = ""
        self._old_name = ""
        self._new_name = ""
        self._last_dir = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)

        self.only_changed_cb = CheckBox("", self)
        self.only_changed_cb.setChecked(True)
        self.only_changed_cb.stateChanged.connect(self._rebuild_tree)

        self.search_edit = SearchLineEdit(self)
        self.search_edit.setFixedWidth(280)
        self.search_edit.textChanged.connect(self._apply_search)

        self.expand_btn = PushButton(FluentIcon.DOWN, "", self)
        self.expand_btn.clicked.connect(lambda: self.tree.expandAll())

        self.collapse_btn = PushButton(FluentIcon.UP, "", self)
        self.collapse_btn.clicked.connect(lambda: self.tree.collapseAll())

        self.open_plist_btn = PushButton(FluentIcon.DOCUMENT, "", self)
        self.open_plist_btn.clicked.connect(self._open_external_plist)

        self.compare_plist_btn = PushButton(FluentIcon.ALIGNMENT, "", self)
        self.compare_plist_btn.clicked.connect(self._compare_external_plists)

        toolbar.addWidget(self.only_changed_cb)
        toolbar.addWidget(self.search_edit)
        toolbar.addStretch(1)
        toolbar.addWidget(self.expand_btn)
        toolbar.addWidget(self.collapse_btn)
        toolbar.addWidget(self.open_plist_btn)
        toolbar.addWidget(self.compare_plist_btn)
        layout.addLayout(toolbar)

        # Stats bar
        self.stats_label = CaptionLabel("", self)
        self.stats_label.setWordWrap(True)
        layout.addWidget(self.stats_label)

        # Tree widget (Fluent styled, follows light/dark theme)
        self.tree = TreeWidget(self)
        self.tree.setColumnCount(5)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        header = self.tree.header()
        header.setSectionResizeMode(COL_KEY, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_CHANGE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_TYPE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_OLD, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_NEW, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(COL_KEY, 280)
        layout.addWidget(self.tree, 1)

        self.retranslate_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @property
    def CHANGE_COLORS(self) -> Dict[str, QColor]:  # noqa: N802 - kept for backward compatibility
        palette = self.CHANGE_COLORS_DARK if isDarkTheme() else self.CHANGE_COLORS_LIGHT
        return {k: QColor(v) for k, v in palette.items()}

    @property
    def mode(self) -> str:
        return self._mode

    def load_configs(
        self, original: Optional[Dict[str, Any]], generated: Optional[Dict[str, Any]]
    ) -> None:
        self._original = original or {}
        self._generated = generated or {}
        self._set_mode("config")
        self._rebuild_tree()

    def retranslate_ui(self) -> None:
        t = self.tr_mgr.t
        self.only_changed_cb.setText(t("diff.only_changed"))
        self.search_edit.setPlaceholderText(t("diff.search_placeholder"))
        self.expand_btn.setText(t("diff.expand_all"))
        self.collapse_btn.setText(t("diff.collapse_all"))
        self.open_plist_btn.setText(t("diff.open_plist_btn"))
        self.compare_plist_btn.setText(t("diff.compare_plist_btn"))
        self._apply_headers()
        self._rebuild_tree()

    # ------------------------------------------------------------------
    # Mode / headers
    # ------------------------------------------------------------------
    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        single = mode == "single"
        self.tree.setColumnHidden(COL_CHANGE, single)
        self.tree.setColumnHidden(COL_OLD, single)
        self.only_changed_cb.setEnabled(not single)
        self._apply_headers()
        self.mode_changed.emit(mode)

    def _apply_headers(self) -> None:
        t = self.tr_mgr.t
        if self._mode == "files":
            old_h, new_h = t("diff.col_old"), t("diff.col_new")
        elif self._mode == "single":
            old_h, new_h = t("diff.col_old"), t("diff.col_value")
        else:
            old_h, new_h = t("diff.col_sample"), t("diff.col_final")
        self.tree.setHeaderLabels(
            [t("diff.col_key"), t("diff.col_change"), t("diff.col_type"), old_h, new_h]
        )

    def _change_label(self, change: str) -> str:
        return self.tr_mgr.t(f"diff.change_{change}")

    # ------------------------------------------------------------------
    # External files
    # ------------------------------------------------------------------
    def _pick_plist(self, title: str, start_dir: str = "") -> str:
        path, _ = QFileDialog.getOpenFileName(
            self, title, start_dir or self._last_dir, self.tr_mgr.t("diff.file_filter")
        )
        if path:
            self._last_dir = os.path.dirname(path)
        return path or ""

    def _load_plist(self, path: str) -> Optional[Dict[str, Any]]:
        t = self.tr_mgr.t
        try:
            with open(path, "rb") as fh:
                data = plistlib.load(fh)
        except Exception as exc:
            self.stats_label.setText(t("diff.load_failed", error=exc))
            return None
        if not isinstance(data, dict):
            self.stats_label.setText(t("diff.not_dict", path=path))
            return None
        return data

    def _open_external_plist(self) -> None:
        path = self._pick_plist(self.tr_mgr.t("diff.pick_single_title"))
        if not path:
            return
        data = self._load_plist(path)
        if data is None:
            return
        self._original = {}
        self._generated = data
        self._single_path = path
        self._set_mode("single")
        self._rebuild_tree()

    def _compare_external_plists(self) -> None:
        t = self.tr_mgr.t
        old_path = self._pick_plist(t("diff.pick_old_title"))
        if not old_path:
            return
        new_path = self._pick_plist(t("diff.pick_new_title"), os.path.dirname(old_path))
        if not new_path:
            return
        old_data = self._load_plist(old_path)
        if old_data is None:
            return
        new_data = self._load_plist(new_path)
        if new_data is None:
            return
        self._original = old_data
        self._generated = new_data
        self._old_name = os.path.basename(old_path)
        self._new_name = os.path.basename(new_path)
        self._set_mode("files")
        if self.only_changed_cb.isChecked():
            self._rebuild_tree()
        else:
            # stateChanged triggers the rebuild
            self.only_changed_cb.setChecked(True)

    # ------------------------------------------------------------------
    # Tree building
    # ------------------------------------------------------------------
    def _rebuild_tree(self, *_args: Any) -> None:
        t = self.tr_mgr.t
        self.tree.clear()
        self._stats = {"added": 0, "modified": 0, "removed": 0}
        only_changed = self.only_changed_cb.isChecked() and self._mode != "single"

        if not self._original and not self._generated:
            self.stats_label.setText(t("diff.empty"))
            return

        self._populate_dict(
            self.tree.invisibleRootItem(), self._original, self._generated, only_changed, []
        )

        if self._mode == "single":
            self.stats_label.setText(t("diff.viewing_single", path=self._single_path))
        elif self._mode == "files":
            self.stats_label.setText(
                t("diff.stats_files", old=self._old_name, new=self._new_name, **self._stats)
            )
        else:
            self.stats_label.setText(t("diff.stats", **self._stats))
        # Expand top-level sections by default for quick scanning
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)
        self._apply_search(self.search_edit.text())

    def _style_item(self, item: QTreeWidgetItem, change: str) -> None:
        if self._mode == "single":
            return
        color = self.CHANGE_COLORS.get(change)
        if color is not None:
            brush = QBrush(color)
            item.setForeground(COL_KEY, brush)
            item.setForeground(COL_CHANGE, brush)
            item.setForeground(COL_NEW if change != "removed" else COL_OLD, brush)

    def _make_item(
        self,
        label: str,
        path: List[str],
        change: str,
        val_o: Any,
        val_g: Any,
        in_o: bool,
        in_g: bool,
    ) -> _DiffItem:
        eff_val = val_g if in_g else val_o
        item = _DiffItem(
            [
                label,
                "—" if self._mode == "single" else self._change_label(change),
                _type_name(eff_val),
                _format_value(val_o, self.tr_mgr) if in_o else "—",
                _format_value(val_g, self.tr_mgr) if in_g else "—",
            ],
            path,
            val_o,
            val_g,
            in_o,
            in_g,
        )
        self._style_item(item, change)
        return item

    def _populate_dict(
        self,
        parent: QTreeWidgetItem,
        orig: Dict[str, Any],
        gen: Dict[str, Any],
        only_changed: bool,
        path: List[str],
    ) -> bool:
        """Populate dict keys and return whether any descendant changed."""
        any_changed = False
        all_keys = sorted(set(orig.keys()) | set(gen.keys()), key=str)

        for key in all_keys:
            in_o = key in orig
            in_g = key in gen
            val_o = orig.get(key)
            val_g = gen.get(key)

            if self._mode == "single":
                change = "unchanged"
            elif in_o and in_g:
                change = "unchanged" if _values_equal(val_o, val_g) else "modified"
            elif in_g:
                change = "added"
            else:
                change = "removed"

            if only_changed and change == "unchanged":
                continue

            if change != "unchanged":
                any_changed = True

            is_nested_dict = isinstance(val_o, dict) and isinstance(val_g, dict)
            is_nested_list = isinstance(val_o, list) and isinstance(val_g, list)
            is_single_container = (
                (in_g and not in_o and isinstance(val_g, (dict, list)))
                or (in_o and not in_g and isinstance(val_o, (dict, list)))
            )

            eff_val = val_g if in_g else val_o
            child_path = path + [str(key)]
            item = self._make_item(str(key), child_path, change, val_o, val_g, in_o, in_g)

            if is_nested_dict:
                self._populate_dict(item, val_o, val_g, only_changed, child_path)
            elif is_nested_list:
                self._populate_list(item, val_o, val_g, only_changed, child_path)
            elif is_single_container:
                if change in self._stats:
                    self._stats[change] += 1
                if isinstance(eff_val, dict):
                    self._populate_dict(
                        item, val_o if in_o else {}, val_g if in_g else {}, False, child_path
                    )
                elif isinstance(eff_val, list):
                    self._populate_list(
                        item, val_o if in_o else [], val_g if in_g else [], False, child_path
                    )
            else:
                if change in self._stats:
                    self._stats[change] += 1

            parent.addChild(item)

        return any_changed

    def _populate_list(
        self,
        parent: QTreeWidgetItem,
        orig: List[Any],
        gen: List[Any],
        only_changed: bool,
        path: List[str],
    ) -> None:
        max_len = max(len(orig), len(gen))
        for i in range(max_len):
            in_o = i < len(orig)
            in_g = i < len(gen)
            val_o = orig[i] if in_o else None
            val_g = gen[i] if in_g else None

            if self._mode == "single":
                change = "unchanged"
            elif in_o and in_g:
                change = "unchanged" if _values_equal(val_o, val_g) else "modified"
            elif in_g:
                change = "added"
            else:
                change = "removed"

            if only_changed and change == "unchanged":
                continue

            eff_val = val_g if in_g else val_o
            index_label = f"[{i}]"
            label = index_label
            if isinstance(eff_val, dict):
                hint = eff_val.get("BundlePath") or eff_val.get("Path") or eff_val.get("Comment")
                if hint:
                    label = f"[{i}] {hint}"

            child_path = path + [index_label]
            item = self._make_item(label, child_path, change, val_o, val_g, in_o, in_g)

            if isinstance(val_o, dict) and isinstance(val_g, dict):
                self._populate_dict(item, val_o, val_g, only_changed, child_path)
            elif isinstance(eff_val, dict):
                if change in self._stats:
                    self._stats[change] += 1
                self._populate_dict(
                    item, val_o if in_o else {}, val_g if in_g else {}, False, child_path
                )
            elif isinstance(val_o, list) and isinstance(val_g, list):
                self._populate_list(item, val_o, val_g, only_changed, child_path)
            else:
                if change in self._stats:
                    self._stats[change] += 1

            parent.addChild(item)

    def _apply_search(self, keyword: str) -> None:
        q = keyword.strip().lower()

        def _filter_node(item: QTreeWidgetItem) -> bool:
            text_match = (not q) or any(
                q in (item.text(col) or "").lower() for col in (COL_KEY, COL_OLD, COL_NEW)
            )
            child_match = False
            for idx in range(item.childCount()):
                if _filter_node(item.child(idx)):
                    child_match = True
            visible = text_match or child_match
            item.setHidden(not visible)
            if q and child_match:
                item.setExpanded(True)
            return visible

        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            _filter_node(root.child(i))

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------
    def _show_context_menu(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if not isinstance(item, _DiffItem):
            return
        t = self.tr_mgr.t
        menu = RoundMenu(parent=self)

        key_name = item.key_path[-1] if item.key_path else item.text(COL_KEY)
        copy_key = Action(FluentIcon.COPY, t("diff.menu_copy_key"), menu)
        copy_key.triggered.connect(lambda: self._copy_text(key_name))
        menu.addAction(copy_key)

        copy_path = Action(FluentIcon.COPY, t("diff.menu_copy_path"), menu)
        full_path = " -> ".join(item.key_path)
        copy_path.triggered.connect(lambda: self._copy_text(full_path))
        menu.addAction(copy_path)

        menu.addSeparator()

        if self._mode != "single":
            copy_old = Action(FluentIcon.COPY, t("diff.menu_copy_old"), menu)
            copy_old.setEnabled(item.has_old)
            copy_old.triggered.connect(lambda: self._copy_text(_full_value_text(item.raw_old)))
            menu.addAction(copy_old)

        copy_new = Action(FluentIcon.COPY, t("diff.menu_copy_new"), menu)
        copy_new.setEnabled(item.has_new)
        copy_new.triggered.connect(lambda: self._copy_text(_full_value_text(item.raw_new)))
        menu.addAction(copy_new)

        if item.childCount() > 0:
            menu.addSeparator()
            expand = Action(FluentIcon.DOWN, t("diff.menu_expand"), menu)
            expand.triggered.connect(lambda: self._set_branch_expanded(item, True))
            collapse = Action(FluentIcon.UP, t("diff.menu_collapse"), menu)
            collapse.triggered.connect(lambda: self._set_branch_expanded(item, False))
            menu.addAction(expand)
            menu.addAction(collapse)

        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _set_branch_expanded(self, item: QTreeWidgetItem, expanded: bool) -> None:
        item.setExpanded(expanded)
        for idx in range(item.childCount()):
            self._set_branch_expanded(item.child(idx), expanded)

    def _copy_text(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        clipboard.setText(text)
        InfoBar.success(
            title=self.tr_mgr.t("diff.copied"),
            content="",
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=1500,
            parent=self.window(),
        )


class ConfigDiffDialog(QDialog):
    """Standalone resizable dialog hosting ConfigDiffViewer."""

    def __init__(
        self,
        original: Optional[Dict[str, Any]],
        generated: Optional[Dict[str, Any]],
        parent: Optional[QWidget] = None,
        translator: Optional[Translator] = None,
    ) -> None:
        super().__init__(parent)
        self.tr_mgr = translator if translator is not None else Translator("zh_CN")
        self.setObjectName("configDiffDialog")
        self.setWindowTitle(self.tr_mgr.t("diff.window_title"))
        self.resize(1080, 700)
        self._apply_theme_background()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        self.subtitle_label = SubtitleLabel(self.tr_mgr.t("diff.subtitle"), self)
        layout.addWidget(self.subtitle_label)
        self.viewer = ConfigDiffViewer(self.tr_mgr, self)
        self.viewer.mode_changed.connect(self._on_mode_changed)
        self.viewer.load_configs(original, generated)
        layout.addWidget(self.viewer, 1)

    def _apply_theme_background(self) -> None:
        bg = "#202020" if isDarkTheme() else "#f3f3f3"
        self.setStyleSheet(f"QDialog#configDiffDialog {{ background-color: {bg}; }}")

    def _on_mode_changed(self, mode: str) -> None:
        key = {"files": "diff.subtitle_files", "single": "diff.subtitle_single"}.get(
            mode, "diff.subtitle"
        )
        self.subtitle_label.setText(self.tr_mgr.t(key))
