# HTML → Markdown Desktop Converter

A small, fully local desktop app that turns `.html` / `.htm` files into clean Markdown.
Drop files (or whole folders) onto the window and every `.md` is written **right next to
its source file** — nothing is uploaded, nothing is copied to a scratch directory.

![The HTML to Markdown window mid-conversion](docs/screenshot-busy.png)

*Conversion runs off the UI thread: controls disable, Cancel stays available, and the
activity log streams results as each file finishes.*

## Features

- **Drag and drop** single files, multiple files, or entire folders (searched recursively).
  A **Browse Files…** dialog is available as a fallback.
- **Same-directory output** — `report.html` becomes `report.md` beside it.
- **Safe collision handling** — existing Markdown is never clobbered unless you tick
  *Overwrite existing `.md` files*; otherwise `report_1.md`, `report_2.md`, … are used.
- **Base64 image extraction** — `data:image/...` URIs are decoded into
  `<file_stem>_assets/image_01.png` next to the source, and the Markdown links become
  `./<file_stem>_assets/image_01.png`. The folder is only created when an image is found.
  Remote (`https://…`) and relative image paths are left exactly as they are.
  Numbering is per position, so a mixed PNG/JPEG page yields `image_01.png`,
  `image_02.jpg`. Existing assets are skipped (`image_02.png`) unless *Overwrite* is on,
  in which case the exact numbered set is replaced -- and numbered assets the document
  no longer references are removed, so re-converting a page that lost an image does not
  leave orphaned files behind. Files that are not numbered assets are never touched.
- **Strict Base64 validation** — only line-wrapping whitespace is stripped and missing
  `=` padding is restored. Any other character (`!`, `%`, …) makes the image *skip with a
  warning* rather than decoding to garbage; the original `data:` URI stays in the output.
- **HTML safety filtering** — `script`, `style`, `iframe`/`frame`/`frameset` (including
  fallback text), `svg`/`math` payloads and comments are removed; `object`/`embed`/`applet`
  and form controls are unwrapped so genuine content inside them survives; `onclick`-style handlers, `style`, and
  `javascript:`/`vbscript:`/`data:text/html` URLs are stripped. Raw tables go through the
  same filter before they are preserved.
- **Bounded work** — configurable limits on source size, image count, per-image size and
  total extracted bytes. An image over a limit is skipped with a warning; the document
  still converts. Large files are read and copied in chunks.
- **Transactional writes** — assets and Markdown are written to temporary files beside
  their destinations and then atomically renamed. If the Markdown write fails, assets
  created in that run are rolled back and the error says so.
- **Browse files or a folder** — *Browse Files…* for a multi-select, *Browse Folder…* to
  convert a whole tree recursively.
- **Clean Markdown** — ATX headings, GitHub-flavoured tables, fenced code blocks that keep
  their `language-…` hint, and complex tables (`colspan` / `rowspan` / nested blocks)
  preserved as raw HTML so formatting survives.
- **Optional YAML frontmatter** from `<title>` and `<meta name="description">`.
- **Non-blocking** — conversion runs in a background `QThread`; the window stays responsive.
- **Activity log** with colour-coded `[OK]`, `[SKIP]`, `[WARN]`, `[ERR]` lines, a progress
  bar and a *Clear Log* button.

## Requirements

- Python 3.10 – 3.14 (CI covers every minor version)
- The packages in `requirements.txt`:

| Package        | Purpose                          |
| -------------- | -------------------------------- |
| `PySide6`      | Desktop GUI (Qt 6)               |
| `beautifulsoup4` | HTML parsing                   |
| `lxml`         | Fast parser backend for bs4      |
| `markdownify`  | HTML → Markdown conversion       |

## Setup

The project is worked on inside a **virtual environment**; nothing is installed into the
system interpreter. Pick whichever entry point you prefer:

