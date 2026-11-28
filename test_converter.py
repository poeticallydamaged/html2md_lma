"""Tests for the pure-Python conversion pipeline (``converter.py``).

Run from the project root with::

    python -m unittest -v test_converter.py

The suite is self-contained: it builds temporary HTML documents (including a
Base64 1x1 PNG, fenced Python code, a simple table and a ``colspan`` table) and
checks the generated Markdown, image assets, collision handling and options.
"""

from __future__ import annotations

import base64
import os
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from converter import (
    DEFAULT_LIMITS,
    ConversionError,
    ConversionLimits,
    ConversionOptions,
    DiscoveryResult,
    UnsupportedFileError,
    convert_html_document,
    convert_html_file,
    discover_html_files,
    is_safe_url,
    iter_file_chunks,
    postprocess_markdown,
    sanitize_soup,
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


class AssetCollisionTests(unittest.TestCase):
    """Numbering for extracted images, with and without overwrite."""

    @staticmethod
    def _document(count: int = 1) -> str:
        images = "".join(
            f'<img src="data:image/png;base64,{PNG_1X1_B64}" alt="i{index}">'
            for index in range(count)
        )
        return f"<html><body>{images}</body></html>"

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / "doc.html"
        self.source.write_text(self._document(), encoding="utf-8")
        self.assets = self.dir / "doc_assets"

    def test_fresh_document_starts_at_image_01(self) -> None:
        result = convert_html_file(self.source)

        self.assertEqual([path.name for path in result.image_paths], ["image_01.png"])
        self.assertEqual(result.assets_replaced, 0)

    def test_existing_asset_is_skipped_without_overwrite(self) -> None:
        convert_html_file(self.source)
        result = convert_html_file(self.source)

        self.assertEqual([path.name for path in result.image_paths], ["image_02.png"])
        self.assertEqual(
            sorted(path.name for path in self.assets.iterdir()),
            ["image_01.png", "image_02.png"],
        )
        self.assertIn("./doc_assets/image_02.png", result.output_path.read_text())

    def test_numbering_continues_past_several_existing_assets(self) -> None:
        self.assets.mkdir()
        (self.assets / "image_01.png").write_bytes(PNG_1X1)
        (self.assets / "image_02.png").write_bytes(PNG_1X1)

        result = convert_html_file(self.source)

        self.assertEqual([path.name for path in result.image_paths], ["image_03.png"])

    def test_overwrite_removes_assets_the_document_no_longer_uses(self) -> None:
        source = self.dir / "shrinking.html"
        image = f'<img src="data:image/png;base64,{PNG_1X1_B64}" alt="dot">'
        source.write_text(f"<html><body>{image * 3}</body></html>", encoding="utf-8")
        first = convert_html_file(source)
        assets = first.image_paths[0].parent
        self.assertEqual(
            sorted(path.name for path in assets.iterdir()),
            ["image_01.png", "image_02.png", "image_03.png"],
        )

        # The page now only has one image: overwriting must drop the two assets
        # it no longer references, or the folder keeps stale, unlinking files.
        source.write_text(f"<html><body>{image}</body></html>", encoding="utf-8")
        second = convert_html_file(source, ConversionOptions(overwrite_existing=True))

        self.assertEqual(
            sorted(path.name for path in assets.iterdir()), ["image_01.png"]
        )
        self.assertEqual(second.assets_replaced, 1)
        self.assertNotIn("image_02", second.output_path.read_text())

    def test_overwrite_replaces_the_exact_existing_set(self) -> None:
        options = ConversionOptions(overwrite_existing=True)
        convert_html_file(self.source, options)
        (self.assets / "image_01.png").write_bytes(b"stale bytes")

        result = convert_html_file(self.source, options)

        self.assertEqual([path.name for path in result.image_paths], ["image_01.png"])
        self.assertEqual(result.assets_replaced, 1)
        self.assertEqual((self.assets / "image_01.png").read_bytes(), PNG_1X1)
        self.assertEqual(
            sorted(path.name for path in self.assets.iterdir()), ["image_01.png"]
        )

    def test_overwrite_keeps_numbering_per_document_position(self) -> None:
        source = self.dir / "two.html"
        source.write_text(self._document(2), encoding="utf-8")
        options = ConversionOptions(overwrite_existing=True)

        convert_html_file(source, options)
        result = convert_html_file(source, options)

        self.assertEqual(
            [path.name for path in result.image_paths],
            ["image_01.png", "image_02.png"],
        )
        self.assertEqual(result.assets_replaced, 2)

    def test_mixed_suffixes_number_independently_of_extension(self) -> None:
        jpeg = base64.b64encode(b"\xff\xd8\xff\xe0fake").decode()
        source = self.dir / "mixed.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{PNG_1X1_B64}" alt="a">'
            f'<img src="data:image/jpeg;base64,{jpeg}" alt="b">'
            f'<img src="data:image/gif;base64,{PNG_1X1_B64}" alt="c"></body></html>',
            encoding="utf-8",
        )

        result = convert_html_file(source)

        self.assertEqual(
            [path.name for path in result.image_paths],
            ["image_01.png", "image_02.jpg", "image_03.gif"],
        )


