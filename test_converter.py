"""Tests for the pure-Python conversion pipeline (``converter.py``).

Run from the project root with::

    python -m unittest -v test_converter.py

The suite is self-contained: it builds temporary HTML documents (including a
Base64 1x1 PNG, fenced Python code, a simple table and a ``colspan`` table) and
checks the generated Markdown, image assets, collision handling and options.
"""

from __future__ import annotations

import base64
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from converter import (
    ConversionError,
    ConversionOptions,
    UnsupportedFileError,
    convert_html_document,
    convert_html_file,
    discover_html_files,
    postprocess_markdown,
)

#: Binary payload of a real, valid 1x1 transparent PNG.
PNG_1X1: bytes = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000a49444154789c6360000002000154a24f5f00000000"
    "49454e44ae426082"
)
PNG_1X1_B64: str = base64.b64encode(PNG_1X1).decode("ascii")

#: Python snippet embedded (and later expected verbatim) in the sample document.
CODE_SAMPLE: str = 'def greet(name):\n    return f"Hello, {name}!"\n'

SAMPLE_HTML = textwrap.dedent(
    f"""\
    <!DOCTYPE html>
    <html lang="en">
      <head>
        <meta charset="utf-8">
        <title>Quarterly Report</title>
        <meta name="description" content="Numbers: totals and &quot;notes&quot;">
        <style>body {{ color: red; }}</style>
        <script>console.log("should not appear");</script>
      </head>
      <body>
        <!-- this comment must be removed -->
        <h1>Quarterly Report</h1>
        <p>Revenue grew <strong>12%</strong> this quarter.</p>
        <p><img src="data:image/png;base64,{PNG_1X1_B64}" alt="pixel"></p>
        <h2>Code sample</h2>
        <pre><code class="language-python">{CODE_SAMPLE}</code></pre>
        <h2>Simple table</h2>
        <table>
          <thead>
            <tr><th>Region</th><th>Revenue</th></tr>
          </thead>
          <tbody>
            <tr><td>North</td><td>100</td></tr>
            <tr><td>South</td><td>150</td></tr>
          </tbody>
        </table>
        <h2>Complex table</h2>
        <table>
          <tr><td colspan="2">Merged header cell</td></tr>
          <tr><td>alpha</td><td>beta</td></tr>
        </table>
      </body>
    </html>
    """
)


def _write_sample(directory: Path, name: str = "report.html") -> Path:
    """Write the shared sample document into *directory* and return its path."""

    path = directory / name
    path.write_text(SAMPLE_HTML, encoding="utf-8")
    return path


