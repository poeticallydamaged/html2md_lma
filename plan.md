# Desktop HTML-to-Markdown Converter (Python / PySide6)

## 1. Objective
Build a complete, local, cross-platform desktop application in Python that converts `.html` and `.htm` files into clean Markdown (`.md`) via drag-and-drop. All converted `.md` files and extracted image assets must be saved directly into the **same directory** as their corresponding source HTML files.

---

## 2. Tech Stack & Dependencies
* **Language:** Python 3.10+
* **GUI Framework:** `PySide6` (native drag-and-drop, threading, modern widgets)
* **HTML Parsing:** `beautifulsoup4` + `lxml`
* **Markdown Conversion:** `markdownify`
* **Packaging (Documentation only):** `PyInstaller`

---

## 3. Project Structure
Create the following modular structure, keeping conversion logic strictly decoupled from the GUI so it can be tested independently:

```text
html2md-desktop/
├── main.py              # Entry point; initializes QApplication and MainWindow
├── ui.py                # MainWindow, DropZone widget, Options Bar, Activity Log
├── converter.py         # Pure Python conversion pipeline (BeautifulSoup + markdownify)
├── worker.py            # QThread/QObject worker for non-blocking batch processing
├── test_converter.py    # Unit/smoke tests with sample HTML (Base64 img, tables, code)
├── requirements.txt     # Pinned/clean dependency list
└── README.md            # Setup, usage, and PyInstaller build instructions

```

---

## 4. Core Functional Requirements

### A. Input & File Discovery

* **Drag-and-Drop:** Accept single `.html`/`.htm` files, multiple files at once, or folders (recursively find all `.html`/`.htm` files inside dropped folders).
* **Fallback Picker:** Include a "Browse Files..." button for users who prefer a file dialog.
* Ignore unsupported file types gracefully and log them as skipped.

### B. Same-Directory Output & Collision Handling

* Save the output file to the exact same directory as the source file: `input_path.with_suffix(".md")`.
* **Collision Rule:**
* If "Overwrite existing `.md` files" is **checked**, overwrite the existing file.
* If **unchecked** (default), auto-increment the filename (`report_1.md`, `report_2.md`, etc.) so existing work is never overwritten.



### C. Conversion Pipeline (`converter.py`)

Implement a clean 3-stage pipeline:

1. **Pre-process & Sanitize (`BeautifulSoup` + `lxml`):**
* Remove `<script>`, `<style>`, `<noscript>`, and HTML comments.
* Optionally extract `<title>` and `<meta name="description">` to prepend as YAML frontmatter (`---\ntitle: ...\ndescription: ...\n---`).


2. **Image & Asset Handling:**
* **Base64 Data URIs (`data:image/<type>;base64,...`):** When "Extract Base64 images" is enabled, decode each image and save it to `<source_dir>/<file_stem>_assets/image_01.<ext>` (inferring extension from MIME type; default to `.png`). Rewrite the `<img>` `src` attribute to a clean relative path (`./<file_stem>_assets/image_01.<ext>`). *Only create the `_assets` directory if at least one Base64 image is found.*
* **Remote URLs & Relative Paths:** Preserve `https://...` and existing relative paths as-is.


3. **Markdown Conversion (`markdownify`):**
* Use ATX headings (`#`, `##`, `###`).
* **Code Blocks:** Preserve language hints from `<pre><code class="language-xyz">` as fenced code blocks (````xyz`).
* **Complex Tables:** Convert simple tables to GitHub Flavored Markdown (GFM). If a `<table>` contains `colspan`, `rowspan`, or nested block elements, preserve it as raw HTML so formatting is not destroyed.
* **Post-process:** Collapse excessive blank lines (maximum of 2 consecutive newlines) and strip trailing whitespace.



---

## 5. UI/UX & Threading Requirements (`ui.py` & `worker.py`)

* **Drop Zone:** Large, visually distinct central area with hover/drag-enter visual feedback (`dragEnterEvent`, `dragLeaveEvent`, `dropEvent`).
* **Options Bar (Checkboxes):**
* `[x]` Extract Base64 images to `_assets` folder (Default: ON)
* `[ ]` Overwrite existing `.md` files (Default: OFF)
* `[ ]` Add YAML frontmatter from `<title>` / `<meta>` (Default: OFF)
* `[x]` Preserve complex tables as raw HTML (Default: ON)


* **Activity Log & Progress:**
* A read-only log area showing per-file status (`[OK]`, `[SKIP]`, `[ERR]`) and the resulting output path.
* A progress bar (`QProgressBar`) for batch conversions and a "Clear Log" button.


* **Non-Blocking Execution:** Run all file I/O and conversion inside a `QThread` (`worker.py`) using Qt signals (`progress`, `log_message`, `finished`) so the UI stays responsive during large batch jobs.

---

## 6. Deliverables & Verification

1. Write clean, well-typed (Python type hints), production-ready code for all files in the project structure.
2. Include `test_converter.py` that creates a temporary HTML file containing a Base64-encoded 1x1 PNG, a fenced Python code block, a simple table, and a `colspan` table, runs the converter, and asserts that the `.md` file and `_assets` image are generated correctly.
3. Include a `README.md` with setup instructions and the exact `PyInstaller` command (`pyinstaller --windowed --onefile --name HTML2MD main.py`) to build a standalone executable.
