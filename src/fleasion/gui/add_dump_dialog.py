"""The window that adds a custom game dump to the PreJsons browser."""

from __future__ import annotations

import contextlib
import threading
from typing import TYPE_CHECKING, override

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from fleasion.localization import tr
from fleasion.prejsons.custom_dumps import CustomGame, import_dump, read_dump
from fleasion.utils.qt.jobs import Jobs

from .file_drop import FileDropLineEdit

if TYPE_CHECKING:
    from collections.abc import Callable

_EXAMPLE = """\
{
  "name": "My Game",
  "placeId": 12345,
  "credit": "YourName",
  "github": "https://raw.githubusercontent.com/.../assets.json",
  "replacement": "https://raw.githubusercontent.com/.../replacements.json"
}"""


class AddDumpDialog(QDialog):
    """Asks for a game's details, or a dump of games, and imports it in the background."""

    imported = Signal(object)
    """Emitted as the window closes on success, with the imported `CustomGame` list."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr('ui.gui.prejsons_dialog.import_custom_game_dump'))
        self.setMinimumWidth(520)

        self._jobs = Jobs(self)
        self._stopped = threading.Event()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._shut_down)

        self._setup_ui()

    # Layout

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(12, 12, 12, 12)

        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.expected_json_format')))
        example = QTextEdit()
        example.setReadOnly(True)
        example.setMaximumHeight(110)
        example.setStyleSheet("font-family: 'Courier New', monospace; font-size: 9pt;")
        example.setPlainText(_EXAMPLE)
        layout.addWidget(example)
        layout.addWidget(self._separator())

        # The fields, disabled together while importing
        self._fields = QWidget()
        fields = QVBoxLayout(self._fields)
        fields.setSpacing(6)
        fields.setContentsMargins(0, 0, 0, 0)
        self._add_form(fields)
        fields.addWidget(self._separator())
        self._add_import(fields)
        layout.addWidget(self._fields)

        self.import_btn = QPushButton(tr('ui.gui.prejsons_dialog.import'))
        self.import_btn.setDefault(True)
        self.import_btn.clicked.connect(self._import)
        cancel_btn = QPushButton(tr('ui.gui.prejsons_dialog.cancel'))
        cancel_btn.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.import_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

    def _add_form(self, layout: QVBoxLayout) -> None:
        """Add the fields that describe one game."""
        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.fill_in_manually')))

        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.name')))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr('ui.gui.prejsons_dialog.my_game'))
        layout.addWidget(self.name_edit)

        layout.addWidget(
            QLabel(tr('ui.gui.prejsons_dialog.place_id_optional_fetches_real_name_thumbnail'))
        )
        self.place_id_edit = QLineEdit()
        self.place_id_edit.setPlaceholderText(tr('ui.gui.prejsons_dialog.12345'))
        layout.addWidget(self.place_id_edit)

        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.assets_url_github')))
        self.assets_edit = FileDropLineEdit()
        self.assets_edit.setPlaceholderText(
            tr('ui.gui.prejsons_dialog.https_raw_githubusercontent_com_assets_json')
        )
        layout.addLayout(
            self._browse_row(self.assets_edit, tr('ui.gui.prejsons_dialog.select_assets_json'))
        )

        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.replacements_url_replacement')))
        self.replacements_edit = FileDropLineEdit()
        self.replacements_edit.setPlaceholderText(
            tr('ui.gui.prejsons_dialog.https_raw_githubusercontent_com_replacements_json')
        )
        layout.addLayout(
            self._browse_row(
                self.replacements_edit, tr('ui.gui.prejsons_dialog.select_replacements_json')
            )
        )

        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.credit_optional')))
        self.credit_edit = QLineEdit()
        self.credit_edit.setPlaceholderText(tr('ui.gui.prejsons_dialog.your_name'))
        layout.addWidget(self.credit_edit)

    def _add_import(self, layout: QVBoxLayout) -> None:
        """Add the field for a dump in a file or at a URL."""
        layout.addWidget(QLabel(tr('ui.gui.prejsons_dialog.or_import_from_url_file')))
        self.location_edit = FileDropLineEdit()
        self.location_edit.setPlaceholderText(
            tr('ui.gui.prejsons_dialog.https_raw_githubusercontent_com_dump_json')
        )
        layout.addWidget(self.location_edit)

        file_btn = QPushButton(tr('ui.gui.prejsons_dialog.import_from_file'))
        file_btn.clicked.connect(
            lambda: self._browse(self.location_edit, tr('ui.gui.prejsons_dialog.select_json_dump'))
        )
        layout.addWidget(file_btn)

    @staticmethod
    def _separator() -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        return line

    def _browse_row(self, edit: QLineEdit, title: str) -> QHBoxLayout:
        """A field with a button that fills it with a file the user picks."""
        button = QPushButton(tr('ui.gui.prejsons_dialog.browse'))
        button.setMinimumWidth(max(80, button.sizeHint().width()))
        button.clicked.connect(lambda: self._browse(edit, title))
        row = QHBoxLayout()
        row.addWidget(edit)
        row.addWidget(button)
        return row

    def _browse(self, edit: QLineEdit, title: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, title, '', tr('ui.gui.prejsons_dialog.json_files_json_all_files')
        )
        if path:
            edit.setText(path)

    # Importing

    def _form_dump(self) -> dict[str, object] | None:
        """The game the form describes, or None if it is left empty."""
        name = self.name_edit.text().strip()
        place_id = self.place_id_edit.text().strip()
        if not name and not place_id:
            return None
        dump: dict[str, object] = {'name': name or f'Place {place_id}'}
        with contextlib.suppress(ValueError):
            dump['placeId'] = int(place_id)
        for key, edit in (
            ('github', self.assets_edit),
            ('replacement', self.replacements_edit),
            ('credit', self.credit_edit),
        ):
            if text := edit.text().strip():
                dump[key] = text
        return dump

    def _import(self) -> None:
        """Import what the form describes, or else the dump at the location."""
        dump = self._form_dump()
        location = self.location_edit.text().strip()
        if dump is None and not location:
            self._on_failed(tr('ui.gui.prejsons_dialog.fill_in_the_name_field_or_provide'))
            return

        stopped: Callable[[], bool] = self._stopped.is_set
        self._set_importing(importing=True)
        self._jobs.run(
            lambda: import_dump(read_dump(location) if dump is None else dump, stopped=stopped),
            self._on_imported,
            self._on_failed,
        )

    def _set_importing(self, *, importing: bool) -> None:
        self._fields.setEnabled(not importing)
        self.import_btn.setEnabled(not importing)
        self.import_btn.setText(
            tr('ui.gui.prejsons_dialog.loading')
            if importing
            else tr('ui.gui.prejsons_dialog.import')
        )

    def _on_imported(self, games: list[CustomGame]) -> None:
        self.imported.emit(games)
        self.accept()

    def _on_failed(self, error: str) -> None:
        self._set_importing(importing=False)
        QMessageBox.warning(self, tr('ui.gui.prejsons_dialog.import_failed'), error)

    @override
    def done(self, arg__1: int) -> None:
        """Give up on an import still running as the window closes."""
        self._stopped.set()
        self._jobs.advance()
        super().done(arg__1)

    def _shut_down(self) -> None:
        """Wait for a running import before the application goes away."""
        self._stopped.set()
        self._jobs.wait()