class SampleDocumentTests(unittest.TestCase):
    """End-to-end checks against the sample document from the plan."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.source = _write_sample(self.tmp_path)

    def _convert(self, **option_overrides) -> tuple[Path, str]:
        result = convert_html_file(self.source, ConversionOptions(**option_overrides))
        return result.output_path, result.output_path.read_text(encoding="utf-8")

    def test_markdown_file_is_written_next_to_source(self) -> None:
        output_path, markdown = self._convert()

        self.assertEqual(output_path, self.source.with_suffix(".md"))
        self.assertTrue(output_path.is_file())
        self.assertTrue(markdown.strip())

    def test_base64_image_is_extracted_and_linked(self) -> None:
        output_path, markdown = self._convert()
        assets_dir = self.tmp_path / "report_assets"
        image_path = assets_dir / "image_01.png"

        self.assertTrue(assets_dir.is_dir(), "assets folder should be created")
        self.assertTrue(image_path.is_file(), "image_01.png should be written")
        self.assertEqual(image_path.read_bytes(), PNG_1X1, "bytes must round-trip")
        self.assertIn("![pixel](./report_assets/image_01.png)", markdown)
        self.assertNotIn("data:image", markdown)

    def test_no_assets_folder_without_base64_images(self) -> None:
        plain = self.tmp_path / "plain.html"
        plain.write_text(
            "<html><body><p>No images here.</p></body></html>", encoding="utf-8"
        )

        convert_html_file(plain)

        self.assertFalse((self.tmp_path / "plain_assets").exists())

    def test_code_block_keeps_language_hint(self) -> None:
        _, markdown = self._convert()

        self.assertIn("```python\n", markdown)
        self.assertIn(CODE_SAMPLE, markdown)
        self.assertIn("\n```", markdown)

    def test_simple_table_becomes_gfm(self) -> None:
        _, markdown = self._convert()

        self.assertIn("| Region | Revenue |", markdown)
        self.assertIn("| --- | --- |", markdown)
        self.assertIn("| North | 100 |", markdown)
        self.assertIn("| South | 150 |", markdown)

    def test_complex_table_is_preserved_as_raw_html(self) -> None:
        _, markdown = self._convert()

        self.assertIn("<table>", markdown)
        self.assertIn('colspan="2"', markdown)
        self.assertIn("Merged header cell", markdown)
        # The simple table must still be Markdown, not HTML.
        self.assertEqual(markdown.count("<table>"), 1)

    def test_complex_table_converted_when_option_disabled(self) -> None:
        result = convert_html_file(
            self.source, ConversionOptions(preserve_complex_tables=False)
        )
        markdown = result.output_path.read_text(encoding="utf-8")

        self.assertNotIn("<table>", markdown)
        self.assertEqual(result.raw_tables_preserved, 0)

    def test_scripts_styles_and_comments_are_removed(self) -> None:
        _, markdown = self._convert()

        self.assertNotIn("console.log", markdown)
        self.assertNotIn("color: red", markdown)
        self.assertNotIn("must be removed", markdown)

    def test_frontmatter_is_opt_in(self) -> None:
        _, without = self._convert()
        result = convert_html_file(self.source, ConversionOptions(add_frontmatter=True))
        with_frontmatter = result.output_path.read_text(encoding="utf-8")

        self.assertFalse(without.startswith("---"))
        self.assertTrue(with_frontmatter.startswith("---\n"))
        self.assertIn('title: "Quarterly Report"', with_frontmatter)
        # The description contains a colon and quotes, which must be escaped.
        self.assertIn(
            'description: "Numbers: totals and \\"notes\\""', with_frontmatter
        )
        self.assertEqual(with_frontmatter.count("\n---\n"), 1)
        self.assertTrue(result.frontmatter_added)

    def test_headings_use_atx_style(self) -> None:
        _, markdown = self._convert()

        self.assertIn("# Quarterly Report", markdown)
        self.assertIn("## Code sample", markdown)
        self.assertNotIn("====", markdown)
        self.assertNotIn("----\nQuarterly", markdown)

    def test_markdown_has_no_trailing_whitespace_and_limited_blank_lines(self) -> None:
        _, markdown = self._convert()

        for line in markdown.splitlines():
            self.assertEqual(line, line.rstrip(), f"trailing whitespace in {line!r}")
        self.assertNotIn("\n\n\n", markdown)
        self.assertTrue(markdown.endswith("\n"))

    def test_output_is_utf8_and_newline_normalised(self) -> None:
        source = self.tmp_path / "unicode.html"
        source.write_text(
            "<html><body><h1>Héllo — wörld 你好</h1></body></html>", encoding="utf-8"
        )
        result = convert_html_file(source)
        raw = result.output_path.read_bytes()

        self.assertIn("Héllo — wörld 你好", raw.decode("utf-8"))
        self.assertNotIn(b"\r\n", raw)


class CollisionTests(unittest.TestCase):
    """Behaviour of the overwrite checkbox."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.source = _write_sample(self.tmp_path)

    def test_existing_markdown_is_never_clobbered_by_default(self) -> None:
        existing = self.tmp_path / "report.md"
        existing.write_text("precious notes\n", encoding="utf-8")

        result = convert_html_file(self.source)

        self.assertEqual(result.output_path, self.tmp_path / "report_1.md")
        self.assertEqual(existing.read_text(encoding="utf-8"), "precious notes\n")

    def test_auto_increment_continues_until_free(self) -> None:
        (self.tmp_path / "report.md").write_text("one\n", encoding="utf-8")
        (self.tmp_path / "report_1.md").write_text("two\n", encoding="utf-8")

        result = convert_html_file(self.source)

        self.assertEqual(result.output_path.name, "report_2.md")

    def test_overwrite_option_replaces_existing_markdown(self) -> None:
        existing = self.tmp_path / "report.md"
        existing.write_text("old content\n", encoding="utf-8")

        result = convert_html_file(
            self.source, ConversionOptions(overwrite_existing=True)
        )

        self.assertEqual(result.output_path, existing)
        self.assertNotEqual(existing.read_text(encoding="utf-8"), "old content\n")
        self.assertFalse((self.tmp_path / "report_1.md").exists())


