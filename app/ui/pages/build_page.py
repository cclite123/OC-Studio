"""Step 4: Build OpenCore EFI page with live progress, download status, and logs."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PlainTextEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
)

from app.i18n import Translator


class BuildPage(ScrollArea):
    """Step 4 page: confirm summary, run build, watch progress and logs."""

    build_requested = Signal()
    open_result_requested = Signal(str)
    open_diff_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, translator: Translator, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.tr_mgr = translator
        self._last_snapshot: Optional[Dict[str, Any]] = None
        self._last_output_dir: str = ""
        self._last_result_dir: str = ""
        self._last_result: Optional[Dict[str, Any]] = None
        self._ready_flag: bool = False
        self._building: bool = False
        self._cancelling: bool = False
        self._busy: bool = False
        # Last raw progress args, so a language switch can re-render them in the new language
        self._last_build_progress: Optional[Tuple[str, List[str], int, bool]] = None
        self._last_download_progress: Optional[Tuple[int, str, float, float]] = None
        self.setObjectName("buildPage")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.container = QWidget(self)
        self.setWidget(self.container)
        self.enableTransparentBackground()

        self.root_layout = QVBoxLayout(self.container)
        self.root_layout.setContentsMargins(28, 24, 28, 28)
        self.root_layout.setSpacing(14)

        self.title_label = TitleLabel("", self.container)
        self.desc_label = BodyLabel("", self.container)
        self.desc_label.setWordWrap(True)
        self.root_layout.addWidget(self.title_label)
        self.root_layout.addWidget(self.desc_label)

        # Summary card
        self.summary_card = CardWidget(self.container)
        sum_layout = QVBoxLayout(self.summary_card)
        sum_layout.setContentsMargins(20, 16, 20, 16)
        sum_layout.setSpacing(6)
        self.summary_title = StrongBodyLabel("", self.summary_card)
        self.summary_label = BodyLabel("", self.summary_card)
        self.summary_label.setWordWrap(True)
        sum_layout.addWidget(self.summary_title)
        sum_layout.addWidget(self.summary_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        self.start_btn = PrimaryPushButton(FluentIcon.PLAY, "", self.summary_card)
        self.start_btn.setEnabled(False)
        self.start_btn.clicked.connect(self.build_requested.emit)

        self.open_btn = PushButton(FluentIcon.FOLDER, "", self.summary_card)
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._on_open_result)

        self.diff_btn = PushButton(FluentIcon.DOCUMENT, "", self.summary_card)
        self.diff_btn.clicked.connect(self.open_diff_requested.emit)

        self.cancel_btn = PushButton(FluentIcon.CANCEL, "", self.summary_card)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)

        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.open_btn)
        btn_row.addWidget(self.diff_btn)
        btn_row.addStretch(1)
        sum_layout.addLayout(btn_row)
        self.root_layout.addWidget(self.summary_card)

        # Progress card
        self.progress_card = CardWidget(self.container)
        prog_layout = QVBoxLayout(self.progress_card)
        prog_layout.setContentsMargins(20, 16, 20, 16)
        prog_layout.setSpacing(8)
        self.progress_title = StrongBodyLabel("", self.progress_card)
        self.step_label = BodyLabel("", self.progress_card)
        self.step_label.setWordWrap(True)
        self.step_bar = ProgressBar(self.progress_card)
        self.step_bar.setRange(0, 100)
        self.step_bar.setValue(0)

        self.download_label = CaptionLabel("", self.progress_card)
        self.download_label.setWordWrap(True)
        self.download_bar = ProgressBar(self.progress_card)
        self.download_bar.setRange(0, 100)
        self.download_bar.setValue(0)

        prog_layout.addWidget(self.progress_title)
        prog_layout.addWidget(self.step_label)
        prog_layout.addWidget(self.step_bar)
        prog_layout.addWidget(self.download_label)
        prog_layout.addWidget(self.download_bar)
        self.root_layout.addWidget(self.progress_card)

        # ocvalidate result card
        self.validation_card = CardWidget(self.container)
        val_layout = QVBoxLayout(self.validation_card)
        val_layout.setContentsMargins(20, 16, 20, 16)
        val_layout.setSpacing(8)
        self.validation_header = CaptionLabel("", self.validation_card)
        self.validation_title = StrongBodyLabel("", self.validation_card)
        self.validation_title.setWordWrap(True)
        self.validation_hint = CaptionLabel("", self.validation_card)
        self.validation_hint.setWordWrap(True)
        self.validation_output = PlainTextEdit(self.validation_card)
        self.validation_output.setReadOnly(True)
        self.validation_output.setFixedHeight(120)
        val_layout.addWidget(self.validation_header)
        val_layout.addWidget(self.validation_title)
        val_layout.addWidget(self.validation_hint)
        val_layout.addWidget(self.validation_output)
        self.validation_hint.hide()
        self.validation_output.hide()
        self.validation_card.hide()
        self.root_layout.addWidget(self.validation_card)

        # Post-build checklist card
        self.checklist_card = CardWidget(self.container)
        chk_layout = QVBoxLayout(self.checklist_card)
        chk_layout.setContentsMargins(20, 16, 20, 16)
        chk_layout.setSpacing(6)
        self.checklist_title = SubtitleLabel("", self.checklist_card)
        self.checklist_body = BodyLabel("", self.checklist_card)
        self.checklist_body.setWordWrap(True)
        chk_layout.addWidget(self.checklist_title)
        chk_layout.addWidget(self.checklist_body)
        self.checklist_card.hide()
        self.root_layout.addWidget(self.checklist_card)

        # Live log card
        log_card = CardWidget(self.container)
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(20, 14, 20, 14)
        log_layout.setSpacing(8)

        log_header = QHBoxLayout()
        self.log_title = StrongBodyLabel("", log_card)
        self.clear_log_btn = PushButton(FluentIcon.DELETE, "", log_card)
        self.clear_log_btn.clicked.connect(self.clear_logs)
        self.copy_log_btn = PushButton(FluentIcon.COPY, "", log_card)
        self.copy_log_btn.clicked.connect(self._copy_logs)
        log_header.addWidget(self.log_title)
        log_header.addStretch(1)
        log_header.addWidget(self.copy_log_btn)
        log_header.addWidget(self.clear_log_btn)
        log_layout.addLayout(log_header)

        self.log_view = PlainTextEdit(log_card)
        self.log_view.setReadOnly(True)
        self.log_view.document().setMaximumBlockCount(3000)
        self.log_view.setMinimumHeight(240)
        log_layout.addWidget(self.log_view)
        self.root_layout.addWidget(log_card)

        self.root_layout.addStretch(1)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        t = self.tr_mgr.t
        self.title_label.setText(t("build.title"))
        self.desc_label.setText(t("build.desc"))
        self.summary_title.setText(t("build.summary_title"))
        self.start_btn.setText(t("build.start_btn"))
        self.open_btn.setText(t("build.open_result_btn"))
        self.diff_btn.setText(t("build.diff_btn"))
        self.progress_title.setText(t("build.progress_title"))
        self.checklist_title.setText(t("build.bios_title"))
        self.log_title.setText(t("build.log_title"))
        self.clear_log_btn.setText(t("build.clear_log_btn"))
        self.copy_log_btn.setText(t("build.copy_log_btn"))
        self.cancel_btn.setText(t("build.cancelling") if self._cancelling else t("build.cancel_btn"))
        self.validation_header.setText(t("build.validation_title"))

        if self._last_build_progress is not None:
            self._render_build_progress(*self._last_build_progress)
        elif self.step_bar.value() == 0:
            self.step_label.setText(t("build.waiting"))
        elif self._building:
            self.step_label.setText(t("build.building"))
        if self._last_download_progress is not None:
            self._render_download_progress(*self._last_download_progress)
        else:
            self.download_label.setText(t("build.no_download"))

        if self._last_snapshot:
            self.update_state(self._last_snapshot, self._last_output_dir)
        else:
            self.summary_label.setText(t("build.no_report"))

        if self._last_result:
            self.show_build_result(self._last_result)

    def _on_open_result(self) -> None:
        if self._last_result_dir:
            self.open_result_requested.emit(self._last_result_dir)

    def clear_logs(self) -> None:
        self.log_view.clear()

    def _copy_logs(self) -> None:
        QApplication.clipboard().setText(self.log_view.toPlainText())
        InfoBar.success(
            title=self.tr_mgr.t("build.log_copied"),
            content="",
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=2000,
            parent=self.window(),
        )

    def _on_cancel_clicked(self) -> None:
        if self._cancelling:
            return
        self._cancelling = True
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText(self.tr_mgr.t("build.cancelling"))
        self.cancel_requested.emit()

    def append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _reset_progress_widgets(self) -> None:
        t = self.tr_mgr.t
        self._last_build_progress = None
        self._last_download_progress = None
        self.step_bar.setValue(0)
        self.download_bar.setValue(0)
        self.step_label.setText(t("build.waiting"))
        self.download_label.setText(t("build.no_download"))

    def set_busy(self, busy: bool, is_building: bool = False) -> None:
        self._busy = busy
        self.start_btn.setEnabled((not busy) and self._ready_flag)
        if busy:
            if is_building:
                self._building = True
                self._cancelling = False
                self.cancel_btn.setText(self.tr_mgr.t("build.cancel_btn"))
                self.cancel_btn.setEnabled(True)
                self.cancel_btn.show()
                self._last_build_progress = None
                self._last_download_progress = None
                self.step_label.setText(self.tr_mgr.t("build.building"))
                self.step_bar.setValue(5)
                self.download_bar.setValue(0)
                self.download_label.setText(self.tr_mgr.t("build.no_download"))
            return

        # busy -> False: never leave a fake "building..." state behind
        self.cancel_btn.hide()
        self.cancel_btn.setEnabled(False)
        self._cancelling = False
        if self._building and self.step_bar.value() < 100:
            self._reset_progress_widgets()
        self._building = False

    def reset_build_output(self) -> None:
        """Drop the previous EFI result, validation and checklist (stale after report/version change)."""
        self._last_result = None
        self._last_result_dir = ""
        self.open_btn.setEnabled(False)
        self.checklist_body.setText("")
        self.checklist_card.hide()
        self._clear_validation()
        self._reset_progress_widgets()

    def update_state(self, snapshot: Dict[str, Any], output_dir: str) -> None:
        self._last_snapshot = snapshot
        self._last_output_dir = output_dir
        report = snapshot.get("hardware_report")
        macos_name = snapshot.get("macos_name")
        smbios = snapshot.get("smbios_model")
        if not report or not macos_name:
            self._ready_flag = False
            self.start_btn.setEnabled(False)
            self.summary_label.setText(self.tr_mgr.t("build.no_report"))
            return

        self._ready_flag = True
        self.start_btn.setEnabled(not self._busy)
        zh = self.tr_mgr.is_zh

        mb = report.get("Motherboard", {}).get("Name", "Unknown")
        cpu = report.get("CPU", {}).get("Processor Name", "Unknown")
        audio_id = snapshot.get("audio_layout_id")

        if zh:
            acpi_state = "已加载" if snapshot.get("acpi_loaded") else "未加载（部分 ACPI 补丁将被跳过）"
            oclp_text = "是（需进系统后打 OCLP 补丁）" if snapshot.get("needs_oclp") else "否（纯原生配置）"
            audio_line = f"Layout ID {audio_id}" if audio_id is not None else "自动 / 不适用"
            lines = [
                f"• 主板 / CPU：{mb}  |  {cpu}",
                f"• 目标 macOS：{macos_name}（Darwin {snapshot.get('macos_version')}）",
                f"• 机型 SMBIOS：{smbios}  |  声卡注入：{audio_line}",
                f"• ACPI 表状态：{acpi_state}（已启用 {snapshot.get('checked_acpi_count', 0)} 个补丁）",
                f"• Kext 驱动数量：已启用 {snapshot.get('checked_kext_count', 0)} 个",
                f"• 是否需要 OCLP：{oclp_text}",
                f"• 输出目录：{output_dir}",
            ]
        else:
            acpi_state = "Loaded" if snapshot.get("acpi_loaded") else "Not loaded (DSDT patches skipped)"
            oclp_text = "Yes (OCLP root patches required)" if snapshot.get("needs_oclp") else "No (Native)"
            audio_line = f"Layout ID {audio_id}" if audio_id is not None else "Auto / N/A"
            lines = [
                f"• Motherboard / CPU: {mb}  |  {cpu}",
                f"• Target macOS: {macos_name} (Darwin {snapshot.get('macos_version')})",
                f"• SMBIOS: {smbios}  |  Audio: {audio_line}",
                f"• ACPI Tables: {acpi_state} ({snapshot.get('checked_acpi_count', 0)} patches enabled)",
                f"• Kexts Enabled: {snapshot.get('checked_kext_count', 0)}",
                f"• OCLP Required: {oclp_text}",
                f"• Output Folder: {output_dir}",
            ]
        self.summary_label.setText("\n".join(lines))

    def on_build_progress(
        self, title: str, steps: List[str], current_index: int, done: bool
    ) -> None:
        self._last_build_progress = (title, list(steps), current_index, done)
        self._render_build_progress(title, steps, current_index, done)

    def _render_build_progress(
        self, title: str, steps: List[str], current_index: int, done: bool
    ) -> None:
        total = max(len(steps), 1)
        zh = self.tr_mgr.is_zh
        if done:
            self.step_bar.setValue(100)
            self.step_label.setText("✓ OpenCore EFI 构建完成！" if zh else "✓ OpenCore EFI build complete!")
        else:
            pct = int((current_index / total) * 100)
            self.step_bar.setValue(max(pct, 10))
            if 0 <= current_index < len(steps):
                step_txt = self.tr_mgr.build_step(steps[current_index])
                self.step_label.setText(
                    f"步骤 {current_index + 1}/{total}：{step_txt}..."
                    if zh
                    else f"Step {current_index + 1}/{total}: {step_txt}..."
                )

    def on_download_progress(
        self, percent: int, speed: str, downloaded_mb: float, total_mb: float
    ) -> None:
        self._last_download_progress = (percent, speed, downloaded_mb, total_mb)
        self._render_download_progress(percent, speed, downloaded_mb, total_mb)

    def _render_download_progress(
        self, percent: int, speed: str, downloaded_mb: float, total_mb: float
    ) -> None:
        zh = self.tr_mgr.is_zh
        if percent >= 0:
            self.download_bar.setValue(min(percent, 100))
            if total_mb > 0:
                self.download_label.setText(
                    f"下载进度：{percent}%  ({downloaded_mb:.1f} / {total_mb:.1f} MB)  速度：{speed}"
                    if zh
                    else f"Downloading: {percent}%  ({downloaded_mb:.1f} / {total_mb:.1f} MB)  Speed: {speed}"
                )
            else:
                self.download_label.setText(
                    f"已下载：{downloaded_mb:.1f} MB  速度：{speed}"
                    if zh
                    else f"Downloaded: {downloaded_mb:.1f} MB  Speed: {speed}"
                )
        else:
            self.download_label.setText(
                f"正在下载：{downloaded_mb:.1f} MB  速度：{speed}"
                if zh
                else f"Downloading: {downloaded_mb:.1f} MB  Speed: {speed}"
            )

    def show_build_result(self, result: Dict[str, Any]) -> None:
        self._last_result = result
        self._last_result_dir = result.get("result_dir", "")
        self.open_btn.setEnabled(bool(self._last_result_dir))
        zh = self.tr_mgr.is_zh
        self.step_bar.setValue(100)
        validation = result.get("validation") or {}
        if validation.get("passed") is False:
            self.step_label.setText(
                f"ocvalidate 校验失败，未覆盖原 EFI。诊断目录：{self._last_result_dir}"
                if zh else f"ocvalidate failed. Original EFI unchanged. Diagnostics: {self._last_result_dir}"
            )
            self.checklist_card.hide()
            self._render_validation(validation)
            return
        self.step_label.setText(
            f"✓ 构建完成，已保存到：{self._last_result_dir}"
            if zh
            else f"✓ Build complete: {self._last_result_dir}"
        )

        bios_reqs = result.get("bios_requirements") or []
        lines: List[str] = []
        if bios_reqs:
            lines.append("1. BIOS / UEFI 必改设置：" if zh else "1. Required BIOS / UEFI Settings:")
            for req in bios_reqs:
                lines.append(f"   • {self.tr_mgr.bios_req(req)}")
            lines.append("")

        if zh:
            lines.extend(
                [
                    "2. USB 端口定制提醒：",
                    "   • 建议使用 USBToolBox 定制本机 USB 端口并生成 UTBMap.kext。",
                    "   • 将 UTBMap.kext 放入 EFI/OC/Kexts，删除默认的 UTBDefault.kext，并用 OCAT 或 ProperTree 做一次 Snapshot 保存。",
                ]
            )
        else:
            lines.extend(
                [
                    "2. USB Port Mapping:",
                    "   • Map USB ports using USBToolBox to generate UTBMap.kext.",
                    "   • Place UTBMap.kext into EFI/OC/Kexts, remove UTBDefault.kext, and run OC Snapshot in ProperTree/OCAT.",
                ]
            )

        notices = result.get("notices") or []
        if notices:
            lines.append("")
            lines.append("3. 硬件与驱动特别提醒：" if zh else "3. Hardware & Driver Notices:")
            for n in notices:
                lines.append(f"   • {n}")

        self.checklist_body.setText("\n".join(lines))
        self.checklist_card.show()
        self._render_validation(result.get("validation"))

    def _clear_validation(self) -> None:
        self.validation_title.setText("")
        self.validation_title.setTextColor(QColor(0, 0, 0), QColor(255, 255, 255))
        self.validation_hint.setText("")
        self.validation_hint.hide()
        self.validation_output.clear()
        self.validation_output.hide()
        self.validation_card.hide()

    def _render_validation(self, validation: Optional[Dict[str, Any]]) -> None:
        if not validation:
            self._clear_validation()
            return

        t = self.tr_mgr.t
        output = str(validation.get("output") or "").strip()
        exit_code = validation.get("exit_code")
        code_text = "-" if exit_code is None else str(exit_code)
        show_output = False

        if not validation.get("available"):
            self.validation_title.setText(t("build.validation_unavailable"))
            self.validation_title.setTextColor(QColor("#6b7280"), QColor("#9ca3af"))
        elif validation.get("passed") is True:
            self.validation_title.setText(t("build.validation_passed"))
            self.validation_title.setTextColor(QColor("#16a34a"), QColor("#4ade80"))
        elif validation.get("passed") is False:
            try:
                count = int(validation.get("issue_count") or 0)
            except (TypeError, ValueError):
                count = 0
            if count > 0:
                self.validation_title.setText(t("build.validation_failed", count=count))
            else:
                self.validation_title.setText(t("build.validation_failed_nocount", code=code_text))
            self.validation_title.setTextColor(QColor("#ea580c"), QColor("#fb923c"))
            show_output = True
        else:
            # Tool exists but produced no verdict (timed out / failed to start / crashed)
            if validation.get("timed_out"):
                self.validation_title.setText("ocvalidate 校验超时" if self.tr_mgr.is_zh else "ocvalidate timed out")
            else:
                self.validation_title.setText(t("build.val_inconclusive", code=code_text))
            self.validation_title.setTextColor(QColor("#ea580c"), QColor("#fb923c"))
            show_output = True

        if show_output:
            self.validation_hint.setText(t("build.validation_detail_hint"))
            self.validation_output.setPlainText(output or t("build.validation_no_output"))
            self.validation_hint.show()
            self.validation_output.show()
        else:
            self.validation_hint.hide()
            self.validation_output.clear()
            self.validation_output.hide()
        self.validation_card.show()