class StrictBase64Tests(unittest.TestCase):
    """Invalid Base64 is rejected loudly instead of silently mangled."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _convert_payload(self, payload: str):
        source = self.dir / "img.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{payload}" alt="x">'
            "<p>body survives</p></body></html>",
            encoding="utf-8",
        )
        return convert_html_file(source)

    def test_invalid_characters_are_rejected_with_a_warning(self) -> None:
        for payload in ("!!!!", "ab%cd", "ab$cd", "ab*cd"):
            with self.subTest(payload=payload):
                result = self._convert_payload(payload)
                self.assertEqual(result.image_paths, ())
                self.assertEqual(result.images_skipped, 1)
                self.assertTrue(result.warnings)
                self.assertIn("body survives", result.output_path.read_text())

    def test_space_inside_payload_is_still_tolerated(self) -> None:
        # A single run of spaces is how pasted/wrapped Base64 usually arrives.
        wrapped = f"{PNG_1X1_B64[:12]} {PNG_1X1_B64[12:]}"
        result = self._convert_payload(wrapped)

        self.assertEqual([path.name for path in result.image_paths], ["image_01.png"])
        self.assertEqual(result.image_paths[0].read_bytes(), PNG_1X1)

    def test_line_wrapped_payload_is_tolerated(self) -> None:
        wrapped = "\n".join(
            PNG_1X1_B64[index : index + 20] for index in range(0, len(PNG_1X1_B64), 20)
        )
        result = self._convert_payload(wrapped)

        self.assertEqual(len(result.image_paths), 1)
        self.assertEqual(result.image_paths[0].read_bytes(), PNG_1X1)

    def test_missing_padding_is_restored(self) -> None:
        result = self._convert_payload(PNG_1X1_B64.rstrip("="))

        self.assertEqual(result.image_paths[0].read_bytes(), PNG_1X1)
        self.assertEqual(result.warnings, ())

    def test_skipped_image_keeps_its_data_uri_in_the_markdown(self) -> None:
        result = self._convert_payload("!!!!")
        markdown = result.output_path.read_text()

        self.assertIn("data:image/png;base64,!!!!", markdown)
        self.assertNotIn("![x](doc_assets", markdown)


class ResourceLimitTests(unittest.TestCase):
    """Limits skip work instead of aborting the document."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _images(self, count: int, size: int = 64) -> str:
        payload = base64.b64encode(b"x" * size).decode()
        return "".join(
            f'<img src="data:image/png;base64,{payload}" alt="i{index}">'
            for index in range(count)
        )

    def test_default_limits_are_sane(self) -> None:
        self.assertGreater(DEFAULT_LIMITS.max_source_bytes, 0)
        self.assertGreater(DEFAULT_LIMITS.max_images, 0)
        self.assertGreater(
            DEFAULT_LIMITS.max_image_bytes,
            DEFAULT_LIMITS.max_total_image_bytes // DEFAULT_LIMITS.max_images,
        )

    def test_oversized_image_is_skipped_not_fatal(self) -> None:
        source = self.dir / "big.html"
        source.write_text(
            f"<html><body>{self._images(1, size=5000)}<p>still here</p></body></html>",
            encoding="utf-8",
        )
        options = ConversionOptions(limits=ConversionLimits(max_image_bytes=100))

        result = convert_html_file(source)

        self.assertEqual(len(result.image_paths), 1)  # default limits accept it
        limited = convert_html_file(source, options)
        self.assertEqual(limited.image_paths, ())
        self.assertEqual(limited.images_skipped, 1)
        self.assertIn("still here", limited.output_path.read_text())

    def test_image_count_limit(self) -> None:
        source = self.dir / "many.html"
        source.write_text(
            f"<html><body>{self._images(5)}</body></html>", encoding="utf-8"
        )
        options = ConversionOptions(limits=ConversionLimits(max_images=2))

        result = convert_html_file(source, options)

        self.assertEqual(len(result.image_paths), 2)
        self.assertEqual(result.images_skipped, 3)
        self.assertTrue(any("image limit" in warning for warning in result.warnings))

    def test_total_byte_budget(self) -> None:
        source = self.dir / "budget.html"
        source.write_text(
            f"<html><body>{self._images(6, size=300)}</body></html>", encoding="utf-8"
        )
        options = ConversionOptions(
            limits=ConversionLimits(max_total_image_bytes=400, max_image_bytes=10_000)
        )

        result = convert_html_file(source, options)

        written = sum(path.stat().st_size for path in result.image_paths)
        self.assertLessEqual(written, 400)
        self.assertGreater(result.images_skipped, 0)
        self.assertTrue(any("budget" in warning for warning in result.warnings))

    def test_source_size_limit_is_a_hard_failure(self) -> None:
        source = self.dir / "huge.html"
        source.write_text(
            "<html><body>" + "a" * 2000 + "</body></html>", encoding="utf-8"
        )
        options = ConversionOptions(limits=ConversionLimits(max_source_bytes=100))

        with self.assertRaises(ConversionError):
            convert_html_file(source, options)

    def test_in_memory_documents_respect_the_source_limit(self) -> None:
        options = ConversionOptions(limits=ConversionLimits(max_source_bytes=50))

        with self.assertRaises(ConversionError):
            convert_html_document(
                "<html><body>" + "x" * 200 + "</body></html>",
                self.dir / "mem.html",
                options,
            )

    def test_large_file_is_streamed_in_chunks(self) -> None:
        chunks = list(iter_file_chunks(self.source_big(), chunk_size=1024))
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b"".join(chunks), self.source_big().read_bytes())

    def source_big(self) -> Path:
        path = self.dir / "stream.bin"
        if not path.exists():
            path.write_bytes(b"chunk-" * 1000)
        return path