class DiscoveryTests(unittest.TestCase):
    """File/folder expansion used by drag-and-drop."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "site" / "nested").mkdir(parents=True)
        (self.root / "index.html").write_text("<p>a</p>", encoding="utf-8")
        (self.root / "site" / "page.HTM").write_text("<p>b</p>", encoding="utf-8")
        (self.root / "site" / "nested" / "deep.html").write_text(
            "<p>c</p>", encoding="utf-8"
        )
        (self.root / "site" / "notes.txt").write_text("nope", encoding="utf-8")
        (self.root / "site" / "image.png").write_bytes(PNG_1X1)

    def test_folders_are_scanned_recursively(self) -> None:
        result = discover_html_files([self.root / "site"])
        names = sorted(path.name for path in result.sources)

        self.assertEqual(names, ["deep.html", "page.HTM"])

    def test_mixed_selection_is_deduplicated(self) -> None:
        page = self.root / "site" / "page.HTM"
        result = discover_html_files([self.root, page, self.root / "site"])

        self.assertEqual(len(result.sources), 3)
        self.assertEqual(len(set(result.sources)), 3)
        self.assertTrue(all(path.is_absolute() for path in result.sources))

    def test_unsupported_and_missing_paths_are_reported(self) -> None:
        missing = self.root / "does-not-exist.html"
        result = discover_html_files([self.root / "site" / "notes.txt", missing])

        self.assertEqual(result.sources, ())
        self.assertEqual(
            set(result.ignored), {self.root / "site" / "notes.txt", missing}
        )


class ErrorHandlingTests(unittest.TestCase):
    """Errors are raised for callers to log, not silently swallowed."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def test_non_html_file_is_rejected(self) -> None:
        text_file = self.tmp_path / "notes.txt"
        text_file.write_text("hello", encoding="utf-8")

        with self.assertRaises(UnsupportedFileError):
            convert_html_file(text_file)

    def test_missing_file_is_rejected(self) -> None:
        with self.assertRaises(ConversionError):
            convert_html_file(self.tmp_path / "ghost.html")

    def test_malformed_base64_is_reported_but_does_not_abort(self) -> None:
        source = self.tmp_path / "broken.html"
        source.write_text(
            '<html><body><img src="data:image/png;base64,!!!not-base64!!!" alt="bad">'
            "<p>still converts</p></body></html>",
            encoding="utf-8",
        )

        result = convert_html_file(source)

        self.assertEqual(result.image_paths, ())
        self.assertTrue(result.warnings)
        self.assertIn("still converts", result.output_path.read_text(encoding="utf-8"))


