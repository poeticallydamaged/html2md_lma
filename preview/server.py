"""Local preview harness for the HTML -> Markdown window.

This is **not** part of the shipped application and is not required to run it
(use ``python main.py`` for the real desktop app). It serves a faithful,
dependency-free HTML/CSS/JS rendition of the PySide6 window so the interface
can be reviewed in a browser. Each conversion is executed by the real,
unmodified ``converter.py`` pipeline (``ConversionOptions`` with the
corresponding flags) inside a temporary directory, and the resulting log lines
mirror the formatting of ``worker.py``.

The server binds to ``127.0.0.1`` only and is a **localhost development aid**:
there is no authentication, so it must never be exposed on a LAN interface or
proxied publicly. Request size is capped (:data:`MAX_REQUEST_BYTES`) and
malformed JSON is rejected with ``400``; oversized bodies get ``413``.

Usage::

    python preview/server.py            # then open http://127.0.0.1:8080

Set ``PREVIEW_HOST`` / ``PREVIEW_PORT`` to change the bind address or port.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT.parent))

from converter import ConversionOptions, convert_html_file, is_supported  # noqa: E402
from worker import LOG_ERROR, LOG_INFO, LOG_OK, LOG_SKIP, LOG_WARN  # noqa: E402

#: Localhost only by deliberate default; see the module docstring.
HOST = os.environ.get("PREVIEW_HOST", "127.0.0.1")
PORT = int(os.environ.get("PREVIEW_PORT", "8080"))

#: Largest accepted request body (the API only sends a list of sample names).
MAX_REQUEST_BYTES = 64 * 1024

#: Largest accepted sample selection; the preview only ships a handful.
MAX_SELECTED_FILES = 32

#: One HTML fixture per sample "file" exposed in the preview, keyed by name.
_FIXTURES = {
    "landing-page.html": """<!DOCTYPE html>
<html><head><title>Landing Page</title>
<meta name="description" content="Product launch: spring &quot;edition&quot;">
<style>body{{font-family:sans-serif}}</style></head>
<body>
<!-- nav placeholder -->
<h1>Spring Launch</h1>
<p>Our <strong>biggest</strong> release yet, with <a href="https://example.com/docs">docs</a>.</p>
<p><img src="data:image/png;base64,{PNG}" alt="logo"></p>
<h2>Highlights</h2>
<ul><li>Faster sync</li><li>Offline mode</li></ul>
</body></html>
""",
    "docs-guide.html": """<!DOCTYPE html>
<html><head><title>API Guide</title></head>
<body>
<h1>API Guide</h1>
<p>Call the endpoint below.</p>
<pre><code class="language-python">import requests

def fetch(url):
    return requests.get(url, timeout=10).json()
</code></pre>
<h2>Response fields</h2>
<table>
  <thead><tr><th>Field</th><th>Type</th><th>Notes</th></tr></thead>
  <tbody>
    <tr><td>id</td><td>string</td><td>Stable identifier</td></tr>
    <tr><td>items</td><td>array</td><td>Result rows</td></tr>
  </tbody>
</table>
</body></html>
""",
    "changelog.html": """<!DOCTYPE html>
<html><head><title>Changelog</title></head>
<body>
<h1>Changelog</h1>
<table>
  <tr><td colspan="3">Version 2.0 (merged cells below)</td></tr>
  <tr><td><b>Fixed</b> upload bug</td><td>core</td><td>anna</td></tr>
  <tr><td><b>Added</b> dark mode</td><td>ui</td><td>ben</td></tr>
