"""Qt/GUI tests for the desktop app (``ui.py`` and ``worker.py``).

These run headlessly with the ``offscreen`` Qt platform plugin::

    QT_QPA_PLATFORM=offscreen python -m unittest -v test_ui.py

On Linux the Qt runtime libraries (``libGL``, ``libxkbcommon``...) must be
installed; see the README troubleshooting section.

If PySide6 is genuinely absent (``pip install -r requirements.txt`` not run, or
someone running only ``test_converter.py`` on a bare interpreter) the module
skips so the Qt-free suite stays usable. Set ``HTML2MD_REQUIRE_QT=1`` to turn
that skip into a failure — CI and ``make test-ui`` use it so a broken Qt
install can never masquerade as a green run.

The module deliberately does **not** define a custom ``QApplication``; a single
instance is created per test run and reused, which is what PySide6 expects.
"""

from __future__ import annotations

import base64
import contextlib
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:  # pragma: no cover - exercised by CI on every platform
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtTest import QSignalSpy
    from PySide6.QtWidgets import QApplication

    PYSIDE_AVAILABLE = True
except ImportError as exc:  # pragma: no cover - dependency missing/broken
    PYSIDE_AVAILABLE = False
    PYSIDE_ERROR = exc
else:
    PYSIDE_ERROR = None

# CI, `make test-ui` and the workflow set this so a missing or mislinked Qt
# cannot silently skip the whole suite and still look green.
REQUIRE_QT = os.environ.get("HTML2MD_REQUIRE_QT", "").strip().lower() in {
    "1",
    "true",
    "yes",
}

if REQUIRE_QT and not PYSIDE_AVAILABLE:
    raise ImportError(
        "HTML2MD_REQUIRE_QT is set but PySide6 could not be imported: "
        f"{PYSIDE_ERROR}. Install the runtime dependencies and the system Qt "
        "libraries (see the README troubleshooting section)."
    )


PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000a49444154789c6360000002000154a24f5f00000000"
    "49454e44ae426082"
)
PNG_B64 = base64.b64encode(PNG_1X1).decode("ascii")


def _app() -> QApplication:
    """Return the shared QApplication, creating it on first use."""

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def signal_rows(spy) -> list[list]:
    """Return every emitted signal as a list of arguments.

    ``QSignalSpy.at()`` only accepts non-negative indexes, so iterating is the
    safe way to inspect a spy in tests.
    """

    return [list(spy.at(index)) for index in range(spy.count())]


def finish_thread(window, timeout_ms: int = 20_000) -> bool:
    """Run an event loop until *window*'s batch thread finishes.

    ``window._thread`` is cleared when the thread's ``finished`` signal is
    handled, and the ``QThread`` deletes itself right after, so the signal must
    be connected *before* the loop runs; touching the object afterwards can
    raise ``RuntimeError`` on a deleted C++ object.
    """

    thread = window._thread
    if thread is None:  # finished before this helper was called
        return True
    finished: list[bool] = []

    def done(*_args) -> None:
        finished.append(True)

    with contextlib.suppress(RuntimeError):  # already deleted
        thread.finished.connect(done)
    wait_for_signal(thread.finished, timeout_ms)
    return bool(finished)


