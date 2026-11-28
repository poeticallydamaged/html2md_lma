"""Background batch conversion worker for the Qt GUI.

All file I/O and conversion happens inside :meth:`ConversionWorker.run`, which
is invoked in a dedicated :class:`QThread`. The worker communicates with the UI
exclusively through Qt signals so the main thread never blocks.

For tests and non-Qt callers, :meth:`ConversionWorker.run` also returns a
:class:`BatchSummary` that is stored on :attr:`ConversionWorker.summary`, so a
batch's outcome can be asserted without connecting to every signal.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from PySide6.QtCore import QObject, Signal, Slot

from converter import (
    ConversionError,
    ConversionOptions,
    ConversionResult,
    convert_html_file,
)

__all__ = [
    "LOG_ERROR",
    "LOG_INFO",
    "LOG_OK",
    "LOG_SKIP",
    "LOG_WARN",
    "BatchSummary",
    "ConversionWorker",
]

#: Log line prefixes, shared with the UI for colouring.
LOG_OK: Final[str] = "[OK]"
LOG_SKIP: Final[str] = "[SKIP]"
LOG_ERROR: Final[str] = "[ERR]"
LOG_WARN: Final[str] = "[WARN]"
LOG_INFO: Final[str] = "[INFO]"


@dataclass(frozen=True)
class BatchSummary:
    """Aggregate outcome of a batch run.

    ``results`` and ``failures`` hold per-file detail so callers can assert on
    exactly what happened without scraping log strings.
    """

    total: int
    converted: int = 0
    failed: int = 0
    images: int = 0
    elapsed_seconds: float = 0.0
    cancelled: bool = False
    #: Number of files the worker actually attempted (``total`` minus those
    #: left untouched because the batch was cancelled).
    processed: int = 0
    results: tuple[ConversionResult, ...] = field(default_factory=tuple)
    failures: tuple[tuple[Path, str], ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def cancelled_early(self) -> bool:
        """Whether the batch stopped before every file was attempted."""

        return self.cancelled and self.processed < self.total


class ConversionWorker(QObject):
    """Convert a batch of HTML files without blocking the UI.

    Signals
    -------
    progress(completed, total)
        Emitted once with ``(0, total)`` and then after every file.
    log_message(message)
        Human-readable, prefixed log line for the activity log.
    finished(converted, failed)
        Emitted exactly once when the batch ends (also when cancelled).
    """

    progress = Signal(int, int)
    log_message = Signal(str)
    finished = Signal(int, int)

    def __init__(
        self,
        sources: Sequence[Path],
        options: ConversionOptions | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._sources: tuple[Path, ...] = tuple(sources)
        self._options = options or ConversionOptions()
        self._cancel_event = threading.Event()
        self._summary: BatchSummary | None = None

    # -- lifecycle ---------------------------------------------------------

    def request_cancel(self) -> None:
        """Ask the running batch to stop after the current file.

        Safe to call from the GUI thread; the worker checks the flag between
        files.
        """

        self._cancel_event.set()

    @property
    def cancelled(self) -> bool:
        """Whether cancellation has been requested."""

        return self._cancel_event.is_set()

    @property
    def summary(self) -> BatchSummary | None:
        """Outcome of the last :meth:`run`, or ``None`` before it finishes.

        This is the testable counterpart of the ``finished`` signal; the two
        always agree because both are produced from the same summary.
        """

        return self._summary

    # -- work --------------------------------------------------------------

    @Slot()
    def run(self) -> BatchSummary:
        """Convert every queued file, emitting progress and log signals."""

        total = len(self._sources)
        started = time.monotonic()

        self.progress.emit(0, total)
        if total == 0:
            self.log_message.emit(f"{LOG_INFO} No HTML files to convert.")
            summary = BatchSummary(total=0, elapsed_seconds=time.monotonic() - started)
            self._summary = summary
            self.finished.emit(0, 0)
            return summary

        self.log_message.emit(
            f"{LOG_INFO} Converting {total} file(s) "
            f"(overwrite={'on' if self._options.overwrite_existing else 'off'})..."
        )

        results: list[ConversionResult] = []
        failures: list[tuple[Path, str]] = []
        warnings: list[str] = []
        images = 0
        processed = 0

        for index, source in enumerate(self._sources, start=1):
            if self.cancelled:
                self.log_message.emit(f"{LOG_WARN} Cancelled by user.")
                break

            processed += 1
            try:
                result = convert_html_file(source, self._options)
            except ConversionError as exc:
                failures.append((source, str(exc)))
                self.log_message.emit(f"{LOG_ERROR} {source.name}: {exc}")
            except Exception as exc:  # pragma: no cover - defensive catch-all
                failures.append((source, repr(exc)))
                self.log_message.emit(
                    f"{LOG_ERROR} {source.name}: unexpected error: {exc!r}"
                )
            else:
                results.append(result)
                images += len(result.image_paths)
                self.log_message.emit(self._format_success(result))
                for warning in result.warnings:
                    warnings.append(f"{source.name}: {warning}")
                    self.log_message.emit(f"{LOG_WARN} {source.name}: {warning}")

            self.progress.emit(index, total)

        summary = BatchSummary(
            total=total,
            converted=len(results),
            failed=len(failures),
            images=images,
            elapsed_seconds=time.monotonic() - started,
            cancelled=self.cancelled,
            processed=processed,
            results=tuple(results),
            failures=tuple(failures),
            warnings=tuple(warnings),
        )
        self._summary = summary
        self.log_message.emit(f"{LOG_INFO} {self._format_summary(summary)}")
        self.finished.emit(summary.converted, summary.failed)
        return summary

    # -- formatting helpers ------------------------------------------------

    @staticmethod
    def _format_success(result: ConversionResult) -> str:
        """Build the ``[OK]`` line for one converted document."""

        details: list[str] = []
        if result.image_paths:
            noun = "image" if len(result.image_paths) == 1 else "images"
            details.append(f"{len(result.image_paths)} {noun}")
        if result.assets_replaced:
            details.append(
                f"{result.assets_replaced} image"
                f"{'' if result.assets_replaced == 1 else 's'} replaced"
            )
        if result.images_skipped:
            details.append(f"{result.images_skipped} image(s) skipped")
        if result.raw_tables_preserved:
            details.append(
                f"{result.raw_tables_preserved} raw table"
                f"{'' if result.raw_tables_preserved == 1 else 's'}"
            )

        suffix = f" ({', '.join(details)})" if details else ""
        return f"{LOG_OK} {result.source.name} -> {result.output_path}{suffix}"

    @staticmethod
    def _format_summary(summary: BatchSummary) -> str:
        """Build the closing ``[INFO]`` line for a batch."""

        parts = [
            f"{summary.converted} converted",
            f"{summary.failed} failed",
            f"{summary.elapsed_seconds:.1f}s",
        ]
        if summary.images:
            parts.insert(1, f"{summary.images} image(s) extracted")
        if summary.cancelled_early:
            parts.append(f"{summary.total - summary.processed} not attempted")

        heading = "Cancelled after" if summary.cancelled else "Finished:"
        return f"{heading} " + ", ".join(parts) + "."
