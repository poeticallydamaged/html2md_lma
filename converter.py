"""Pure-Python HTML -> Markdown conversion pipeline.

This module deliberately contains **no Qt/GUI imports** so the conversion logic
can be exercised from tests, scripts or any future front-end.

The pipeline has three stages:

1. Parse & sanitise the HTML with BeautifulSoup/lxml (drop scripts, styles,
   comments and document metadata, optionally lift metadata into YAML
   frontmatter).
2. Handle images (decode Base64 ``data:`` URIs into an ``_assets`` folder next
   to the source file, leaving remote/relative URLs untouched) and preserve
   complex tables as raw HTML.
3. Convert to Markdown with markdownify and post-process the result
   (code-fence aware whitespace cleanup).

Typical use::

    from converter import ConversionOptions, convert_html_file

    result = convert_html_file("report.html", ConversionOptions())
    print(result.output_path)
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from markdownify import ATX, BACKSLASH, MarkdownConverter

__all__ = [
    "SUPPORTED_SUFFIXES",
    "ConversionError",
    "ConversionOptions",
    "ConversionResult",
    "DiscoveryResult",
    "UnsupportedFileError",
    "convert_html_document",
    "convert_html_file",
    "discover_html_files",
    "is_supported",
    "postprocess_markdown",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: File suffixes (lower-case) accepted as HTML input.
SUPPORTED_SUFFIXES: Final[frozenset[str]] = frozenset({".html", ".htm"})

#: Elements removed before conversion; they carry no readable content.
_STRIPPED_TAGS: Final[tuple[str, ...]] = (
    "head",
    "script",
    "style",
    "noscript",
    "template",
    "link",
    "base",
    "meta",
)

#: MIME subtype -> file extension for extracted images.
_MIME_TO_SUFFIX: Final[dict[str, str]] = {
    "png": ".png",
    "apng": ".png",
    "jpeg": ".jpg",
    "jpg": ".jpg",
    "pjpeg": ".jpg",
    "gif": ".gif",
    "webp": ".webp",
    "avif": ".avif",
    "bmp": ".bmp",
    "x-icon": ".ico",
    "vnd.microsoft.icon": ".ico",
    "svg+xml": ".svg",
    "tiff": ".tiff",
}

#: Matches ``data:image/<subtype>[;params];base64,<payload>``.
_DATA_URI_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^data:image/(?P<subtype>[\w.+-]+)(?P<params>(?:;[^;,]*)*);base64,(?P<payload>.*)$",
    re.IGNORECASE | re.DOTALL,
)

#: Strips a ``language-xyz`` / ``lang-xyz`` class down to ``xyz``.
_CODE_LANGUAGE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?:language|lang)-([\w#+.-]+)$", re.IGNORECASE
)

#: Block-level elements that make a table "complex" (cannot be represented
#: faithfully in GFM).
_TABLE_BLOCK_TAGS: Final[tuple[str, ...]] = (
    "address",
    "article",
    "aside",
    "blockquote",
    "details",
    "div",
    "dl",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "ul",
)

#: Placeholder used while converting; deliberately plain alphanumerics so that
#: markdownify never escapes or wraps it. ``H2MRAWTABLE<index>X``.
_RAW_TABLE_TOKEN_TEMPLATE: Final[str] = "H2MRAWTABLE{}X"
_RAW_TABLE_TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"H2MRAWTABLE(?P<index>\d+)X"
)

#: Matches an opening/closing Markdown fenced code block.
_FENCE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<info>.*)$"
)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


class ConversionError(Exception):
    """Raised when a document cannot be converted."""


class UnsupportedFileError(ConversionError):
    """Raised when the input file is not an ``.html``/``.htm`` file."""


@dataclass(frozen=True)
class ConversionOptions:
    """User-selectable behaviour for one conversion run.

    The defaults mirror the checkboxes of the desktop application.
    """

    extract_base64_images: bool = True
    overwrite_existing: bool = False
    add_frontmatter: bool = False
    preserve_complex_tables: bool = True


@dataclass(frozen=True)
class ConversionResult:
    """Outcome of converting a single document."""

    source: Path
    output_path: Path
    image_paths: tuple[Path, ...] = ()
    warnings: tuple[str, ...] = ()
    frontmatter_added: bool = False
    raw_tables_preserved: int = 0


@dataclass(frozen=True)
class DiscoveryResult:
    """Files found by :func:`discover_html_files`.

    ``sources`` holds the HTML files to convert (deduplicated, absolute and in
    deterministic order); ``ignored`` holds paths that were skipped because
    they are missing or not HTML files.
    """

    sources: tuple[Path, ...]
    ignored: tuple[Path, ...]


# ---------------------------------------------------------------------------
# Discovery helpers
# ---------------------------------------------------------------------------


def is_supported(path: str | Path) -> bool:
    """Return ``True`` when *path* looks like an HTML file we can convert."""

    return Path(path).suffix.lower() in SUPPORTED_SUFFIXES


def discover_html_files(paths: Iterable[str | Path]) -> DiscoveryResult:
    """Expand files and folders into a list of HTML files.

    Folders are searched recursively. Unsupported or missing paths are
    reported through :attr:`DiscoveryResult.ignored` instead of raising.
    """

    sources: list[Path] = []
    ignored: list[Path] = []
    seen: set[Path] = set()

    def _add(candidate: Path) -> None:
        try:
            resolved = candidate.resolve()
        except OSError:
            ignored.append(candidate)
            return
        if resolved in seen:
            return
        seen.add(resolved)
        sources.append(resolved)

    for raw_path in paths:
        path = Path(raw_path).expanduser()
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and is_supported(child):
                    _add(child)
        elif path.is_file() and is_supported(path):
            _add(path)
        else:
            ignored.append(path)

    return DiscoveryResult(sources=tuple(sources), ignored=tuple(ignored))


# ---------------------------------------------------------------------------
# Stage 1: parsing, sanitising, frontmatter
# ---------------------------------------------------------------------------


def _parse_html(html: str | bytes) -> BeautifulSoup:
    """Parse HTML with lxml, letting BeautifulSoup detect the encoding.

    Passing raw bytes allows BeautifulSoup's UnicodeDammit to honour BOMs and
    ``<meta charset>`` declarations, which is more robust than guessing.
    """

    try:
        return BeautifulSoup(html, "lxml")
    except Exception as exc:  # pragma: no cover - parser availability issue
        raise ConversionError(f"Unable to parse HTML: {exc}") from exc


def _yaml_scalar(value: str) -> str:
    """Return *value* as a safe YAML scalar (double-quoted JSON string).

    JSON string escaping is a subset of YAML's double-quoted style, so colons,
    quotes, backslashes, tabs and Unicode all survive a round-trip.
    """

    return json.dumps(value, ensure_ascii=False)


def _normalise_whitespace(value: str) -> str:
    """Collapse runs of whitespace so multi-line HTML metadata stays one line."""

    return " ".join(value.split())


def _extract_frontmatter(soup: BeautifulSoup) -> str:
    """Build YAML frontmatter from ``<title>`` and ``<meta description>``.

    Returns an empty string when neither piece of metadata is present.
    """

    title_tag = soup.find("title")
    title = _normalise_whitespace(title_tag.get_text(" ")) if title_tag else ""

    description = ""
    for meta in soup.find_all("meta"):
        name = str(meta.get("name") or "").strip().lower()
        if name == "description":
            description = _normalise_whitespace(str(meta.get("content") or ""))
            break

    lines: list[str] = ["---"]
    if title:
        lines.append(f"title: {_yaml_scalar(title)}")
    if description:
        lines.append(f"description: {_yaml_scalar(description)}")
    lines.append("---")

    if len(lines) == 2:  # only the delimiters -> nothing to add
        return ""
    return "\n".join(lines)


def _sanitize(soup: BeautifulSoup) -> None:
    """Remove non-content elements and all HTML comments in place."""

    for element in soup.find_all(_STRIPPED_TAGS):
        element.decompose()

    for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()


# ---------------------------------------------------------------------------
# Stage 2: images and tables
# ---------------------------------------------------------------------------


def _decode_data_uri(src: str) -> tuple[str, bytes] | None:
    """Decode a Base64 ``data:image/...`` URI.

    Returns ``(mime_subtype, payload)`` or ``None`` when *src* is not a
    Base64-encoded image data URI or cannot be decoded.
    """

    match = _DATA_URI_PATTERN.match(src.strip())
    if match is None:
        return None

    payload = re.sub(r"\s+", "", match.group("payload"))
    if not payload:
        return None

    # Tolerate missing padding, which frequently occurs in hand-written HTML.
    padding = (-len(payload)) % 4
    if padding:
        payload += "=" * padding

    try:
        decoded = base64.b64decode(payload, validate=False)
    except (binascii.Error, ValueError):
        return None
    if not decoded:
        return None

    return match.group("subtype").lower(), decoded


def _image_suffix(mime_subtype: str) -> str:
    """Map a MIME subtype to a file extension, defaulting to ``.png``."""

    return _MIME_TO_SUFFIX.get(mime_subtype, ".png")


def _extract_base64_images(
    soup: BeautifulSoup,
    assets_dir: Path,
    warnings: list[str],
) -> list[tuple[Path, bytes]]:
    """Find Base64 images, rewrite their ``src`` and return payloads to write.

    The ``_assets`` directory is only created by the caller when at least one
    image was found. Numbering is per document (``image_01``, ``image_02``...).
    A malformed payload is reported as a warning and left untouched.
    """

    images: list[tuple[Path, bytes]] = []
    counter = 0

    for img in soup.find_all("img"):
        src = img.get("src")
        if not isinstance(src, str) or not src.lower().startswith("data:"):
            continue

        decoded = _decode_data_uri(src)
        if decoded is None:
            if "base64" in src.lower():
                warnings.append(
                    "Skipped an image with a malformed Base64 data URI "
                    f"(alt={str(img.get('alt') or '')!r})"
                )
            continue

        mime_subtype, payload = decoded
        counter += 1
        suffix = _image_suffix(mime_subtype)
        filename = f"image_{counter:02d}{suffix}"
        target = assets_dir / filename
        images.append((target, payload))
        img["src"] = f"./{assets_dir.name}/{filename}"

    return images


def _is_complex_table(table: Tag) -> bool:
    """Return ``True`` if *table* cannot be represented faithfully in GFM."""

    for cell in table.find_all(["td", "th"]):
        if cell.has_attr("colspan") or cell.has_attr("rowspan"):
            return True

    for block in table.find_all(_TABLE_BLOCK_TAGS):
        if block.find_parent("table") is table:
            return True

    return False


def _stash_raw_tables(soup: BeautifulSoup) -> dict[str, str]:
    """Replace complex tables with placeholder tokens, returning their HTML.

    Only top-level tables are considered: any nested table lives inside an
    already preserved one.
    """

    raw_tables: dict[str, str] = {}

    for table in soup.find_all("table"):
        if table.find_parent("table") is not None:
            continue
        if not _is_complex_table(table):
            continue

        token = _RAW_TABLE_TOKEN_TEMPLATE.format(len(raw_tables))
        raw_tables[token] = str(table)
        table.replace_with(NavigableString(f"\n\n{token}\n\n"))

    return raw_tables


def _restore_raw_tables(markdown: str, raw_tables: dict[str, str]) -> str:
    """Substitute placeholder tokens with their original HTML."""

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        return raw_tables.get(token, token)

    return _RAW_TABLE_TOKEN_PATTERN.sub(_replace, markdown)


# ---------------------------------------------------------------------------
# Stage 3: Markdown conversion and clean-up
# ---------------------------------------------------------------------------


def _code_language(pre: Tag) -> str:
    """Read the language hint from ``<pre><code class="language-xyz">``."""

    candidates: list[Tag] = []
    code = pre.find("code")
    if isinstance(code, Tag):
        candidates.append(code)
    candidates.append(pre)

    for element in candidates:
        classes = element.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        for css_class in classes:
            match = _CODE_LANGUAGE_PATTERN.match(str(css_class).strip())
            if match:
                return match.group(1)
        data_language = element.get("data-language")
        if isinstance(data_language, str) and data_language.strip():
            return data_language.strip()

    return ""


class _HTML2MDConverter(MarkdownConverter):
    """markdownify tweaks for predictable, complete Markdown output."""

    def convert_td(self, el: Tag, text: str, parent_tags: set[str]) -> str:
        return self._convert_cell(el, text)

    def convert_th(self, el: Tag, text: str, parent_tags: set[str]) -> str:
        return self._convert_cell(el, text)

    @staticmethod
    def _convert_cell(el: Tag, text: str) -> str:
        """Render a table cell, escaping pipes that would break GFM tables."""

        cell = text.strip().replace("\n", " ")
        cell = cell.replace("|", r"\|")

        colspan = 1
        raw_colspan = el.get("colspan")
        if isinstance(raw_colspan, str) and raw_colspan.strip().isdigit():
            colspan = max(1, min(1000, int(raw_colspan)))
        return " " + cell + " |" * colspan

    def convert_img(self, el: Tag, text: str, parent_tags: set[str]) -> str:
        """Always emit an image; escape pipes inside table cells.

        markdownify's default drops images that live inside headings or table
        cells and replaces them with their alt text. Keeping the image is more
        faithful, and escaping ``|`` prevents broken GFM tables.
        """

        alt = str(el.get("alt") or "").replace("]", r"\]")
        src = str(el.get("src") or "")
        title = str(el.get("title") or "")
        title_part = ""
        if title:
            escaped_title = title.replace('"', r"\"")
            title_part = ' "' + escaped_title + '"'
        rendered = f"![{alt}]({src}{title_part})"

        if el.find_parent("table") is not None:
            rendered = rendered.replace("|", r"\|")
        return rendered


def _to_markdown(soup: BeautifulSoup) -> str:
    """Run markdownify with ATX headings, fenced code and ``\\`` line breaks."""

    converter = _HTML2MDConverter(
        heading_style=ATX,
        newline_style=BACKSLASH,
        bullets="-",
        autolinks=True,
        code_language_callback=_code_language,
        escape_asterisks=True,
        escape_underscores=True,
        escape_misc=False,
    )
    return converter.convert_soup(soup)


def postprocess_markdown(markdown: str) -> str:
    """Clean up converted Markdown without touching fenced code blocks.

    * normalises line endings to ``\\n``
    * strips trailing whitespace from prose lines (hard breaks use ``\\``)
    * collapses runs of blank lines outside code fences to a single blank line
    * trims leading/trailing blank lines and ends with exactly one newline
    """

    text = markdown.replace("\r\n", "\n").replace("\r", "\n")

    lines: list[str] = []
    fence_marker = ""
    in_fence = False

    for line in text.split("\n"):
        if in_fence:
            lines.append(line)
            closing = _FENCE_PATTERN.match(line)
            if (
                closing is not None
                and closing.group("fence")[0] == fence_marker[0]
                and len(closing.group("fence")) >= len(fence_marker)
                and not closing.group("info").strip()
            ):
                in_fence = False
            continue

        opening = _FENCE_PATTERN.match(line)
        if opening is not None:
            in_fence = True
            fence_marker = opening.group("fence")
            lines.append(line.rstrip())
            continue

        cleaned = line.rstrip()
        if not cleaned:
            if lines and lines[-1] == "":
                continue
            lines.append("")
        else:
            lines.append(cleaned)

    # Drop leading/trailing blank lines while keeping the document's content.
    while lines and lines[0] == "":
        lines.pop(0)
    while lines and lines[-1] == "":
        lines.pop()

    return "\n".join(lines) + "\n" if lines else ""


# ---------------------------------------------------------------------------
# Output path helpers
# ---------------------------------------------------------------------------


def _resolve_output_path(output_path: Path, overwrite: bool) -> Path:
    """Return the path to write, auto-incrementing unless overwriting."""

    if overwrite or not output_path.exists():
        return output_path

    counter = 1
    while True:
        candidate = output_path.with_name(f"{output_path.stem}_{counter}.md")
        if not candidate.exists():
            return candidate
        counter += 1


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def convert_html_file(
    source: str | Path,
    options: ConversionOptions | None = None,
) -> ConversionResult:
    """Convert a single ``.html``/``.htm`` file to Markdown.

    The ``.md`` file is written next to the source file. Raises
    :class:`UnsupportedFileError` for non-HTML input and
    :class:`ConversionError` when the file is missing or unreadable.
    """

    path = Path(source).expanduser()
    if not is_supported(path):
        raise UnsupportedFileError(f"Not an HTML file: {path}")
    if not path.is_file():
        raise ConversionError(f"File not found: {path}")

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConversionError(f"Could not read {path.name}: {exc}") from exc

    return convert_html_document(raw, path, options)


def convert_html_document(
    html: str | bytes,
    source_path: str | Path,
    options: ConversionOptions | None = None,
) -> ConversionResult:
    """Convert an in-memory HTML document and write the Markdown file.

    *source_path* determines the output location: the Markdown file is written
    next to it (and Base64 images go to ``<source_stem>_assets`` beside it).
    """

    opts = options or ConversionOptions()
    source = Path(source_path).expanduser()
    warnings: list[str] = []

    soup = _parse_html(html)

    frontmatter = _extract_frontmatter(soup) if opts.add_frontmatter else ""
    _sanitize(soup)

    output_path = _resolve_output_path(
        source.with_suffix(".md"), opts.overwrite_existing
    )
    assets_dir = source.parent / f"{source.stem}_assets"

    images: list[tuple[Path, bytes]] = []
    if opts.extract_base64_images:
        images = _extract_base64_images(soup, assets_dir, warnings)

    raw_tables: dict[str, str] = {}
    if opts.preserve_complex_tables:
        raw_tables = _stash_raw_tables(soup)

    markdown = _to_markdown(soup)
    markdown = postprocess_markdown(markdown)
    if raw_tables:
        markdown = postprocess_markdown(_restore_raw_tables(markdown, raw_tables))

    if frontmatter:
        markdown = postprocess_markdown(f"{frontmatter}\n\n{markdown}")

    if not markdown:
        markdown = "\n"

    try:
        if images:
            assets_dir.mkdir(parents=True, exist_ok=True)
            for target, payload in images:
                target.write_bytes(payload)
        output_path.write_text(markdown, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ConversionError(f"Could not write {output_path.name}: {exc}") from exc

    return ConversionResult(
        source=source,
        output_path=output_path,
        image_paths=tuple(target for target, _ in images),
        warnings=tuple(warnings),
        frontmatter_added=bool(frontmatter),
        raw_tables_preserved=len(raw_tables),
    )