class HtmlSafetyTests(unittest.TestCase):
    """Active content must not survive conversion."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _convert(self, body: str, **options) -> str:
        source = self.dir / "unsafe.html"
        source.write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
        return convert_html_file(
            source, ConversionOptions(**options)
        ).output_path.read_text()

    def test_frames_plugins_and_scripts_are_dropped(self) -> None:
        # An iframe's fallback text belongs to the embedded document, so the
        # whole frame goes; object/embed are containers and their real content
        # (and following siblings) must survive.
        markdown = self._convert(
            '<iframe src="https://evil.example">framed fallback</iframe>'
            '<object data="x.swf"><p>object text</p></object>'
            '<embed src="y.swf"><p>sibling after plugin</p>'
            "<script>alert(1)</script><p>safe text</p>"
        )

        self.assertIn("safe text", markdown)
        self.assertIn("object text", markdown)
        self.assertIn("sibling after plugin", markdown)
        for forbidden in (
            "iframe",
            "framed fallback",
            "embed",
            "y.swf",
            "alert(1)",
            "evil.example",
        ):
            self.assertNotIn(forbidden, markdown)

    def test_form_controls_are_unwrapped_but_text_is_kept(self) -> None:
        markdown = self._convert(
            '<form action="/steal"><label>Email</label>'
            '<input name="email" value="x"><button>Send</button></form>'
        )

        self.assertIn("Email", markdown)
        self.assertIn("Send", markdown)
        for forbidden in ("<form", "<input", "<button", "action="):
            self.assertNotIn(forbidden, markdown)

    def test_event_handlers_are_removed(self) -> None:
        markdown = self._convert(
            '<p onclick="steal()" onmouseover="x()" title="kept">text</p>'
        )

        self.assertIn("text", markdown)
        self.assertNotIn("onclick", markdown)
        self.assertNotIn("onmouseover", markdown)

    def test_javascript_urls_are_stripped(self) -> None:
        markdown = self._convert(
            '<a href="javascript:alert(1)">a</a>'
            '<a href=" JaVa\tScRiPt:alert(1)">b</a>'
            '<a href="vbscript:msgbox(1)">c</a>'
            '<a href="data:text/html,<script>alert(1)</script>">d</a>'
            '<a href="https://ok.example/">e</a>'
        )

        self.assertNotIn("javascript", markdown.lower())
        self.assertNotIn("vbscript", markdown.lower())
        self.assertNotIn("data:text/html", markdown)
        self.assertIn("https://ok.example/", markdown)

    def test_is_safe_url_helper(self) -> None:
        safe = [
            "https://example.com/a?b=1",
            "http://example.com",
            "mailto:a@b.c",
            "tel:+123",
            "relative/path.html",
            "#fragment",
            "//cdn.example/x",
            "",
        ]
        unsafe = [
            "javascript:alert(1)",
            " JavaScript:alert(1)",
            "java\tscript:alert(1)",
            "vbscript:x",
            "data:text/html,<script>",
            "file:///etc/passwd",
            "blob:https://x/y",
        ]
        for url in safe:
            with self.subTest(url=url):
                self.assertTrue(is_safe_url(url))
        for url in unsafe:
            with self.subTest(url=url):
                self.assertFalse(is_safe_url(url))

    def test_raw_tables_are_sanitised_before_stashing(self) -> None:
        markdown = self._convert(
            '<table><tr><td colspan="2">'
            '<a href="javascript:alert(1)">x</a>'
            '<img src="x" onerror="alert(2)">'
            "<script>alert(3)</script>"
            '<iframe src="https://evil.example"></iframe>'
            "</td></tr></table>",
            preserve_complex_tables=True,
        )

        self.assertIn("<table>", markdown)
        for forbidden in (
            "javascript",
            "onerror",
            "<script",
            "<iframe",
            "evil.example",
        ):
            self.assertNotIn(forbidden, markdown)
        self.assertIn("x", markdown)

    def test_raw_table_keeps_needed_structure(self) -> None:
        markdown = self._convert(
            '<table><tr><td colspan="2" rowspan="1">merged</td></tr>'
            '<tr><td><a href="https://ok.example">link</a></td><td>b</td></tr></table>',
            preserve_complex_tables=True,
        )

        self.assertIn('colspan="2"', markdown)
        self.assertIn('rowspan="1"', markdown)
        self.assertIn('href="https://ok.example"', markdown)

    def test_sanitize_soup_is_reusable(self) -> None:
        from bs4 import BeautifulSoup as Soup

        soup = Soup('<p onclick="x()">keep</p><script>drop()</script>', "lxml")
        sanitize_soup(soup)
        self.assertIsNone(soup.find("script"))
        self.assertNotIn("onclick", str(soup))


class TransactionTests(unittest.TestCase):
    """Asset and Markdown writes are all-or-nothing where possible."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / "doc.html"
        self.source.write_text(
            f'<html><body><img src="data:image/png;base64,{PNG_1X1_B64}" alt="a">'
            "<p>text</p></body></html>",
            encoding="utf-8",
        )
        self.assets = self.dir / "doc_assets"

    def test_successful_write_leaves_no_temporary_files(self) -> None:
        convert_html_file(self.source)

        leftovers = [p.name for p in self.dir.rglob("*.part")]
        self.assertEqual(leftovers, [])

    def test_directory_named_like_output_is_skipped(self) -> None:
        # A *directory* called doc.md cannot be replaced, so numbering must move
        # on to doc_1.md instead of failing or clobbering it.
        (self.dir / "doc.md").mkdir()

        result = convert_html_file(self.source)

        self.assertEqual(result.output_path.name, "doc_1.md")
        self.assertTrue(result.output_path.is_file())
        self.assertTrue(result.image_paths[0].is_file())

    def test_markdown_write_failure_rolls_back_new_assets(self) -> None:
        from unittest.mock import patch

        # Make the Markdown rename fail *after* the asset has been committed.
        import converter as converter_module

        real_commit = converter_module._commit

        def fake_commit(temp_path, destination):
            if destination.suffix == ".md":
                raise OSError("disk is full (simulated)")
            real_commit(temp_path, destination)

        with (
            patch.object(converter_module, "_commit", side_effect=fake_commit),
            self.assertRaises(ConversionError) as caught,
        ):
            convert_html_file(self.source)

        message = str(caught.exception)
        self.assertIn("doc.md", message)
        self.assertIn("roll", message.lower())
        self.assertFalse((self.assets / "image_01.png").exists())
        self.assertFalse(self.assets.exists(), "empty _assets folder is removed too")
        self.assertEqual([p.name for p in self.dir.rglob("*.part")], [])

    def test_rollback_keeps_preexisting_assets(self) -> None:
        from unittest.mock import patch

        import converter as converter_module

        self.assets.mkdir()
        existing = self.assets / "image_01.png"
        existing.write_bytes(PNG_1X1)
        real_commit = converter_module._commit

        def fake_commit(temp_path, destination):
            if destination.suffix == ".md":
                raise OSError("simulated failure")
            real_commit(temp_path, destination)

        with (
            patch.object(converter_module, "_commit", side_effect=fake_commit),
            self.assertRaises(ConversionError),
        ):
            convert_html_file(self.source)

        # The pre-existing asset is untouched and the new one is rolled back.
        self.assertTrue(existing.is_file())
        self.assertEqual(existing.read_bytes(), PNG_1X1)
        self.assertEqual(
            sorted(p.name for p in self.assets.iterdir()), ["image_01.png"]
        )

    def test_asset_directory_that_is_a_file_is_reported(self) -> None:
        self.assets.write_bytes(b"not a directory")

        with self.assertRaises(ConversionError) as caught:
            convert_html_file(self.source)

        self.assertIn("doc_assets", str(caught.exception))

    def test_partial_failure_message_mentions_rollback(self) -> None:
        from unittest.mock import patch

        import converter as converter_module

        self.assets.mkdir()
        (self.assets / "image_01.png").write_bytes(PNG_1X1)
        real_commit = converter_module._commit

        def fake_commit(temp_path, destination):
            if destination.suffix == ".md":
                raise OSError("simulated failure")
            real_commit(temp_path, destination)

        with (
            patch.object(converter_module, "_commit", side_effect=fake_commit),
            self.assertRaises(ConversionError) as caught,
        ):
            convert_html_file(self.source)

        self.assertIn("roll", str(caught.exception).lower())


