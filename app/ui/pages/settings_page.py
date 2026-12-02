"""Settings & upstream core sync page with instant theme & language switching."""

from __future__ import annotations

import dataclasses
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
)

from app import APP_VERSION, UPSTREAM_REPO
from app.config import AppSettings
from app.core_updater import CoreVersionInfo
from app.i18n import Translator


MIRROR_KEYS = ["direct", "ghfast", "ghproxy_net", "ghproxy_cc", "custom"]
THEME_KEYS = ["auto", "light", "dark"]
LANGUAGE_OPTIONS = [
    ("zh_CN", "简体中文"),
    ("en_US", "English"),
]


class SettingsPage(ScrollArea):
    """Settings page: mirror acceleration, proxy, instant theme/language, output dir, core sync."""

    settings_changed = Signal(object)
    theme_changed = Signal(str)
    language_changed = Signal(str)
    check_core_requested = Signal()
    sync_core_requested = Signal()
    reset_core_requested = Signal()
    save_failed = Signal()
    # Carries a temporary AppSettings copy built from the (possibly unsaved) form
    probe_mirrors_requested = Signal(object)

    def __init__(
        self,
        settings: AppSettings,
        translator: Translator,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.tr_mgr = translator
        self._last_core_info: Optional[CoreVersionInfo] = None
        self._syncing_controls = False
        self._core_busy = False
        self._workflow_locked = False
        self._probe_busy = False
        self._last_probe_results: Optional[List[Dict[str, Any]]] = None
        self._fastest_probe: Optional[Dict[str, Any]] = None
        self.setObjectName("settingsPage")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.container = QWidget(self)
        self.setWidget(self.container)
        self.enableTransparentBackground()

        root = QVBoxLayout(self.container)
        root.setContentsMargins(28, 24, 28, 28)
        root.setSpacing(14)

        self.title_label = TitleLabel("", self.container)
        self.desc_label = BodyLabel("", self.container)
        self.desc_label.setWordWrap(True)
        root.addWidget(self.title_label)
        root.addWidget(self.desc_label)

        # --- Group 1: Network & GitHub Mirror ---
        net_card = CardWidget(self.container)
        net_lay = QVBoxLayout(net_card)
        net_lay.setContentsMargins(20, 16, 20, 16)
        net_lay.setSpacing(12)
        self.net_group_title = SubtitleLabel("", net_card)
        net_lay.addWidget(self.net_group_title)

        # Mirror selector
        m_row = QHBoxLayout()
        m_text = QVBoxLayout()
        self.mirror_title = StrongBodyLabel("", net_card)
        self.mirror_desc = CaptionLabel("", net_card)
        m_text.addWidget(self.mirror_title)
        m_text.addWidget(self.mirror_desc)
        self.mirror_combo = ComboBox(net_card)
        self.mirror_combo.setMinimumWidth(230)
        m_row.addLayout(m_text, 1)
        m_row.addWidget(self.mirror_combo)
        net_lay.addLayout(m_row)

        # Custom mirror URL
        cm_row = QHBoxLayout()
        cm_text = QVBoxLayout()
        self.custom_mirror_title = StrongBodyLabel("", net_card)
        self.custom_mirror_desc = CaptionLabel("", net_card)
        cm_text.addWidget(self.custom_mirror_title)
        cm_text.addWidget(self.custom_mirror_desc)
        self.custom_mirror_edit = LineEdit(net_card)
        self.custom_mirror_edit.setPlaceholderText("https://ghfast.top/")
        self.custom_mirror_edit.setText(settings.custom_mirror_url)
        self.custom_mirror_edit.setFixedWidth(260)
        cm_row.addLayout(cm_text, 1)
        cm_row.addWidget(self.custom_mirror_edit)
        net_lay.addLayout(cm_row)

        # HTTP Proxy
        p_row = QHBoxLayout()
        p_text = QVBoxLayout()
        self.proxy_title = StrongBodyLabel("", net_card)
        self.proxy_desc = CaptionLabel("", net_card)
        p_text.addWidget(self.proxy_title)
        p_text.addWidget(self.proxy_desc)
        self.proxy_edit = LineEdit(net_card)
        self.proxy_edit.setPlaceholderText("http://127.0.0.1:7890")
        self.proxy_edit.setText(settings.http_proxy)
        self.proxy_edit.setFixedWidth(260)
        p_row.addLayout(p_text, 1)
        p_row.addWidget(self.proxy_edit)
        net_lay.addLayout(p_row)

        # Mirror speed test
        probe_row = QHBoxLayout()
        probe_row.setSpacing(10)
        self.probe_btn = PushButton(FluentIcon.SPEED_HIGH, "", net_card)
        self.probe_btn.clicked.connect(self._on_probe_clicked)
        self.apply_fastest_btn = PushButton(FluentIcon.ACCEPT, "", net_card)
        self.apply_fastest_btn.clicked.connect(self._apply_fastest_mirror)
        self.apply_fastest_btn.hide()
        self.probe_hint_label = CaptionLabel("", net_card)
        self.probe_hint_label.setWordWrap(True)
        probe_row.addWidget(self.probe_btn)
        probe_row.addWidget(self.apply_fastest_btn)
        probe_row.addWidget(self.probe_hint_label, 1)
        net_lay.addLayout(probe_row)

        self.probe_result_label = BodyLabel("", net_card)
        self.probe_result_label.setWordWrap(True)
        self.probe_result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.probe_result_label.hide()
        net_lay.addWidget(self.probe_result_label)

        root.addWidget(net_card)

        # --- Group 2: Appearance & Output ---
        app_card = CardWidget(self.container)
        app_lay = QVBoxLayout(app_card)
        app_lay.setContentsMargins(20, 16, 20, 16)
        app_lay.setSpacing(12)
        self.app_group_title = SubtitleLabel("", app_card)
        app_lay.addWidget(self.app_group_title)

        # Theme (instant apply)
        t_row = QHBoxLayout()
        t_text = QVBoxLayout()
        self.theme_title = StrongBodyLabel("", app_card)
        self.theme_desc = CaptionLabel("", app_card)
        t_text.addWidget(self.theme_title)
        t_text.addWidget(self.theme_desc)
        self.theme_combo = ComboBox(app_card)
        self.theme_combo.setMinimumWidth(180)
        t_row.addLayout(t_text, 1)
        t_row.addWidget(self.theme_combo)
        app_lay.addLayout(t_row)

        # Language (instant apply)
        lang_row = QHBoxLayout()
        lang_text = QVBoxLayout()
        self.lang_title = StrongBodyLabel("", app_card)
        self.lang_desc = CaptionLabel("", app_card)
        lang_text.addWidget(self.lang_title)
        lang_text.addWidget(self.lang_desc)
        self.lang_combo = ComboBox(app_card)
        self.lang_combo.setMinimumWidth(180)
        for key, label in LANGUAGE_OPTIONS:
            self.lang_combo.addItem(label, userData=key)
        l_idx = next((i for i, (k, _) in enumerate(LANGUAGE_OPTIONS) if k == settings.language), 0)
        self.lang_combo.setCurrentIndex(l_idx)
        lang_row.addLayout(lang_text, 1)
        lang_row.addWidget(self.lang_combo)
        app_lay.addLayout(lang_row)

        # Output dir
        o_row = QHBoxLayout()
        o_text = QVBoxLayout()
        self.output_title = StrongBodyLabel("", app_card)
        self.output_desc = CaptionLabel("", app_card)
        o_text.addWidget(self.output_title)
        o_text.addWidget(self.output_desc)
        self.output_edit = LineEdit(app_card)
        self.output_edit.setPlaceholderText(str(settings.get_effective_output_dir()))
        self.output_edit.setText(settings.output_dir)
        self.output_edit.setFixedWidth(260)
        self.browse_out_btn = PushButton(FluentIcon.FOLDER, "", app_card)
        self.browse_out_btn.clicked.connect(self._browse_output_dir)
        o_row.addLayout(o_text, 1)
        o_row.addWidget(self.output_edit)
        o_row.addWidget(self.browse_out_btn)
        app_lay.addLayout(o_row)

        save_row = QHBoxLayout()
        self.reset_btn = PushButton(FluentIcon.SYNC, "", app_card)
        self.reset_btn.clicked.connect(self._reset_defaults)
        save_row.addWidget(self.reset_btn)
        save_row.addStretch(1)
        self.unsaved_label = CaptionLabel("", app_card)
        self.unsaved_label.setTextColor(QColor("#ca5010"), QColor("#fb923c"))
        self.unsaved_label.hide()
        save_row.addWidget(self.unsaved_label)
        self.save_btn = PrimaryPushButton(FluentIcon.SAVE, "", app_card)
        self.save_btn.clicked.connect(self._save_settings)
        save_row.addWidget(self.save_btn)
        app_lay.addLayout(save_row)

        root.addWidget(app_card)

        # --- Group 3: Upstream Core Management ---
        core_card = CardWidget(self.container)
        core_lay = QVBoxLayout(core_card)
        core_lay.setContentsMargins(20, 16, 20, 16)
        core_lay.setSpacing(10)
        self.core_group_title = SubtitleLabel("", core_card)
        core_lay.addWidget(self.core_group_title)

        self.core_info_label = BodyLabel("", core_card)
        self.core_info_label.setWordWrap(True)
        core_lay.addWidget(self.core_info_label)

        self.auto_check_cb = CheckBox("", core_card)
        self.auto_check_cb.setChecked(bool(getattr(settings, "auto_check_core", True)))
        core_lay.addWidget(self.auto_check_cb)

        core_btn_row = QHBoxLayout()
        core_btn_row.setSpacing(12)
        self.check_core_btn = PushButton(FluentIcon.SYNC, "", core_card)
        self.check_core_btn.clicked.connect(self.check_core_requested.emit)
        self.sync_core_btn = PrimaryPushButton(FluentIcon.UPDATE, "", core_card)
        self.sync_core_btn.clicked.connect(self.sync_core_requested.emit)
        self.reset_core_btn = PushButton(FluentIcon.HISTORY, "", core_card)
        self.reset_core_btn.clicked.connect(self.reset_core_requested.emit)
        self.reset_core_btn.hide()
        core_btn_row.addWidget(self.check_core_btn)
        core_btn_row.addWidget(self.sync_core_btn)
        core_btn_row.addWidget(self.reset_core_btn)
        core_btn_row.addStretch(1)
        core_lay.addLayout(core_btn_row)
        root.addWidget(core_card)

        # --- Group 4: About ---
        about_card = CardWidget(self.container)
        about_lay = QVBoxLayout(about_card)
        about_lay.setContentsMargins(20, 16, 20, 16)
        about_lay.setSpacing(6)
        self.about_group_title = SubtitleLabel("", about_card)
        self.about_body = BodyLabel("", about_card)
        self.about_body.setWordWrap(True)
        about_lay.addWidget(self.about_group_title)
        about_lay.addWidget(self.about_body)
        root.addWidget(about_card)

        root.addStretch(1)

        for desc_lbl in (
            self.mirror_desc,
            self.custom_mirror_desc,
            self.proxy_desc,
            self.theme_desc,
            self.lang_desc,
            self.output_desc,
        ):
            desc_lbl.setWordWrap(True)

        # Populate translated texts first, then connect instant-apply signals
        self.retranslate_ui()
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo_changed)
        self.lang_combo.currentIndexChanged.connect(self._on_lang_combo_changed)
        self.mirror_combo.currentIndexChanged.connect(self._update_custom_mirror_state)
        self.auto_check_cb.stateChanged.connect(self._on_auto_check_changed)
        # Unsaved-change awareness for fields that require clicking Save
        self.mirror_combo.currentIndexChanged.connect(self._update_unsaved_hint)
        self.custom_mirror_edit.textChanged.connect(self._update_unsaved_hint)
        self.proxy_edit.textChanged.connect(self._update_unsaved_hint)
        self.output_edit.textChanged.connect(self._update_unsaved_hint)
        self._update_custom_mirror_state()
        self._update_unsaved_hint()

    def retranslate_ui(self) -> None:
        t = self.tr_mgr.t
        self._syncing_controls = True
        try:
            self.title_label.setText(t("settings.title"))
            self.desc_label.setText(t("settings.desc"))
            self.net_group_title.setText(t("settings.network_group"))
            self.mirror_title.setText(t("settings.mirror_title"))
            self.mirror_desc.setText(t("settings.mirror_desc"))
            self.custom_mirror_title.setText(t("settings.custom_mirror_title"))
            self.custom_mirror_desc.setText(t("settings.custom_mirror_desc"))
            self.proxy_title.setText(t("settings.proxy_title"))
            self.proxy_desc.setText(t("settings.proxy_desc"))
            self.app_group_title.setText(t("settings.appearance_group"))
            self.theme_title.setText(t("settings.theme_title"))
            self.theme_desc.setText(t("settings.theme_desc"))
            self.lang_title.setText(t("settings.lang_title"))
            self.lang_desc.setText(t("settings.lang_desc"))
            self.output_title.setText(t("settings.output_title"))
            self.output_desc.setText(t("settings.output_desc"))
            self.browse_out_btn.setText(t("settings.browse_btn"))
            self.reset_btn.setText(t("settings.reset_btn"))
            self.save_btn.setText(t("settings.save_btn"))
            self.unsaved_label.setText(t("settings.unsaved_hint"))
            self.apply_fastest_btn.setText(t("settings.probe_apply_fastest_btn"))
            self.probe_hint_label.setText(t("settings.probe_hint"))
            self._apply_probe_btn_text()
            self.core_group_title.setText(t("settings.core_group"))
            self.check_core_btn.setText(t("settings.core_check_btn"))
            self.sync_core_btn.setText(t("settings.core_sync_btn"))
            self.reset_core_btn.setText(t("settings.core_reset_btn"))
            self.auto_check_cb.setText(t("settings.auto_check_core"))
            self.about_group_title.setText(t("settings.about_group"))
            self.about_body.setText(
                t("settings.about_body", ver=APP_VERSION, repo=UPSTREAM_REPO)
            )

            # Rebuild Mirror & Theme ComboBox labels while preserving the (possibly unsaved) selection
            current_mirror = self.mirror_combo.currentData()
            if current_mirror not in MIRROR_KEYS:
                current_mirror = self.settings.mirror_mode
            self.mirror_combo.clear()
            for key in MIRROR_KEYS:
                self.mirror_combo.addItem(t(f"settings.mirror_{key}"), userData=key)
            m_idx = MIRROR_KEYS.index(current_mirror) if current_mirror in MIRROR_KEYS else 0
            self.mirror_combo.setCurrentIndex(m_idx)

            self.theme_combo.clear()
            for key in THEME_KEYS:
                self.theme_combo.addItem(t(f"settings.theme_{key}"), userData=key)
            t_idx = THEME_KEYS.index(self.settings.theme) if self.settings.theme in THEME_KEYS else 0
            self.theme_combo.setCurrentIndex(t_idx)

            l_idx = next((i for i, (k, _) in enumerate(LANGUAGE_OPTIONS) if k == self.settings.language), 0)
            self.lang_combo.setCurrentIndex(l_idx)
        finally:
            self._syncing_controls = False

        self._update_custom_mirror_state()
        self._update_unsaved_hint()
        if self._last_probe_results is not None and not self._probe_busy:
            self.show_probe_results(self._last_probe_results)
        if self._last_core_info is not None:
            self.update_core_info(self._last_core_info)

    def _update_custom_mirror_state(self, _index: int = -1) -> None:
        self.custom_mirror_edit.setEnabled(self.mirror_combo.currentData() == "custom")

    def _make_candidate(self) -> AppSettings:
        """Copy of the shared settings; edits go here first so a failed save never dirties the original."""
        return dataclasses.replace(self.settings)

    def _commit_candidate(self, candidate: AppSettings) -> bool:
        """Persist the candidate; only on success copy it into the shared settings object.

        On failure the controls are rolled back to the current settings and only save_failed is emitted.
        """
        if candidate.save() is False:
            self._sync_controls_from_settings()
            self.save_failed.emit()
            return False
        # Update in place so MainWindow / CoreAdapter keep sharing the same object
        for field in dataclasses.fields(AppSettings):
            setattr(self.settings, field.name, getattr(candidate, field.name))
        self._update_unsaved_hint()
        return True

    def _sync_controls_from_settings(self) -> None:
        """Reset every editable control to the values in self.settings without triggering handlers."""
        s = self.settings
        self._syncing_controls = True
        try:
            m_idx = MIRROR_KEYS.index(s.mirror_mode) if s.mirror_mode in MIRROR_KEYS else 0
            self.mirror_combo.setCurrentIndex(m_idx)
            self.custom_mirror_edit.setText(s.custom_mirror_url)
            self.proxy_edit.setText(s.http_proxy)
            t_idx = THEME_KEYS.index(s.theme) if s.theme in THEME_KEYS else 0
            self.theme_combo.setCurrentIndex(t_idx)
            l_idx = next((i for i, (k, _) in enumerate(LANGUAGE_OPTIONS) if k == s.language), 0)
            self.lang_combo.setCurrentIndex(l_idx)
            self.output_edit.setText(s.output_dir)
            self.auto_check_cb.setChecked(bool(s.auto_check_core))
        finally:
            self._syncing_controls = False
        self._update_custom_mirror_state()
        self._update_unsaved_hint()

    def _on_auto_check_changed(self, _state: int) -> None:
        if self._syncing_controls:
            return
        candidate = self._make_candidate()
        candidate.auto_check_core = self.auto_check_cb.isChecked()
        self._commit_candidate(candidate)

    def _on_theme_combo_changed(self, _index: int) -> None:
        if self._syncing_controls:
            return
        theme = self.theme_combo.currentData() or "auto"
        candidate = self._make_candidate()
        candidate.theme = theme
        if self._commit_candidate(candidate):
            self.theme_changed.emit(theme)

    def _on_lang_combo_changed(self, _index: int) -> None:
        if self._syncing_controls:
            return
        lang = self.lang_combo.currentData() or "zh_CN"
        candidate = self._make_candidate()
        candidate.language = lang
        if self._commit_candidate(candidate):
            self.language_changed.emit(lang)

    def _browse_output_dir(self) -> None:
        title = "选择 EFI 输出目录" if self.tr_mgr.is_zh else "Select EFI Output Folder"
        folder = QFileDialog.getExistingDirectory(self, title)
        if folder:
            self.output_edit.setText(folder)

    def _save_settings(self) -> None:
        proxy = self.proxy_edit.text().strip()
        if proxy and "://" not in proxy:
            proxy = f"http://{proxy}"
            self.proxy_edit.setText(proxy)
        candidate = self._make_candidate()
        candidate.mirror_mode = self.mirror_combo.currentData() or "direct"
        candidate.custom_mirror_url = self.custom_mirror_edit.text().strip()
        candidate.http_proxy = proxy
        candidate.theme = self.theme_combo.currentData() or "auto"
        candidate.language = self.lang_combo.currentData() or "zh_CN"
        candidate.output_dir = self.output_edit.text().strip()
        candidate.auto_check_core = self.auto_check_cb.isChecked()
        if self._commit_candidate(candidate):
            self.settings_changed.emit(self.settings)

    def _reset_defaults(self) -> None:
        defaults = AppSettings()
        old_theme = self.settings.theme
        old_language = self.settings.language
        candidate = self._make_candidate()
        candidate.mirror_mode = defaults.mirror_mode
        candidate.custom_mirror_url = defaults.custom_mirror_url
        candidate.http_proxy = defaults.http_proxy
        candidate.theme = defaults.theme
        candidate.language = defaults.language
        candidate.output_dir = defaults.output_dir
        candidate.auto_check_core = defaults.auto_check_core
        if not self._commit_candidate(candidate):
            return

        self._sync_controls_from_settings()
        if self.settings.theme != old_theme:
            self.theme_changed.emit(self.settings.theme)
        if self.settings.language != old_language:
            self.language_changed.emit(self.settings.language)
        self.settings_changed.emit(self.settings)

    # ------------------------------------------------------------------
    # Unsaved network / path changes
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_proxy(proxy: str) -> str:
        proxy = (proxy or "").strip()
        if proxy and "://" not in proxy:
            proxy = f"http://{proxy}"
        return proxy

    def _has_unsaved_changes(self) -> bool:
        s = self.settings
        mirror = self.mirror_combo.currentData()
        if mirror in MIRROR_KEYS and mirror != s.mirror_mode:
            return True
        if self.custom_mirror_edit.text().strip() != (s.custom_mirror_url or "").strip():
            return True
        if self._normalize_proxy(self.proxy_edit.text()) != self._normalize_proxy(s.http_proxy):
            return True
        return self.output_edit.text().strip() != (s.output_dir or "").strip()

    def _update_unsaved_hint(self, *_args: Any) -> None:
        if self._syncing_controls:
            return
        self.unsaved_label.setVisible(self._has_unsaved_changes())
        self._refresh_fastest_button()

    # ------------------------------------------------------------------
    # Mirror speed test
    # ------------------------------------------------------------------
    def _build_probe_candidate(self) -> AppSettings:
        """Temporary settings from the current form so unsaved mirrors / proxies can be tested."""
        candidate = self._make_candidate()
        mirror = self.mirror_combo.currentData()
        candidate.mirror_mode = mirror if mirror in MIRROR_KEYS else self.settings.mirror_mode
        candidate.custom_mirror_url = self.custom_mirror_edit.text().strip()
        candidate.http_proxy = self._normalize_proxy(self.proxy_edit.text())
        return candidate

    def _on_probe_clicked(self) -> None:
        if self._probe_busy:
            return
        self.probe_mirrors_requested.emit(self._build_probe_candidate())

    def _apply_probe_btn_text(self) -> None:
        t = self.tr_mgr.t
        self.probe_btn.setText(t("settings.probe_running") if self._probe_busy else t("settings.probe_btn"))

    def set_probe_busy(self, busy: bool) -> None:
        self._probe_busy = busy
        self.probe_btn.setEnabled(not busy)
        self._apply_probe_btn_text()
        self._refresh_fastest_button()

    def _probe_display_name(self, item: Dict[str, Any]) -> str:
        key = str(item.get("key") or "")
        prefix = str(item.get("prefix") or "")
        if key == "direct" or (not key and not prefix):
            return self.tr_mgr.t("settings.probe_name_direct")
        host = urlparse(prefix).netloc if "://" in prefix else prefix.strip("/")
        if key == "custom":
            label = self.tr_mgr.t("settings.mirror_custom")
            return f"{label} ({host})" if host else label
        return host or key

    def _probe_fail_reason(self, item: Dict[str, Any]) -> str:
        err = str(item.get("error") or "").lower()
        if "timeout" in err or "timed out" in err or "超时" in err:
            return self.tr_mgr.t("settings.probe_timeout")
        return self.tr_mgr.t("settings.probe_unavailable")

    def show_probe_results(self, results: List[Dict[str, Any]]) -> None:
        t = self.tr_mgr.t
        results = [r for r in (results or []) if isinstance(r, dict)]
        self._last_probe_results = results
        ok_items = [r for r in results if r.get("ok") and r.get("latency_ms") is not None]
        self._fastest_probe = min(ok_items, key=lambda r: r["latency_ms"]) if ok_items else None

        if not results:
            text = t("settings.probe_empty")
        else:
            parts = []
            for r in results:
                name = self._probe_display_name(r)
                if r.get("ok") and r.get("latency_ms") is not None:
                    parts.append(t("settings.probe_item_ok", name=name, ms=r["latency_ms"]))
                else:
                    parts.append(
                        t("settings.probe_item_fail", name=name, reason=self._probe_fail_reason(r))
                    )
            lines = [t("settings.probe_summary", items="  |  ".join(parts))]
            if self._fastest_probe is not None:
                lines.append(
                    t(
                        "settings.probe_fastest",
                        name=self._probe_display_name(self._fastest_probe),
                        ms=self._fastest_probe["latency_ms"],
                    )
                )
            else:
                lines.append(t("settings.probe_none_ok"))
            text = "\n".join(lines)
        self.probe_result_label.setText(text)
        self.probe_result_label.show()
        self._refresh_fastest_button()

    def _fastest_target(self) -> Optional[Tuple[str, Optional[str]]]:
        """(mirror_key, custom_prefix) the fastest probe result maps to, or None."""
        best = self._fastest_probe
        if best is None:
            return None
        key = str(best.get("key") or "")
        prefix = str(best.get("prefix") or "")
        if key in MIRROR_KEYS and key != "custom":
            return key, None
        if prefix:
            return "custom", prefix
        return None

    def _refresh_fastest_button(self) -> None:
        target = self._fastest_target()
        visible = False
        if target is not None and not self._probe_busy:
            key, prefix = target
            if key != self.mirror_combo.currentData():
                visible = True
            elif prefix is not None and prefix.strip() != self.custom_mirror_edit.text().strip():
                visible = True
        self.apply_fastest_btn.setVisible(visible)

    def _apply_fastest_mirror(self) -> None:
        target = self._fastest_target()
        if target is None:
            return
        key, prefix = target
        if prefix is not None:
            self.custom_mirror_edit.setText(prefix)
        self.mirror_combo.setCurrentIndex(MIRROR_KEYS.index(key))
        self._update_custom_mirror_state()
        self._update_unsaved_hint()

    def _apply_core_button_state(self) -> None:
        info = self._last_core_info
        can_sync = bool(getattr(info, "can_sync", info.is_git_repo)) if info is not None else False
        self.check_core_btn.setEnabled(not self._core_busy)
        # Sync/reset rewrite core files, so they are also locked while a workflow task runs
        self.sync_core_btn.setEnabled(can_sync and not self._core_busy and not self._workflow_locked)
        self.reset_core_btn.setEnabled(not self._core_busy and not self._workflow_locked)

    def set_core_busy(self, busy: bool) -> None:
        self._core_busy = busy
        self._apply_core_button_state()

    def set_workflow_locked(self, locked: bool) -> None:
        self._workflow_locked = locked
        self._apply_core_button_state()

    def update_core_info(self, info: CoreVersionInfo) -> None:
        self._last_core_info = info
        t = self.tr_mgr.t
        unknown = t("settings.core_unknown")
        source = getattr(info, "source", "git" if info.is_git_repo else "bundled")
        source_key = source if source in ("git", "override", "bundled") else "git"

        lines = [
            t("settings.core_local_line", sha=info.short_local_sha, date=info.local_date or unknown),
            t("settings.core_subject_line", subject=info.local_subject or t("settings.core_none")),
            t("settings.core_source_line", source=t(f"settings.core_source_{source_key}")),
        ]
        if info.remote_sha:
            if info.has_update is False:
                status = t("settings.core_status_latest")
            elif info.has_update is True:
                status = t("settings.core_status_update")
            else:
                status = t("settings.core_status_unknown")
            lines.append(
                t("settings.core_remote_line", sha=info.short_remote_sha, date=info.remote_date or unknown)
            )
            lines.append(t("settings.core_status_line", status=status))
        elif info.error:
            lines.append(t("settings.core_note_line", error=info.error))

        self.core_info_label.setText("\n".join(lines))
        self.reset_core_btn.setVisible(source == "override")
        self._apply_core_button_state()
