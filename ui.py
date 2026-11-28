"""Qt user interface for the HTML -> Markdown desktop converter.

The window is intentionally thin: it collects paths from drag-and-drop or a
file dialog, hands them to :class:`worker.ConversionWorker` running in a
``QThread`` and renders the signals that come back.

Only :mod:`converter` is used for the actual conversion work, so the GUI can
be replaced without touching the pipeline.
"""

from __future__ import annotations

import html
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QThread, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFontDatabase,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from converter import ConversionOptions, discover_html_files
from worker import LOG_ERROR, LOG_INFO, LOG_OK, LOG_SKIP, LOG_WARN, ConversionWorker

__all__ = ["DropZone", "MainWindow", "build_stylesheet"]

APP_NAME: Final[str] = "HTML to Markdown"
APP_ORGANISATION: Final[str] = "HTML2MD"

#: Number of log characters retained before the oldest lines are trimmed.
_MAX_LOG_BLOCKS: Final[int] = 20_000

_STYLESHEET: Final[str] = """
QWidget {
    background: #f7f8fa;
    color: #1f2430;
    font-size: 14px;
}
QMainWindow, QWidget#central {
    background: #f7f8fa;
}
QLabel#title {
    font-size: 26px;
    font-weight: 700;
    color: #141a24;
}
QLabel#subtitle {
    font-size: 14px;
    color: #5a6474;
}
QFrame#dropZone {
    background: #ffffff;
    border: 2px dashed #b8c2d4;
    border-radius: 16px;
}
QFrame#dropZone[dragActive="true"] {
    background: #eef5ff;
    border: 2px dashed #2f6fdd;
}
QLabel#dropTitle {
    font-size: 20px;
    font-weight: 600;
    color: #223048;
    background: transparent;
}
QLabel#dropHint {
    font-size: 13px;
    color: #6a7486;
    background: transparent;
}
QLabel#dropGlyph {
    font-size: 40px;
    background: transparent;
}
QGroupBox {
    background: #ffffff;
    border: 1px solid #e1e6ef;
    border-radius: 12px;
    margin-top: 14px;
    padding: 12px 14px 14px 14px;
    font-weight: 600;
    color: #333c4d;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    background: #ffffff;
}
QCheckBox {
    background: transparent;
    font-weight: 400;
    padding: 5px 2px 5px 27px;
    spacing: 0;
}
QCheckBox::indicator {
    width: 0px;
    height: 0px;
}
QCheckBox:hover {
    color: #1747a8;
}
QCheckBox:disabled {
    color: #98a2b3;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #ccd4e2;
    border-radius: 8px;
    padding: 8px 16px;
    font-weight: 500;
}
QPushButton:hover {
    background: #f0f4fc;
    border-color: #9db4dd;
}
QPushButton:pressed {
    background: #e3eaf7;
}
QPushButton:disabled {
    color: #98a2b3;
    border-color: #e3e7ef;
    background: #f3f5f9;
}
QPushButton#primary {
    background: #2f6fdd;
    border: 1px solid #2f6fdd;
    color: #ffffff;
    font-weight: 600;
    padding: 9px 20px;
}
QPushButton#primary:hover {
    background: #2459bd;
    border-color: #2459bd;
}
QPushButton#primary:disabled {
    background: #a9c0ec;
    border-color: #a9c0ec;
    color: #f2f6ff;
}
QPushButton#danger {
    color: #b42318;
    border-color: #e6b6b1;
}
QPushButton#danger:hover {
    background: #fdf1f0;
}
QProgressBar {
    background: #eaeef5;
    border: none;
    border-radius: 6px;
    height: 12px;
    text-align: center;
    font-size: 11px;
    font-weight: 600;
    color: #4a5568;
}
QProgressBar::chunk {
    background: #2f6fdd;
    border-radius: 6px;
}
QPlainTextEdit#log {
    background: #ffffff;
    border: 1px solid #e1e6ef;
    border-radius: 10px;
    padding: 8px;
    selection-background-color: #cfe0ff;
}
QLabel#status {
    color: #5a6474;
}
"""


def build_stylesheet() -> str:
    """Return the application style sheet (exposed for tests/screenshots)."""

    return _STYLESHEET