```bash
# 1. One-shot bootstrap (creates .venv and installs runtime + dev tools)
./scripts/bootstrap.sh              # Windows: ./scripts/bootstrap.ps1

# 2. Or drive everything through make
make venv

# 3. Or do it by hand
python -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

`requirements.txt` holds the runtime dependencies as ranges;
`requirements-dev.txt` adds exactly-pinned tooling (`ruff`, `pyinstaller`, `PyYAML`)
so lint and build output is reproducible. `preview/server.py` reuses the GUI's log
constants, so it needs no extra dependencies beyond the runtime set.

`.venv/` is git-ignored — never commit it. Every helper script and CI job creates its own
environment from the requirement files.

## Run

```bash
./scripts/run.sh          # equivalent to `python main.py` inside .venv
make app
```

1. Drop `.html`/`.htm` files or folders onto the drop zone (or press **Browse Files…**).
2. Pick your options — Base64 extraction, overwrite, frontmatter and raw-table preservation
   are remembered between sessions.
3. Watch the activity log; each line shows where the Markdown went.

### Options

| Option | Default | Effect |
| ------ | ------- | ------ |
| Extract Base64 images to `_assets` folder | **on** | Writes decoded images beside the source and rewrites `src` to a relative path. |
| Overwrite existing `.md` files | **off** | When off, an existing `report.md` gets `report_1.md`, `report_2.md`, … |
| Add YAML frontmatter from `<title>` / `<meta>` | **off** | Prepends `---\ntitle: …\ndescription: …\n---`. |
| Preserve complex tables as raw HTML | **on** | Tables with `colspan`/`rowspan`/nested blocks stay HTML instead of becoming broken GFM. |

### Limits

Resource ceilings live in `ConversionLimits` (defaults below) and are enforced before the
expensive work happens. Exceeding an *image* limit skips that image with a warning; only
the source-size limit aborts a file, because the document cannot be loaded safely.

| Limit | Default | Behaviour |
| --- | --- | --- |
| `max_source_bytes` | 64 MiB | File is reported as `[ERR]` and skipped |
| `max_image_bytes` | 8 MiB | That image is skipped, the page still converts |
| `max_images` | 250 | Further images are skipped with a warning |
| `max_total_image_bytes` | 32 MiB | Remaining images that would exceed the budget are skipped |
| `stream_threshold_bytes` | 8 MiB | Larger files are read and copied in chunks |

## Tests

The conversion logic has no Qt dependencies and always runs headlessly; the GUI tests use
Qt's `offscreen` platform plugin, so they need no display either.

```bash
make test                 # both suites, inside .venv
# or
./scripts/run.sh -m unittest -v test_converter.py
QT_QPA_PLATFORM=offscreen ./scripts/run.sh -m unittest -v test_ui.py
```

`test_converter.py` (no Qt) covers the sample document (Base64 1×1 PNG, fenced Python
code, a simple table and a `colspan` table), asset numbering in both overwrite modes,
strict Base64 rejection, resource limits, HTML safety filtering, transactional rollback,
discovery edge cases (relative and duplicate paths, empty folders) and permission errors.

`test_ui.py` (Qt) drives `ConversionWorker` and `MainWindow` with `QSignalSpy` and
`QApplication` in offscreen mode: progress signals, cancellation, failures, zero-source
batches, the batch summary, settings restoration and the close behaviour.

> On Linux the Qt libraries (e.g. `libgl1`, `libxkbcommon-x11-0`) must be installed; see
> *Troubleshooting*. Without PySide6, `test_ui.py` skips itself so the Qt-free suite stays
> usable. `make test-ui` and CI export `HTML2MD_REQUIRE_QT=1`, which turns that skip into
> a hard failure — a broken Qt install can never masquerade as a green run.

A finished batch looks like this — the progress bar reports the final counts and every
output path is in the log:

![Finished batch](docs/screenshot.png)

## Previewing the interface

The native window needs a display. To review the UI in a browser (for example on a
headless machine), run the bundled preview harness:

```bash
./scripts/run.sh preview/server.py        # open http://127.0.0.1:8080
```

It renders the same layout, options and activity log in HTML, and every conversion it
performs is executed by the real `converter.py` pipeline in a temporary folder. It is a
development aid only — releases should use `python main.py`.

The preview server binds to **127.0.0.1 only**, rejects request bodies over 64 KiB with
`413`, and answers malformed JSON with `400`. It has no authentication, so treat it as a
local tool: do not change `PREVIEW_HOST`, put it behind a proxy, or expose it on a LAN.
Its *Cancel* button is intentionally disabled — the API answers each batch in one
synchronous request, so there is nothing to interrupt; real cancellation lives in the
native app.

## Project layout

```text
main.py                 Entry point — creates QApplication and shows MainWindow
ui.py                   MainWindow, DropZone, options bar, activity log, styles
converter.py            Pure conversion pipeline (BeautifulSoup + markdownify), no Qt imports
worker.py               QObject/QThread batch worker with a testable BatchSummary
test_converter.py       Conversion tests (no Qt required)
test_ui.py              Qt/worker tests (offscreen QApplication + QSignalSpy)
requirements.txt        Runtime dependencies (ranges)
requirements-dev.txt    Dev/build tooling (exact pins)
scripts/bootstrap.*     Create .venv and install dependencies (bash / PowerShell)
scripts/run.sh          Run any command inside .venv
Makefile                venv / app / test / lint / format / build targets
.github/workflows/      3 OS × 5 Python matrix, lint, Qt tests, PyInstaller smoke build
LICENSE                 MIT
docs/                   Screenshots used in this README
preview/                Localhost-only browser harness for reviewing the UI
```

`converter.py` can also be used directly from other scripts:

```python
from converter import ConversionOptions, convert_html_file