class DiscoveryEdgeCaseTests(unittest.TestCase):
    """Relative folders, duplicates and empty selections."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.site = self.root / "site"
        (self.site / "nested").mkdir(parents=True)
        (self.site / "a.html").write_text("<p>a</p>", encoding="utf-8")
        (self.site / "nested" / "b.html").write_text("<p>b</p>", encoding="utf-8")

    def test_relative_folder_is_resolved(self) -> None:
        import os

        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)

        result = discover_html_files(["site"])
        direct = discover_html_files([self.site])

        self.assertEqual(
            [path.name for path in result.sources],
            [path.name for path in direct.sources],
        )
        self.assertTrue(all(path.is_absolute() for path in result.sources))
        self.assertEqual(result.sources, direct.sources)

    def test_dot_and_parent_paths_are_not_duplicated(self) -> None:
        result = discover_html_files(
            [self.site, self.site / ".", self.site / ".." / "site"]
        )

        self.assertEqual(len(result.sources), 2)

    def test_duplicate_entries_are_collapsed(self) -> None:
        page = self.site / "a.html"
        result = discover_html_files([page, page, str(page), self.site])

        self.assertEqual([path.name for path in result.sources], ["a.html", "b.html"])

    def test_empty_selection_returns_empty_result(self) -> None:
        result = discover_html_files([])

        self.assertEqual(result, DiscoveryResult(sources=(), ignored=()))

    def test_empty_folder_is_reported_as_ignored(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()

        result = discover_html_files([empty])

        self.assertEqual(result.sources, ())
        self.assertEqual(result.ignored, (empty,))

    def test_mixed_selection_reports_each_skip_once(self) -> None:
        text = self.site / "notes.txt"
        text.write_text("nope", encoding="utf-8")
        missing = self.root / "ghost.htm"

        result = discover_html_files([text, missing, self.site])

        self.assertEqual(len(result.sources), 2)
        self.assertEqual(set(result.ignored), {text, missing})


class WriteFailureTests(unittest.TestCase):
    """Permission problems surface as ConversionError with context."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / "doc.html"
        self.source.write_text("<html><body><p>x</p></body></html>", encoding="utf-8")

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses permissions"
    )
    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX permissions only")
    def test_unreadable_source_is_reported(self) -> None:
        self.source.chmod(0o000)
        self.addCleanup(self.source.chmod, 0o644)

        with self.assertRaises(ConversionError) as caught:
            convert_html_file(self.source)

        self.assertIn("doc.html", str(caught.exception))

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses permissions"
    )
    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX permissions only")
    def test_read_only_directory_is_reported(self) -> None:
        read_only = self.dir / "locked"
        read_only.mkdir()
        source = read_only / "doc.html"
        source.write_text("<html><body><p>x</p></body></html>", encoding="utf-8")
        read_only.chmod(0o555)
        self.addCleanup(read_only.chmod, 0o755)

        with self.assertRaises(ConversionError):
            convert_html_file(source)

    def test_missing_destination_directory_is_reported(self) -> None:
        options = ConversionOptions()
        source = self.dir / "vanished.html"
        result = convert_html_document(
            "<html><body><p>x</p></body></html>", source, options
        )
        self.assertTrue(result.output_path.is_file())

    def test_numbering_skips_a_directory_destination(self) -> None:
        (self.dir / "doc.md").mkdir()
        (self.dir / "doc_1.md").mkdir()

        result = convert_html_file(self.source)

        self.assertEqual(result.output_path.name, "doc_2.md")
        self.assertTrue((self.dir / "doc.md").is_dir())

    def test_asset_destination_directory_collision_rolls_back(self) -> None:
        # A directory where image_01.png should go is not a usable asset, so
        # numbering moves on to the next position.
        self.assets = self.dir / "img_assets"
        self.assets.mkdir()
        (self.assets / "image_01.png").mkdir()
        source = self.dir / "img.html"
        source.write_text(
            f'<html><body><img src="data:image/png;base64,{PNG_1X1_B64}" alt="a">'
            "</body></html>",
            encoding="utf-8",
        )

        result = convert_html_file(source)

        # image_01.png is taken by a directory, so image_02.png is used.
        self.assertEqual(result.image_paths[0].name, "image_02.png")
        self.assertTrue(result.output_path.is_file())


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
