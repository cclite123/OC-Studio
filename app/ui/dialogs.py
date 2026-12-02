"""Interactive dialogs bridging upstream core prompts to Fluent UI."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QButtonGroup, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    RadioButton,
    SubtitleLabel,
)

from app.core_adapter import PromptRequest
from app.i18n import Translator


def _resolve_translator(translator: Optional[Translator]) -> Translator:
    """Fall back to Simplified Chinese when no translator is supplied (backward compatible)."""
    return translator if translator is not None else Translator("zh_CN")


def _translate_prompt_title(prompt: str, translator: Optional[Translator] = None) -> str:
    t = _resolve_translator(translator).t
    lower = prompt.lower()
    if "uefi" in lower:
        return t("prompt.title_uefi")
    if "gpu" in lower:
        return t("prompt.title_gpu")
    if "wi-fi" in lower or "wifi" in lower:
        return t("prompt.title_wifi")
    if "bluetooth" in lower:
        return t("prompt.title_bluetooth")
    if "force load" in lower:
        return t("prompt.title_force_load")
    return t("prompt.title_default")


class CorePromptDialog(MessageBoxBase):
    """Modal Fluent dialog for interactive decisions requested by OpCore-Simplify."""

    def __init__(
        self,
        req: PromptRequest,
        parent: Optional[QWidget] = None,
        translator: Optional[Translator] = None,
    ) -> None:
        super().__init__(parent)
        self.req = req
        self.tr_mgr = _resolve_translator(translator)
        self._selected_value = req.default_value

        self.titleLabel = SubtitleLabel(_translate_prompt_title(req.prompt, self.tr_mgr), self)
        self.viewLayout.addWidget(self.titleLabel)

        # Show concise upstream context
        context_text = "\n".join(req.context_lines[-16:]).strip()
        if context_text:
            self.contextBox = PlainTextEdit(self)
            self.contextBox.setReadOnly(True)
            self.contextBox.setPlainText(context_text)
            self.contextBox.setFixedHeight(170)
            self.viewLayout.addWidget(self.contextBox)

        self.promptLabel = BodyLabel(req.prompt, self)
        self.promptLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.promptLabel)

        self._radio_group = QButtonGroup(self)
        self._input_edit: Optional[LineEdit] = None

        if req.kind in ("yes_no", "choice") and req.options:
            opt_container = QWidget(self)
            opt_layout = QVBoxLayout(opt_container)
            opt_layout.setContentsMargins(0, 6, 0, 6)
            opt_layout.setSpacing(8)
            for idx, (val, label) in enumerate(req.options):
                rb = RadioButton(self._option_label(req.kind, val, label), opt_container)
                rb.setProperty("return_value", val)
                if val == req.default_value or (idx == 0 and not req.default_value):
                    rb.setChecked(True)
                    self._selected_value = val
                self._radio_group.addButton(rb)
                opt_layout.addWidget(rb)
            self.viewLayout.addWidget(opt_container)
        else:
            self._input_edit = LineEdit(self)
            self._input_edit.setText(req.default_value)
            self.viewLayout.addWidget(self._input_edit)

        self.yesButton.setText(self.tr_mgr.t("prompt.ok_btn"))
        self.cancelButton.setText(self.tr_mgr.t("prompt.default_btn"))
        self.widget.setMinimumWidth(520)

    def _option_label(self, kind: str, value: object, label: str) -> str:
        """Render core yes/no options in the current UI language."""
        if kind == "yes_no":
            key = str(value).strip().lower()
            if key in ("yes", "no"):
                return self.tr_mgr.t(f"prompt.option_{key}")
        return label

    def get_answer(self) -> str:
        if self._input_edit is not None:
            return self._input_edit.text().strip() or self.req.default_value
        checked = self._radio_group.checkedButton()
        if checked is not None:
            return str(checked.property("return_value"))
        return self._selected_value


class DetailErrorDialog(MessageBoxBase):
    """Readable error dialog with scrollable stack/log details."""

    def __init__(
        self,
        title: str,
        detail: str,
        parent: Optional[QWidget] = None,
        translator: Optional[Translator] = None,
    ) -> None:
        super().__init__(parent)
        self.tr_mgr = _resolve_translator(translator)
        self.titleLabel = SubtitleLabel(title, self)
        self.viewLayout.addWidget(self.titleLabel)

        self.detailBox = PlainTextEdit(self)
        self.detailBox.setReadOnly(True)
        self.detailBox.setPlainText(detail)
        self.detailBox.setFixedHeight(240)
        self.viewLayout.addWidget(self.detailBox)

        self.yesButton.setText(self.tr_mgr.t("error.ack_btn"))
        self.cancelButton.hide()
        self.widget.setMinimumWidth(540)