class OptionAndEdgeCaseTests(unittest.TestCase):
    """Smaller behaviours that are easy to regress."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def test_base64_extraction_can_be_disabled(self) -> None:
        source = self.tmp_path / "inline.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{PNG_1X1_B64}" alt="p">'
            "</body></html>",
            encoding="utf-8",
        )

        result = convert_html_file(
            source, ConversionOptions(extract_base64_images=False)
        )
        markdown = result.output_path.read_text(encoding="utf-8")

        self.assertFalse((self.tmp_path / "inline_assets").exists())
        self.assertIn("data:image/png;base64,", markdown)
        self.assertEqual(result.image_paths, ())

    def test_multiple_images_get_sequential_names(self) -> None:
        source = self.tmp_path / "gallery.html"
        images = "".join(
            f'<img src="data:image/png;base64,{PNG_1X1_B64}" alt="i{i}">'
            for i in range(3)
        )
        source.write_text(f"<html><body>{images}</body></html>", encoding="utf-8")

        result = convert_html_file(source)
        names = [path.name for path in result.image_paths]

        self.assertEqual(names, ["image_01.png", "image_02.png", "image_03.png"])
        self.assertTrue(all(path.is_file() for path in result.image_paths))

    def test_data_uri_without_padding_is_decoded(self) -> None:
        unpadded = PNG_1X1_B64.rstrip("=")
        source = self.tmp_path / "unpadded.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{unpadded}" alt="p">'
            "</body></html>",
            encoding="utf-8",
        )

        result = convert_html_file(source)

        self.assertEqual(len(result.image_paths), 1)
        self.assertEqual(result.image_paths[0].read_bytes(), PNG_1X1)

    def test_jpeg_data_uri_uses_jpg_extension(self) -> None:
        source = self.tmp_path / "photo.html"
        payload = base64.b64encode(b"\xff\xd8\xff\xe0 fake jpeg").decode("ascii")
        source.write_text(
            f'<html><body><img src="data:image/jpeg;base64,{payload}" alt="p">'
            "</body></html>",
            encoding="utf-8",
        )

        result = convert_html_file(source)

        self.assertEqual(result.image_paths[0].suffix, ".jpg")

    def test_remote_and_relative_image_urls_are_untouched(self) -> None:
        source = self.tmp_path / "links.html"
        source.write_text(
            textwrap.dedent(
                """\
                <html><body>
                  <img src="https://example.com/cat.png" alt="remote">
                  <img src="images/local.png" alt="local">
                </body></html>
                """
            ),
            encoding="utf-8",
        )

        result = convert_html_file(source)
        markdown = result.output_path.read_text(encoding="utf-8")

        self.assertIn("![remote](https://example.com/cat.png)", markdown)
        self.assertIn("![local](images/local.png)", markdown)
        self.assertEqual(result.image_paths, ())
        self.assertFalse((self.tmp_path / "links_assets").exists())

    def test_code_block_without_language_gets_plain_fence(self) -> None:
        source = self.tmp_path / "code.html"
        source.write_text(
            "<html><body><pre><code>plain text\nsecond line</code></pre></body></html>",
            encoding="utf-8",
        )

        markdown = convert_html_file(source).output_path.read_text(encoding="utf-8")

        self.assertIn("```\nplain text\nsecond line\n```", markdown)

    def test_code_inside_pre_is_not_escaped(self) -> None:
        source = self.tmp_path / "stars.html"
        source.write_text(
            '<html><body><pre><code class="language-c">int *p = &amp;&amp;a; /* * */</code></pre>'
            "</body></html>",
            encoding="utf-8",
        )

        markdown = convert_html_file(source).output_path.read_text(encoding="utf-8")

        self.assertIn("int *p = &&a; /* * */", markdown)
        self.assertNotIn("\\*", markdown)

    def test_nested_tables_are_kept_with_parent(self) -> None:
        source = self.tmp_path / "nested.html"
        source.write_text(
            "<html><body><table><tr><td>outer<table><tr><td>inner</td></tr></table>"
            "</td></tr></table></body></html>",
            encoding="utf-8",
        )

        result = convert_html_file(source)
        markdown = result.output_path.read_text(encoding="utf-8")

        self.assertEqual(result.raw_tables_preserved, 1)
        self.assertIn("inner", markdown)
        self.assertIn("<table>", markdown)

    def test_empty_document_still_produces_a_file(self) -> None:
        source = self.tmp_path / "empty.html"
        source.write_text("", encoding="utf-8")

        result = convert_html_file(source)

        self.assertTrue(result.output_path.is_file())

    def test_bytes_input_honours_meta_charset(self) -> None:
        source = self.tmp_path / "latin1.html"
        html = (
            '<html><head><meta charset="windows-1252"></head>'
            "<body><p>caf\xe9</p></body></html>"
        ).encode("windows-1252")

        result = convert_html_document(html, source)

        self.assertIn("café", result.output_path.read_text(encoding="utf-8"))


class FormattingTests(unittest.TestCase):
    """Inline formatting and list quirks that are easy to break."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def _convert(self, body: str) -> str:
        source = self.tmp_path / "formatting.html"
        source.write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
        return convert_html_file(source).output_path.read_text(encoding="utf-8")

    def test_pipe_inside_table_cell_is_escaped(self) -> None:
        markdown = self._convert(
            "<table><tr><th>Key</th><th>Value</th></tr>"
            "<tr><td>latency | p99</td><td>12ms</td></tr></table>"
        )

        self.assertIn("| latency \\| p99 | 12ms |", markdown)
        # Three delimiters plus the escaped pipe keep the row well-formed.
        row = next(
            line for line in markdown.splitlines() if line.startswith("| latency")
        )
        self.assertEqual(row.count("|"), 4)
        self.assertEqual(row.count("\\|"), 1)

    def test_pipes_in_cells_and_links_are_escaped(self) -> None:
        markdown = self._convert(
            "<table><tr><th>A</th><th>B</th></tr>"
            "<tr><td>code `a|b`</td><td><a href='/q?a=1&b=2'>link</a></td></tr>"
            "</table>"
        )

        self.assertIn("| code `a\\|b` |", markdown)
        for row in markdown.splitlines():
            if row.startswith("| code"):
                self.assertEqual(row.count("|") - row.count("\\|"), 3)

    def test_nested_lists_keep_indentation(self) -> None:
        markdown = self._convert(
            "<ol><li>First</li><li>Second<ul><li>nested</li></ul></li></ol>"
        )

        self.assertIn("1. First", markdown)
        self.assertIn("- nested", markdown)

    def test_blockquote_and_inline_code(self) -> None:
        markdown = self._convert(
            "<blockquote><p>Quoted</p></blockquote><p>Use <code>a + b</code>.</p>"
        )

        self.assertIn("> Quoted", markdown)
        self.assertIn("`a + b`", markdown)

    def test_br_becomes_hard_break_on_one_line(self) -> None:
        markdown = self._convert("<p>first<br>second</p>")

        self.assertIn("first\\\nsecond", markdown)

    def test_images_inside_table_cells_are_kept(self) -> None:
        markdown = self._convert(
            f'<table><tr><td><img src="data:image/png;base64,{PNG_1X1_B64}" alt="i">'
            "</td><td>x</td></tr></table>"
        )

        self.assertIn("![i](./formatting_assets/image_01.png)", markdown)

    def test_block_container_inside_cell_forces_raw_html(self) -> None:
        markdown = self._convert(
            "<table><tr><td><div>block</div></td><td>b</td></tr></table>"
        )

        self.assertIn("<table>", markdown)
        self.assertIn("<div>block</div>", markdown)

    def test_frontmatter_escapes_yaml_specials(self) -> None:
        source = self.tmp_path / "meta.html"
        source.write_text(
            '<html><head><title>Colons: and "quotes"</title>'
            '<meta name="description" content="Back\\slash and #hash"></head>'
            "<body><p>x</p></body></html>",
            encoding="utf-8",
        )

        markdown = convert_html_file(
            source, ConversionOptions(add_frontmatter=True)
        ).output_path.read_text(encoding="utf-8")

        self.assertIn('title: "Colons: and \\"quotes\\""', markdown)
        self.assertIn('description: "Back\\\\slash and #hash"', markdown)


class PostprocessTests(unittest.TestCase):
    """Unit tests for the Markdown clean-up helper."""

    def test_collapses_blank_runs_and_strips_trailing_space(self) -> None:
        dirty = "Title   \n\n\n\nParagraph  \n\n\n"
        self.assertEqual(postprocess_markdown(dirty), "Title\n\nParagraph\n")

    def test_preserves_blank_lines_inside_fences(self) -> None:
        fenced = "```python\na = 1\n\n\n\nb = 2\n```\n"
        cleaned = postprocess_markdown(fenced)

        self.assertIn("a = 1\n\n\n\nb = 2", cleaned)

    def test_handles_windows_line_endings(self) -> None:
        self.assertEqual(postprocess_markdown("a\r\n\r\nb\r\n"), "a\n\nb\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