</table>
</body></html>
""",
}

_PNG = base64.b64encode(
    bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
        "890000000a49444154789c6360000002000154a24f5f0000000049454e44ae42"
        "6082"
    )
).decode("ascii")

for _name, _html in list(_FIXTURES.items()):
    _FIXTURES[_name] = _html.format(PNG=_PNG)

#: Extra files offered to the preview that are not HTML.
_EXTRA_FILES = ("release-notes.txt", "hero-banner.png")


def _format_success(source: Path, output: Path, images: int, raw_tables: int) -> str:
    """Mirror ``ConversionWorker._format_success``."""

    details = []
    if images:
        details.append(f"{images} image" if images == 1 else f"{images} images")
    if raw_tables:
        details.append(f"{raw_tables} raw table" + ("" if raw_tables == 1 else "s"))
    suffix = f" ({', '.join(details)})" if details else ""
    return f"{LOG_OK} {source.name} -> {output}{suffix}"


def run_batch(paths: list[str], options: dict) -> dict:
    """Convert the selected sample files and return log lines + summary."""

    opts = ConversionOptions(
        extract_base64_images=bool(options.get("extract", True)),
        overwrite_existing=bool(options.get("overwrite", False)),
        add_frontmatter=bool(options.get("frontmatter", False)),
        preserve_complex_tables=bool(options.get("raw_tables", True)),
    )

    log: list[str] = []
    with tempfile.TemporaryDirectory(prefix="h2m-preview-") as tmp:
        workspace = Path(tmp)
        selected: list[Path] = []
        for name in paths:
            if name in _FIXTURES:
                target = workspace / name
                target.write_text(_FIXTURES[name], encoding="utf-8")
                selected.append(target)
            elif is_supported(name):
                log.append(f"{LOG_SKIP} {name} (not in this preview)")
            else:
                log.append(f"{LOG_SKIP} {name} (unsupported file type)")

        if not selected:
            log.append(f"{LOG_WARN} No .html/.htm files found in the selection.")
            return {"log": log, "converted": 0, "failed": 0, "total": 0, "samples": []}

        log.insert(
            0,
            f"{LOG_INFO} Starting batch: {len(selected)} file(s); "
            f"overwrite={'on' if opts.overwrite_existing else 'off'}, "
            f"base64 images={'on' if opts.extract_base64_images else 'off'}, "
            f"frontmatter={'on' if opts.add_frontmatter else 'off'}, "
            f"raw tables={'on' if opts.preserve_complex_tables else 'off'}.",
        )

        converted = failed = images = 0
        samples = []
        for path in selected:
            try:
                result = convert_html_file(path, opts)
            except Exception as exc:  # noqa: BLE001 - show any failure in the log
                failed += 1
                log.append(f"{LOG_ERROR} {path.name}: {exc}")
                continue
            converted += 1
            images += len(result.image_paths)
            log.append(
                _format_success(
                    result.source,
                    result.output_path,
                    len(result.image_paths),
                    result.raw_tables_preserved,
                )
            )
            for warning in result.warnings:
                log.append(f"{LOG_WARN} {path.name}: {warning}")
            if len(samples) < 3:
                samples.append(
                    {
                        "name": result.output_path.name,
                        "markdown": result.output_path.read_text(encoding="utf-8"),
                        "image": (
                            f"{result.image_paths[0].name} "
                            f"({len(result.image_paths[0].read_bytes())} bytes)"
                            if result.image_paths
                            else None
                        ),
                    }
                )

        parts = [f"{converted} converted", f"{failed} failed", "0.1s"]
        if images:
            parts.insert(1, f"{images} image(s) extracted")
        log.append(f"{LOG_INFO} Finished: " + ", ".join(parts) + ".")

        return {
            "log": log,
            "converted": converted,
            "failed": failed,
            "total": len(selected),
            "samples": samples,
        }


_PAGE = (ROOT / "index.html").read_text(encoding="utf-8")
_STYLES = (ROOT / "app.css").read_text(encoding="utf-8")
_SCRIPT = (ROOT / "app.js").read_text(encoding="utf-8")


class _Handler(BaseHTTPRequestHandler):
    """Serve the preview page and a small JSON API."""

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
        pass  # keep the console quiet

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - stdlib API
        if self.path in ("/", "/index.html"):
            page = _PAGE.replace("/*__APP_CSS__*/", _STYLES).replace(
                "/*__APP_JS__*/", _SCRIPT
            )
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/api/files":
            payload = {
                "files": [{"name": name, "kind": "html"} for name in _FIXTURES]
                + [{"name": name, "kind": "other"} for name in _EXTRA_FILES],
            }
            self._send(200, json.dumps(payload).encode(), "application/json")
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def _send_json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def do_POST(self) -> None:  # noqa: N802 - stdlib API
        if self.path != "/api/convert":
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return

        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._send_json(411, {"error": "Content-Length required"})
            return
        try:
            length = int(raw_length)
        except ValueError:
            self._send_json(400, {"error": "invalid Content-Length"})
            return
        if length < 0:
            self._send_json(400, {"error": "invalid Content-Length"})
            return
        if length > MAX_REQUEST_BYTES:
            # Do not read the body: refuse early and close the connection.
            self.close_connection = True
            self._send_json(
                413,
                {"error": f"request body over {MAX_REQUEST_BYTES} bytes"},
            )
            return

        body = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(body or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid JSON"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "JSON body must be an object"})
            return

        files = payload.get("files", [])
        if not isinstance(files, list) or not all(
            isinstance(item, str) for item in files
        ):
            self._send_json(400, {"error": "files must be a list of names"})
            return
        if len(files) > MAX_SELECTED_FILES:
            self._send_json(
                400, {"error": f"at most {MAX_SELECTED_FILES} files per request"}
            )
            return

        options = payload.get("options", {})
        if not isinstance(options, dict):
            self._send_json(400, {"error": "options must be an object"})
            return

        result = run_batch(files, options)
        self._send(200, json.dumps(result).encode(), "application/json")


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), _Handler)
    print(
        f"Preview ready on http://{HOST}:{PORT} (localhost only — do not expose)",
        flush=True,
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