class CheckBox(QCheckBox):
    """Checkbox with a crisp, custom-painted indicator.

    Qt style sheets cannot render scalable indicators without shipping image
    assets, so the box and the tick are painted directly. The whole row is
    clickable, which makes the option list easier to hit.
    """

    INDICATOR_SIZE: Final[int] = 18

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(28)

    def _indicator_rect(self) -> QRectF:
        size = self.INDICATOR_SIZE
        top = (self.height() - size) / 2
        return QRectF(2.0, top, size, size)

    def hitButton(self, pos) -> bool:  # noqa: ANN001, N802 - Qt API
        """Treat the full row (indicator included) as the click target."""

        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:  # noqa: ANN001, N802 - Qt API
        super().paintEvent(event)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self._indicator_rect()
        enabled = self.isEnabled()
        hovered = self.underMouse()

        if self.isChecked():
            fill = QColor("#2f6fdd") if enabled else QColor("#c3cede")
            if enabled and hovered:
                fill = QColor("#2459bd")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 5.0, 5.0)

            pen = QPen(
                QColor("#ffffff") if enabled else QColor("#f2f6ff"),
                2.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            tick = QPainterPath(QPointF(rect.left() + 4.4, rect.top() + 9.2))
            tick.lineTo(rect.left() + 7.4, rect.top() + 12.3)
            tick.lineTo(rect.left() + 13.4, rect.top() + 5.6)
            painter.drawPath(tick)
        else:
            border = QColor("#9aa7bb") if enabled else QColor("#d3dae5")
            if enabled and hovered:
                border = QColor("#2f6fdd")
            painter.setPen(QPen(border, 1.6))
            painter.setBrush(QColor("#ffffff") if enabled else QColor("#f3f5f9"))
            painter.drawRoundedRect(rect, 5.0, 5.0)

        painter.end()


class DropZone(QFrame):
    """Large dashed area that accepts files and folders via drag-and-drop.

    Emits :attr:`pathsDropped` with local file-system paths, and
    :attr:`browseRequested` when clicked or activated with Enter/Space.
    """

    pathsDropped = Signal(list)
    browseRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Drop zone")
        self.setAccessibleDescription(
            "Drag HTML files or folders here, or press Enter to browse."
        )

        glyph = QLabel("⇩")
        glyph.setObjectName("dropGlyph")
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("Drop HTML files or folders here")
        title.setObjectName("dropTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        hint = QLabel(
            "Each .md file is saved right next to its .html source —\n"
            "drop a folder to convert every page inside it."
        )
        hint.setObjectName("dropHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(8)
        layout.addStretch(1)
        layout.addWidget(glyph)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addStretch(1)

        self._set_drag_active(False)

    # -- appearance --------------------------------------------------------

    def _set_drag_active(self, active: bool) -> None:
        """Toggle the highlight style used during a drag operation."""

        self.setProperty("dragActive", "true" if active else "false")
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def _urls_to_paths(self, mime) -> list[str]:
        """Return local paths contained in *mime*, if any."""

        if mime is None or not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            if url.isLocalFile():
                paths.append(url.toLocalFile())
        return paths

    # -- events ------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 (Qt API)
        if self._urls_to_paths(event.mimeData()):
            event.acceptProposedAction()
            self._set_drag_active(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: ANN001, N802 - Qt API
        if self._urls_to_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802 - Qt API
        self._set_drag_active(False)
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 - Qt API
        paths = self._urls_to_paths(event.mimeData())
        self._set_drag_active(False)
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.pathsDropped.emit(paths)

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001, N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.browseRequested.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: ANN001, N802 - Qt API
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.browseRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class MainWindow(QMainWindow):
    """Application window: drop zone, options, progress and activity log."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(760, 620)
        self.resize(940, 780)

        self._thread: QThread | None = None
        self._worker: ConversionWorker | None = None
        self._settings = QSettings(APP_ORGANISATION, "HTML2MD")

        self._build_ui()
        self._restore_settings()
        self.setStyleSheet(build_stylesheet())

    # -- construction ------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)

        title = QLabel(APP_NAME)
        title.setObjectName("title")
        subtitle = QLabel(
            "Clean, local conversion with nothing uploaded anywhere. "
            "Markdown and extracted images land beside each source file."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)

        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(title)
        header.addWidget(subtitle)

        self.drop_zone = DropZone()
        self.drop_zone.pathsDropped.connect(self._on_paths_received)
        self.drop_zone.browseRequested.connect(self.browse_files)

        options_box = QGroupBox("Conversion options")
        self.extract_images_check = self._make_checkbox(
            "Extract Base64 images to _assets folder", checked=True
        )
        self.overwrite_check = self._make_checkbox(
            "Overwrite existing .md files", checked=False
        )
        self.frontmatter_check = self._make_checkbox(
            "Add YAML frontmatter from <title> / <meta>", checked=False
        )
        self.raw_tables_check = self._make_checkbox(
            "Preserve complex tables as raw HTML", checked=True
        )

        options_layout = QGridLayout(options_box)
        options_layout.setContentsMargins(14, 24, 14, 10)
        options_layout.setHorizontalSpacing(24)
        options_layout.setVerticalSpacing(2)
        options_layout.addWidget(self.extract_images_check, 0, 0)
        options_layout.addWidget(self.overwrite_check, 0, 1)
        options_layout.addWidget(self.frontmatter_check, 1, 0)
        options_layout.addWidget(self.raw_tables_check, 1, 1)
        options_layout.setColumnStretch(0, 1)
        options_layout.setColumnStretch(1, 1)

        self.browse_button = QPushButton("Browse Files…")
        self.browse_button.setToolTip("Select one or more .html/.htm files")
        self.browse_button.clicked.connect(self.browse_files)

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("danger")
        self.cancel_button.clicked.connect(self._cancel_conversion)
        self.cancel_button.setEnabled(False)

        self.clear_button = QPushButton("Clear Log")
        self.clear_button.clicked.connect(self.clear_log)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addWidget(self.browse_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch(1)
        buttons.addWidget(self.clear_button)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Idle")
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setMinimumHeight(18)

        self.status_label = QLabel("Ready — drop some HTML files to get started.")
        self.status_label.setObjectName("status")

        log_group = QGroupBox("Activity log")
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setUndoRedoEnabled(False)
        self.log_view.setMaximumBlockCount(_MAX_LOG_BLOCKS)
        self.log_view.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.log_view.setPlaceholderText("Conversion results appear here.")
        log_layout = QVBoxLayout(log_group)
        log_layout.setContentsMargins(12, 22, 12, 12)
        log_layout.addWidget(self.log_view)

        layout = QVBoxLayout(central)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        layout.addLayout(header)
        layout.addWidget(self.drop_zone, 3)
        layout.addWidget(options_box, 0)
        layout.addLayout(buttons)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)
        layout.addWidget(log_group, 4)

    @staticmethod
    def _make_checkbox(text: str, *, checked: bool) -> CheckBox:
        box = CheckBox(text)
        box.setChecked(checked)
        return box

    # -- settings ----------------------------------------------------------

    def _restore_settings(self) -> None:
        """Restore checkbox state and window geometry from the last session."""

        self.extract_images_check.setChecked(
            self._settings.value("options/extract_images", True, type=bool)
        )
        self.overwrite_check.setChecked(
            self._settings.value("options/overwrite", False, type=bool)
        )
        self.frontmatter_check.setChecked(
            self._settings.value("options/frontmatter", False, type=bool)
        )
        self.raw_tables_check.setChecked(
            self._settings.value("options/raw_tables", True, type=bool)
        )

        geometry = self._settings.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

    def _save_settings(self) -> None:
        self._settings.setValue(
            "options/extract_images", self.extract_images_check.isChecked()
        )
        self._settings.setValue("options/overwrite", self.overwrite_check.isChecked())
        self._settings.setValue(
            "options/frontmatter", self.frontmatter_check.isChecked()
        )
        self._settings.setValue("options/raw_tables", self.raw_tables_check.isChecked())
        self._settings.setValue("window/geometry", self.saveGeometry())

    def _current_options(self) -> ConversionOptions:
        return ConversionOptions(
            extract_base64_images=self.extract_images_check.isChecked(),
            overwrite_existing=self.overwrite_check.isChecked(),
            add_frontmatter=self.frontmatter_check.isChecked(),
            preserve_complex_tables=self.raw_tables_check.isChecked(),
        )

    # -- public actions ----------------------------------------------------

    def browse_files(self) -> None:
        """Ask the user for HTML files, then start converting them."""

        if self._busy():
            return

        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select HTML files",
            str(Path.home()),
            "HTML files (*.html *.htm);;All files (*)",
        )
        if files:
            self._on_paths_received(files)

    def clear_log(self) -> None:
        """Empty the activity log."""

        self.log_view.clear()

    # -- batch lifecycle ---------------------------------------------------

    def _busy(self) -> bool:
        return self._thread is not None

    def _on_paths_received(self, paths: Iterable[str]) -> None:
        """Entry point for dropped/browsed paths."""

        self._start_batch(list(paths))

    def _start_batch(self, paths: Iterable[str]) -> None:
        if self._busy():
            self._append_log(
                f"{LOG_SKIP} A batch is already running — wait for it to finish."
            )
            return

        selection = [Path(path).expanduser() for path in paths]
        discovery = discover_html_files(selection)

        for ignored in discovery.ignored:
            reason = "unsupported file type" if ignored.exists() else "path not found"
            self._append_log(f"{LOG_SKIP} {ignored} ({reason})")

        # Folders that contain no pages are worth calling out explicitly.
        discovered = set(discovery.sources)
        for folder in selection:
            if folder.is_dir() and not any(
                folder in source.parents for source in discovered
            ):
                self._append_log(f"{LOG_SKIP} {folder} (no .html/.htm files inside)")

        if not discovery.sources:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat("Idle")
            self.status_label.setText("Nothing to convert.")
            self._append_log(f"{LOG_WARN} No .html/.htm files found in the selection.")
            return

        options = self._current_options()
        self._set_busy(True)
        self.progress_bar.setRange(0, len(discovery.sources))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%v / %m files (%p%)")
        self.status_label.setText(f"Converting {len(discovery.sources)} file(s)…")
        self._append_log(
            f"{LOG_INFO} Starting batch: {len(discovery.sources)} file(s); "
            f"overwrite={'on' if options.overwrite_existing else 'off'}, "
            f"base64 images={'on' if options.extract_base64_images else 'off'}, "
            f"frontmatter={'on' if options.add_frontmatter else 'off'}, "
            f"raw tables={'on' if options.preserve_complex_tables else 'off'}."
        )

        thread = QThread(self)
        worker = ConversionWorker(discovery.sources, options)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.log_message.connect(self._append_log)
        worker.finished.connect(self._on_worker_finished)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_thread_finished)

        self._thread = thread
        self._worker = worker
        thread.start()

    def _cancel_conversion(self) -> None:
        if self._worker is not None:
            self._worker.request_cancel()
            self.cancel_button.setEnabled(False)
            self.status_label.setText("Cancelling after the current file…")
            self._append_log(f"{LOG_INFO} Cancel requested.")

    def _on_progress(self, completed: int, total: int) -> None:
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(completed)
            self.status_label.setText(f"Converting… {completed}/{total}")

    def _on_worker_finished(self, converted: int, failed: int) -> None:
        if self._worker is not None and self._worker.cancelled:
            self.progress_bar.setFormat("Cancelled (%v / %m)")
            self.status_label.setText(
                f"Cancelled — {converted} converted, {failed} failed."
            )
        else:
            self.progress_bar.setFormat("Done (%v / %m)")
            self.status_label.setText(
                f"Finished — {converted} converted, {failed} failed."
            )
        self.cancel_button.setEnabled(False)

    def _on_thread_finished(self) -> None:
        # The worker and thread delete themselves; drop our references so a new
        # batch can start and closing the window is safe.
        self._worker = None
        self._thread = None
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        for widget in (
            self.drop_zone,
            self.browse_button,
            self.extract_images_check,
            self.overwrite_check,
            self.frontmatter_check,
            self.raw_tables_check,
        ):
            widget.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        if busy:
            self.status_label.setText("Converting…")

    # -- logging -----------------------------------------------------------

    def _append_log(self, message: str) -> None:
        """Append a coloured, prefixed log line."""

        colour = "#1f2430"
        if message.startswith(LOG_OK):
            colour = "#1a7f43"
        elif message.startswith(LOG_SKIP):
            colour = "#8a6d1f"
        elif message.startswith(LOG_ERROR):
            colour = "#b42318"
        elif message.startswith(LOG_WARN):
            colour = "#a15c00"
        elif message.startswith(LOG_INFO):
            colour = "#1d4ed8"

        escaped = html.escape(message).replace("  ", "&nbsp;&nbsp;")
        self.log_view.appendHtml(
            f'<span style="color:{colour}; white-space:pre;">{escaped}</span>'
        )
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    # -- shutdown ----------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        """Stop a running batch cleanly, then persist settings."""

        if self._busy() and self._worker is not None:
            self._worker.request_cancel()
            thread = self._thread
            if thread is not None and not thread.wait(3000):
                QMessageBox.warning(
                    self,
                    "Conversion in progress",
                    "A conversion is still finishing.\n"
                    "Please wait a moment and close the window again.",
                )
                event.ignore()
                return

        self._save_settings()
        event.accept()


def run() -> int:
    """Create the QApplication and show the main window."""

    app = QApplication.instance() or QApplication([])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_ORGANISATION)
    app.setApplicationDisplayName(APP_NAME)

    window = MainWindow()
    window.show()
    return app.exec()