def wait_for_signal(signal, timeout_ms: int = 20_000) -> bool:
    """Run a real event loop until *signal* fires or the timeout expires.

    Deliberately **not** a ``processEvents()`` polling loop: pumping events in a
    tight loop while a worker thread touches Qt objects can deadlock inside
    shiboken's binding lock, which showed up as intermittent hangs in CI. A
    nested ``QEventLoop`` lets Qt deliver queued signals the way the real
    application does.
    """

    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    fired: list[bool] = []

    def done(*_args) -> None:
        fired.append(True)
        loop.quit()

    signal.connect(done)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(timeout_ms)
    loop.exec()
    timer.stop()
    with contextlib.suppress(RuntimeError, TypeError):  # already destroyed
        signal.disconnect(done)
    return bool(fired)


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 is not installed")
class WorkerTests(unittest.TestCase):
    """``ConversionWorker`` behaviour, driven directly (no thread needed)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _pages(self, count: int, name: str = "page") -> list[Path]:
        paths = []
        for index in range(count):
            path = self.dir / f"{name}{index:02d}.html"
            path.write_text(
                f"<html><head><title>P{index}</title></head>"
                f"<body><h1>P{index}</h1><p>body</p></body></html>",
                encoding="utf-8",
            )
            paths.append(path)
        return paths

    def test_progress_signal_reports_every_file(self) -> None:
        from worker import ConversionWorker

        sources = self._pages(4)
        worker = ConversionWorker(sources)
        progress_spy = QSignalSpy(worker.progress)
        log_spy = QSignalSpy(worker.log_message)
        finished_spy = QSignalSpy(worker.finished)

        summary = worker.run()

        self.assertEqual(
            progress_spy.count(), len(sources) + 1
        )  # initial (0, n) + per file
        self.assertEqual(list(progress_spy.at(0)), [0, 4])
        self.assertEqual(list(progress_spy.at(progress_spy.count() - 1)), [4, 4])
        self.assertEqual(finished_spy.count(), 1)
        self.assertEqual(list(finished_spy.at(0)), [4, 0])
        self.assertGreater(log_spy.count(), 0)

        self.assertIsNotNone(worker.summary)
        self.assertIs(worker.summary, summary)
        self.assertEqual(summary.total, 4)
        self.assertEqual(summary.converted, 4)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(summary.processed, 4)
        self.assertFalse(summary.cancelled)
        self.assertEqual(len(summary.results), 4)
        self.assertTrue(all(result.output_path.is_file() for result in summary.results))

    def test_zero_source_batch_is_a_clean_no_op(self) -> None:
        from worker import ConversionWorker

        worker = ConversionWorker([])
        progress_spy = QSignalSpy(worker.progress)
        finished_spy = QSignalSpy(worker.finished)
        log_spy = QSignalSpy(worker.log_message)

        summary = worker.run()

        self.assertEqual(progress_spy.count(), 1)
        self.assertEqual(list(progress_spy.at(0)), [0, 0])
        self.assertEqual(finished_spy.count(), 1)
        self.assertEqual(list(finished_spy.at(0)), [0, 0])
        self.assertEqual(log_spy.count(), 1)
        self.assertEqual(summary.total, 0)
        self.assertEqual(summary.converted, 0)
        self.assertEqual(summary.failed, 0)
        self.assertFalse(summary.cancelled_early)

    def test_failure_is_recorded_in_summary_without_stopping_the_batch(self) -> None:
        from worker import ConversionWorker

        good = self._pages(2, name="good")
        missing = self.dir / "missing.html"  # does not exist -> failure
        worker = ConversionWorker([*good, missing])
        log_spy = QSignalSpy(worker.log_message)

        summary = worker.run()

        self.assertEqual(summary.total, 3)
        self.assertEqual(summary.converted, 2)
        self.assertEqual(summary.failed, 1)
        self.assertEqual(len(summary.failures), 1)
        failed_path, message = summary.failures[0]
        self.assertEqual(failed_path, missing)
        self.assertIn("not found", message.lower() or "file not found")
        self.assertEqual(len(summary.results), 2)
        messages = [row[0] for row in signal_rows(log_spy)]
        self.assertTrue(any(line.startswith("[ERR]") for line in messages))
        self.assertTrue(any(line.startswith("[INFO] Finished:") for line in messages))

    def test_cancellation_stops_before_the_next_file(self) -> None:
        from worker import ConversionWorker

        sources = self._pages(6)
        worker = ConversionWorker(sources)

        def cancel_after_first(completed: int, _total: int) -> None:
            if completed == 1:
                worker.request_cancel()

        worker.progress.connect(cancel_after_first)
        summary = worker.run()

        self.assertTrue(worker.cancelled)
        self.assertTrue(summary.cancelled)
        self.assertEqual(summary.total, 6)
        self.assertEqual(summary.processed, 1)
        self.assertEqual(summary.converted, 1)
        self.assertTrue(summary.cancelled_early)

    def test_cancel_before_run_converts_nothing(self) -> None:
        from worker import ConversionWorker

        sources = self._pages(3)
        worker = ConversionWorker(sources)
        worker.request_cancel()

        summary = worker.run()

        self.assertEqual(summary.converted, 0)
        self.assertEqual(summary.processed, 0)
        self.assertTrue(summary.cancelled)
        self.assertFalse(any(path.with_suffix(".md").exists() for path in sources))

    def test_assets_and_warnings_are_surfaced_in_summary(self) -> None:
        from worker import ConversionWorker

        source = self.dir / "with-image.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{PNG_B64}" alt="dot">'
            '<img src="data:image/png;base64,!!!!" alt="broken"></body></html>',
            encoding="utf-8",
        )

        summary = ConversionWorker([source]).run()

        self.assertEqual(summary.converted, 1)
        self.assertEqual(summary.images, 1)
        self.assertEqual(len(summary.warnings), 1)
        self.assertIn("broken", summary.warnings[0])

    def test_summary_formatting_mentions_replaced_and_skipped(self) -> None:
        from converter import ConversionOptions
        from worker import ConversionWorker

        source = self.dir / "doc.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{PNG_B64}" alt="dot">'
            "</body></html>",
            encoding="utf-8",
        )
        options = ConversionOptions(overwrite_existing=True)
        ConversionWorker([source], options).run()  # first pass creates the asset
        summary = ConversionWorker([source], options).run()  # second pass replaces it

        line = ConversionWorker._format_success(summary.results[0])

        self.assertIn("replaced", line)
        self.assertTrue(line.startswith("[OK]"))


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 is not installed")
class WindowTests(unittest.TestCase):
    """``MainWindow`` behaviour that does not need a running batch."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

        # Every window gets its own INI file, so tests never read the
        # developer's real config and each test starts from the defaults.
        self._settings_file = self.dir / "config" / "test.conf"
        self._settings_file.parent.mkdir(parents=True, exist_ok=True)

    def _settings(self) -> QSettings:
        return QSettings(str(self._settings_file), QSettings.Format.IniFormat)

    def _window(self, settings: QSettings | None = None):
        from ui import MainWindow

        window = MainWindow(settings=settings or self._settings())
        window.show()
        self.addCleanup(window.deleteLater)
        return window

    def test_default_option_states_match_the_plan(self) -> None:
        window = self._window()

        self.assertTrue(window.extract_images_check.isChecked())
        self.assertFalse(window.overwrite_check.isChecked())
        self.assertFalse(window.frontmatter_check.isChecked())
        self.assertTrue(window.raw_tables_check.isChecked())

    def test_settings_are_restored(self) -> None:
        shared = self._settings()
        first = self._window(shared)
        first.extract_images_check.setChecked(False)
        first.overwrite_check.setChecked(True)
        first.frontmatter_check.setChecked(True)
        first.raw_tables_check.setChecked(False)
        first._save_settings()

        second = self._window(self._settings())

        self.assertFalse(second.extract_images_check.isChecked())
        self.assertTrue(second.overwrite_check.isChecked())
        self.assertTrue(second.frontmatter_check.isChecked())
        self.assertFalse(second.raw_tables_check.isChecked())
        options = second._current_options()
        self.assertFalse(options.extract_base64_images)
        self.assertTrue(options.overwrite_existing)
        self.assertTrue(options.add_frontmatter)
        self.assertFalse(options.preserve_complex_tables)

    def test_close_while_idle_saves_settings_and_accepts(self) -> None:
        window = self._window()
        event = QCloseEvent()

        window.closeEvent(event)

        self.assertTrue(event.isAccepted())
        self.assertTrue(window._closing_complete)
        self.assertFalse(window._close_pending)
        stored = self._settings()
        self.assertIsNotNone(stored.value("options/extract_images"))
        self.assertIsNotNone(stored.value("window/geometry"))

    def test_close_while_busy_defers_instead_of_blocking(self) -> None:
        window = self._window()

        class _FakeWorker:
            def __init__(self) -> None:
                self.cancelled = False

            def request_cancel(self) -> None:
                self.cancelled = True

        class _FakeThread:
            pass

        fake = _FakeWorker()
        window._worker = fake  # type: ignore[assignment]
        window._thread = _FakeThread()  # type: ignore[assignment]
        window._set_busy(True)

        event = QCloseEvent()
        window.closeEvent(event)

        self.assertFalse(event.isAccepted(), "close must be deferred, not accepted")
        self.assertTrue(window._close_pending)
        self.assertTrue(window._closing)
        self.assertTrue(fake.cancelled, "the batch must be cancelled")
        self.assertFalse(window.browse_button.isEnabled())
        self.assertFalse(window.browse_folder_button.isEnabled())
        self.assertIn("Finishing", window.status_label.text())
        self.assertFalse(window._closing_complete, "settings are saved on completion")

        # Simulate the thread finishing: the deferred close then completes.
        window._thread = None
        window._worker = None
        window._set_busy(False)
        window._close_when_done()

        self.assertTrue(window._closing_complete)

    def test_browse_folder_is_wired_and_uses_discovery(self) -> None:
        from ui import MainWindow

        window = self._window()
        self.assertTrue(hasattr(MainWindow, "browse_folder"))
        self.assertIn("subfolder", window.browse_folder_button.toolTip().lower())

        folder = self.dir / "site"
        (folder / "nested").mkdir(parents=True)
        (folder / "a.html").write_text(
            "<html><body><h1>A</h1></body></html>", encoding="utf-8"
        )
        (folder / "nested" / "b.htm").write_text(
            "<html><body><h1>B</h1></body></html>", encoding="utf-8"
        )
        (folder / "skip.txt").write_text("nope", encoding="utf-8")

        window._on_paths_received([str(folder)])
        self.assertTrue(finish_thread(window), "batch did not finish")
        self.assertIsNone(window._thread)

        log = window.log_view.toPlainText()
        self.assertIn(
            "2 converted", log.replace("Finished:", "").replace("2 file(s)", "2")
        )
        self.assertTrue((folder / "a.md").is_file())
        self.assertTrue((folder / "nested" / "b.md").is_file())
        self.assertFalse((folder / "skip.md").exists())

    def test_drop_zone_accepts_paths_and_logs_skips(self) -> None:
        window = self._window()
        source = self.dir / "one.html"
        source.write_text("<html><body><h1>One</h1></body></html>", encoding="utf-8")
        unsupported = self.dir / "photo.jpg"
        unsupported.write_bytes(b"\xff\xd8\xff")

        window._on_paths_received([str(source), str(unsupported)])
        self.assertTrue(finish_thread(window), "batch did not finish")

        log = window.log_view.toPlainText()
        self.assertIn("[SKIP]", log)
        self.assertIn("unsupported file type", log)
        self.assertIn("[OK]", log)
        self.assertTrue(source.with_suffix(".md").is_file())

    def test_cancel_button_cancels_a_running_batch(self) -> None:
        """Cancel mid-batch and assert the batch stopped early.

        The worker and thread are built here (mirroring ``_start_batch``) so the
        ``progress`` handler is connected *before* the thread starts; connecting
        afterwards misses the first emission and the batch can finish first.
        """

        from PySide6.QtCore import QThread

        from converter import ConversionOptions
        from worker import ConversionWorker

        site = self.dir / "many"
        site.mkdir()
        body = "<p>" + "lorem ipsum " * 400 + "</p>"
        for index in range(120):
            (site / f"p{index:03d}.html").write_text(
                f"<html><body><h1>{index}</h1>{body}</body></html>", encoding="utf-8"
            )
        sources = sorted(site.glob("*.html"))
        self.assertEqual(len(sources), 120)

        window = self._window()
        window._set_busy(True)
        thread = QThread(window)
        worker = ConversionWorker(sources, ConversionOptions())
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(window._on_progress)
        worker.log_message.connect(window._append_log)
        worker.finished.connect(window._on_worker_finished)
        worker.finished.connect(thread.quit)
        window._thread, window._worker = thread, worker

        summaries: list = []
        worker.finished.connect(lambda *_: summaries.append(worker.summary))

        def cancel(*_args) -> None:
            window._cancel_conversion()

        worker.progress.connect(cancel)
        thread.start()

        self.assertTrue(
            finish_thread(window, timeout_ms=60_000),
            "thread finished signal never fired after cancelling",
        )

        self.assertEqual(len(summaries), 1, "finished was not emitted exactly once")
        summary = summaries[0]
        self.assertIsNotNone(summary)
        self.assertTrue(summary.cancelled, "the batch was never cancelled")
        self.assertTrue(summary.cancelled_early, "cancellation did not stop the batch")
        self.assertLess(summary.processed, 120)

        log = window.log_view.toPlainText()
        self.assertIn("Cancelled", log)
        self.assertIn("Cancelled", window.status_label.text())


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 is not installed")
class WorkerHostTests(unittest.TestCase):
    """The signal wiring a ``QThread`` host (the window) depends on.

    ``MainWindow`` is exercised against a *real* ``QThread`` in
    :class:`WindowTests`. This class pins the same contract down
    deterministically: the worker's ``finished`` signal must reach the host and
    the batch summary, in the order the window relies on.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_finished_signal_carries_counts_and_precedes_summary_reads(self) -> None:
        from worker import ConversionWorker

        sources = []
        for index in range(3):
            path = self.dir / f"t{index}.html"
            path.write_text(
                f"<html><body><h1>T{index}</h1></body></html>", encoding="utf-8"
            )
            sources.append(path)

        worker = ConversionWorker(sources)
        events: list = []
        worker.progress.connect(
            lambda done, total: events.append(("progress", done, total))
        )
        worker.finished.connect(lambda ok, bad: events.append(("finished", ok, bad)))
        # The window's slot reads worker.summary from the finished signal, so the
        # summary must already be populated when the signal is delivered.
        summaries: list = []
        worker.finished.connect(lambda _ok, _bad: summaries.append(worker.summary))

        worker.run()

        self.assertEqual(events[0], ("progress", 0, 3))
        self.assertEqual(events[-1], ("finished", 3, 0))
        self.assertEqual(len(summaries), 1)
        summary = summaries[0]
        self.assertIsNotNone(summary)
        self.assertIs(summary, worker.summary)
        self.assertEqual(summary.converted, 3)
        self.assertEqual(
            [result.source for result in summary.results],
            sorted(sources, key=lambda p: str(p)),
        )

    def test_finished_is_emitted_even_when_the_batch_fails(self) -> None:
        from worker import ConversionWorker

        worker = ConversionWorker([self.dir / "missing.html"])
        finished_spy = QSignalSpy(worker.finished)

        worker.run()

        self.assertEqual(finished_spy.count(), 1)
        self.assertEqual(list(finished_spy.at(0)), [0, 1])
        self.assertEqual(len(worker.summary.failures), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