result = convert_html_file("report.html", ConversionOptions(add_frontmatter=True))
print(result.output_path)  # .../report.md
print(result.image_paths)  # (.../report_assets/image_01.png,)
```

## Building a standalone executable

Build inside the project virtual environment (`requirements-dev.txt` already pins
PyInstaller):

```bash
make build
# or
./scripts/run.sh -m PyInstaller --windowed --onefile --name HTML2MD main.py
```

The executable is written to `dist/HTML2MD` (`dist\HTML2MD.exe` on Windows). Because the
app only performs local file I/O, the bundle is self-contained. Add an icon with
`--icon=icon.ico` (or `.icns` on macOS) if you have one.

> **macOS/Windows note:** build on the platform you intend to ship to; PyInstaller does
> not cross-compile. The first launch of an unsigned macOS binary may require
> *Right-click → Open*.

## Troubleshooting

- **`ImportError: libGL.so.1` on Linux** — install the Qt runtime libraries, e.g.
  `sudo apt install libgl1 libegl1 libxkbcommon-x11-0`. A headless machine may also need
  `QT_QPA_PLATFORM=offscreen` for tests only.
- **A file was skipped** — only `.html`/`.htm` are converted; the log says why a path was
  ignored.
- **A table stayed as HTML** — that is intentional: it had `colspan`, `rowspan` or nested
  block content. Untick *Preserve complex tables as raw HTML* to force a GFM table.
- **`b64decode` rejections** — an extracted image was skipped because its `data:` URI
  contained characters outside Base64. The log names the `alt` text; the Markdown keeps
  the original URI so nothing silently disappears.
- **An image or file was skipped for size** — the default limits are 64 MiB per source,
  250 images, 8 MiB per image and 32 MiB of images per document. Pass a custom
  `ConversionLimits` to `ConversionOptions` if you need different ceilings; they are not
  exposed in the GUI on purpose.
- **`python: command not found` in a script** — set `PYTHON=python3.12` before running
  `scripts/bootstrap.sh`.

## License

[MIT](LICENSE) © 2026 the html2md_lma authors. See `LICENSE` for the full text.
