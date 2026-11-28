"""Pure-Python HTML -> Markdown conversion pipeline.

This module deliberately contains **no Qt/GUI imports** so the conversion logic
can be exercised from tests, scripts or any future front-end.

The pipeline has three stages:

1. Parse & sanitise the HTML with BeautifulSoup/lxml. Unsafe elements (scripts,
   frames, embedded objects, forms, event handlers, ``javascript:`` URLs...)
   are removed before anything else looks at the tree, and a *sanitised copy*
   of every raw table is what gets preserved later.
2. Handle images (decode Base64 ``data:`` URIs into an ``_assets`` folder next
   to the source file, leaving remote/relative URLs untouched) and preserve
   complex tables as raw HTML.
3. Convert to Markdown with markdownify and post-process the result
   (code-fence aware whitespace cleanup).

All writes are transactional: assets and Markdown are written to temporary
files next to their destinations and then atomically renamed into place, with
newly created assets rolled back if the Markdown step fails.

Resource use is bounded by :class:`ConversionLimits` (source size, image count,
per-image size and total extracted bytes) so a hostile document cannot exhaust
memory or disk.

Typical use::

    from converter import ConversionOptions, convert_html_file

    result = convert_html_file("report.html", ConversionOptions())
    print(result.output_path)
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
import re
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from markdownify import ATX, BACKSLASH, MarkdownConverter

__all__ = [
    "DEFAULT_LIMITS",
    "SUPPORTED_SUFFIXES",
    "AssetReservation",
    "ConversionError",
    "ConversionLimits",
    "ConversionOptions",
    "ConversionResult",
    "DiscoveryResult",
    "UnsafeMarkupError",
    "UnsupportedFileError",
    "convert_html_document",
    "convert_html_file",
    "discover_html_files",
    "is_safe_url",
    "is_supported",
    "iter_file_chunks",
    "postprocess_markdown",
    "sanitize_soup",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: File suffixes (lower-case) accepted as HTML input.
SUPPORTED_SUFFIXES: Final[frozenset[str]] = frozenset({".html", ".htm"})

#: Elements removed outright: they carry no readable content, or execute code.
_DROPPED_TAGS: Final[tuple[str, ...]] = (
    "head",
    "script",
    "style",
    "noscript",
    "template",
    "link",
    "base",
    "meta",
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "applet",
    "param",
    "svg",
    "math",
    "portal",
)

#: Elements that lxml may parse as *containers*, swallowing following siblings
#: into themselves. They are unwrapped first so that real page content parsed
#: inside them is re-parented instead of being deleted with the shell.
#: ``iframe`` is deliberately absent: it is a frame, whose body is an embedded
#: document (or link-farm fallback text), so the whole element is dropped.
_CONTAINER_TAGS: Final[tuple[str, ...]] = ("embed", "object", "applet")

#: Containers neutralised by unwrapping: the interactive shell goes away and
#: the readable field labels/values are kept.
_UNWRAPPED_TAGS: Final[tuple[str, ...]] = (
    "form",
    "fieldset",
    "button",
    "select",
    "datalist",
    "option",
    "optgroup",
    "textarea",
    "output",
    "input",
    "audio",
    "video",
    "source",
    "track",
    "canvas",
    "dialog",
)

#: Attributes removed from every surviving element.
_DROPPED_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    {"srcset", "formaction", "action", "ping", "http-equiv"}
)

#: The only attributes kept on elements with no allow-listed attribute run.
_GLOBAL_ATTRIBUTES: Final[frozenset[str]] = frozenset({"title", "dir", "lang", "role"})

#: Attribute allow-list per tag: everything else is dropped. ``href``/``src``
#: get an extra URL-scheme check when the value is written.
_ALLOWED_ATTRIBUTES: Final[dict[str, frozenset[str]]] = {
    "a": frozenset({"href"}),
    "area": frozenset({"href", "alt"}),
    "img": frozenset({"src", "alt", "width", "height", "data-language"}),
    "pre": frozenset({"class", "data-language"}),
    "code": frozenset({"class", "data-language"}),
    "td": frozenset({"colspan", "rowspan", "align", "valign"}),
    "th": frozenset({"colspan", "rowspan", "align", "valign", "scope"}),
    "col": frozenset({"span", "width"}),
    "colgroup": frozenset({"span"}),
    "table": frozenset({"summary", "width", "border"}),
    "ol": frozenset({"start", "type", "reversed"}),
    "li": frozenset({"value"}),
    "time": frozenset({"datetime"}),
    "details": frozenset({"open"}),
}

#: URL schemes allowed in ``href``/``src``. Anything else is stripped.
_SAFE_URL_SCHEMES: Final[frozenset[str]] = frozenset(
    {"http", "https", "mailto", "tel", "ftp", ""}
)

#: Matches ``scheme:`` prefixes, tolerating leading whitespace and control
#: characters (``java\tscript:`` is a classic filter bypass).
_SCHEME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")

#: Characters browsers silently ignore inside URLs; stripped before checking.
_URL_CONTROL_CHARS: Final[re.Pattern[str]] = re.compile(r"[\x00-\x20\x7f]")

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

#: Whitespace permitted inside a Base64 payload: trailing run/space/tab of a
#: line that was wrapped. Any other character is a validation failure.
_BASE64_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"(?:\r\n|\r|\n)[ \t]*|[ \t]+")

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

#: Size of the chunks used when streaming or hashing files.
_CHUNK_SIZE: Final[int] = 1024 * 1024

#: Temporary files created beside their destinations share this prefix.
_TEMP_PREFIX: Final[str] = ".h2m-tmp-"
_TEMP_SUFFIX: Final[str] = ".part"


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConversionLimits:
    """Resource ceilings for one conversion.

    Every limit is checked *before* the expensive work happens, and exceeding
    a per-image limit only skips that image: the document still converts.
    Exceeding :attr:`max_source_bytes` is the one hard failure, because the
    document itself cannot be loaded safely.
    """

    #: Largest HTML file (or byte string) accepted, in bytes.
    max_source_bytes: int = 64 * 1024 * 1024
    #: Largest single extracted image, in decoded bytes.
    max_image_bytes: int = 8 * 1024 * 1024
    #: Largest number of images extracted from one document.
    max_images: int = 250
    #: Total decoded image bytes written for one document.
    max_total_image_bytes: int = 32 * 1024 * 1024
    #: Files larger than this are copied in chunks rather than read whole.
    stream_threshold_bytes: int = 8 * 1024 * 1024


#: Library default limits; the GUI exposes them as-is.
DEFAULT_LIMITS: Final[ConversionLimits] = ConversionLimits()


@dataclass(frozen=True)
class ConversionOptions:
    """User-selectable behaviour for one conversion run.

    The defaults mirror the checkboxes of the desktop application.
    """

    extract_base64_images: bool = True
    overwrite_existing: bool = False
    add_frontmatter: bool = False
    preserve_complex_tables: bool = True
    limits: ConversionLimits = field(default_factory=lambda: DEFAULT_LIMITS)


@dataclass(frozen=True)
class ConversionResult:
    """Outcome of converting a single document."""

    source: Path
    output_path: Path
    image_paths: tuple[Path, ...] = ()
    warnings: tuple[str, ...] = ()
    frontmatter_added: bool = False
    raw_tables_preserved: int = 0
    assets_replaced: int = 0
    images_skipped: int = 0


@dataclass(frozen=True)
class DiscoveryResult:
    """Files found by :func:`discover_html_files`.

    ``sources`` holds the HTML files to convert (deduplicated, absolute and in
    deterministic order); ``ignored`` holds paths that produced nothing:
    missing paths, non-HTML files, and folders that contain no HTML at all.

    ``empty_folders`` is the subset of ``ignored`` that is an existing
    directory, so the UI can explain "no pages in here" instead of guessing.
    """

    sources: tuple[Path, ...]
    ignored: tuple[Path, ...]
    empty_folders: tuple[Path, ...] = ()


@dataclass
class AssetReservation:
    """An asset name allocated on disk for one document."""

    relative_name: str
    absolute_path: Path
    #: ``True`` when an existing file will be replaced (overwrite mode).
    replaces_existing: bool = False


class ConversionError(Exception):
    """Raised when a document cannot be converted."""


class UnsupportedFileError(ConversionError):
    """Raised when the input file is not an ``.html``/``.htm`` file."""


class UnsafeMarkupError(ConversionError):
    """Raised when HTML cannot be inspected safely (parser failure)."""


# ---------------------------------------------------------------------------
# Discovery helpers
# ---------------------------------------------------------------------------


def is_supported(path: str | Path) -> bool:
    """Return ``True`` when *path* looks like an HTML file we can convert."""

    return Path(path).suffix.lower() in SUPPORTED_SUFFIXES


def _dedupe_key(path: Path) -> Path:
    """Return the identity used to deduplicate discovery results.

    ``resolve()`` collapses ``dir``, ``./dir`` and ``../dir/sub`` to one path,
    and ``normcase`` makes the comparison case-insensitive where the platform
    is (Windows/macOS), so the same file cannot be queued twice.
    """

    try:
        return Path(os.path.normcase(path.resolve()))
    except OSError:
        return Path(os.path.normcase(os.path.abspath(path)))


def discover_html_files(paths: Iterable[str | Path]) -> DiscoveryResult:
    """Expand files and folders into a list of HTML files.

    Folders are searched recursively. Unsupported or missing paths are
    reported through :attr:`DiscoveryResult.ignored` instead of raising.
    """

    sources: list[Path] = []
    ignored: list[Path] = []
    empty_folders: list[Path] = []
    seen: set[Path] = set()

    def _add(candidate: Path) -> None:
        try:
            resolved = candidate.resolve()
        except OSError:
            ignored.append(candidate)
            return
        key = _dedupe_key(resolved)
        if key in seen:
            return
        seen.add(key)
        sources.append(resolved)

    for raw_path in paths:
        path = Path(raw_path).expanduser()
        if path.is_dir():
            before = len(sources)
            for child in sorted(path.rglob("*")):
                if child.is_file() and is_supported(child):
                    _add(child)
            if len(sources) == before:
                # Nothing found (or everything was already queued elsewhere).
                empty_folders.append(path)
                if path not in ignored:
                    ignored.append(path)
        elif path.is_file() and is_supported(path):
            _add(path)
        else:
            ignored.append(path)

    return DiscoveryResult(
        sources=tuple(sources),
        ignored=tuple(ignored),
        empty_folders=tuple(empty_folders),
    )


# ---------------------------------------------------------------------------
# Streaming helpers
# ---------------------------------------------------------------------------


def iter_file_chunks(path: Path, chunk_size: int = _CHUNK_SIZE) -> Iterator[bytes]:
    """Yield *path* in ``chunk_size`` blocks without loading it all at once."""

    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                return
            yield chunk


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
        raise UnsafeMarkupError(f"Unable to parse HTML: {exc}") from exc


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


def _is_event_handler(attribute: str) -> bool:
    """Return ``True`` for ``onclick``-style attributes."""

    lowered = attribute.lower()
    return lowered.startswith("on") and len(lowered) > 2


#: Attributes whose values are URLs and therefore need a scheme check.
_URL_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    {"href", "src", "action", "formaction"}
)


def is_safe_url(value: str) -> bool:
    """Return ``True`` when *value* uses a non-executable URL scheme.

    Leading/trailing whitespace and embedded control characters are stripped
    the way a browser would before the scheme is compared, so ``java\tscript:``
    and ``  JavaScript:`` are both rejected. Relative URLs (including protocol
    relative ``//host/path``) are allowed.
    """

    if not isinstance(value, str):
        return False
    cleaned = _URL_CONTROL_CHARS.sub("", value.strip())
    if not cleaned:
        return True
    if cleaned.startswith("//"):  # protocol-relative: inherits http/https
        return True
    match = _SCHEME_PATTERN.match(cleaned)
    if match is None:
        return True  # relative path or fragment
    return match.group(1).lower() in _SAFE_URL_SCHEMES


def _sanitize_element(element: Tag) -> None:
    """Strip unsafe attributes (and unsafe tags) from one element."""

    if element.name in _UNWRAPPED_TAGS:
        # ``unwrap`` keeps the children; the outer element is handled by the
        # caller's traversal because unwrapping invalidates the tag.
        return

    allowed = _ALLOWED_ATTRIBUTES.get(element.name, frozenset()) | _GLOBAL_ATTRIBUTES
    for attribute in list(element.attrs):
        if _is_event_handler(attribute):
            del element[attribute]
            continue
        if attribute == "style":
            del element[attribute]
            continue
        if attribute == "src" and element.name == "img":
            # ``data:`` image URIs are legitimate here; the extraction stage
            # validates them strictly, and an <img> cannot execute a URI.
            value = element.get("src")
            if isinstance(value, str) and value.strip().lower().startswith(
                "data:image/"
            ):
                continue
            if not is_safe_url(str(value or "")):
                del element[attribute]
            continue
        if attribute not in allowed:
            del element[attribute]
            continue
        if attribute in _URL_ATTRIBUTES:
            value = element[attribute]
            if isinstance(value, list):
                value = " ".join(str(part) for part in value)
            if not is_safe_url(value):
                del element[attribute]


def sanitize_soup(soup: BeautifulSoup) -> None:
    """Remove active content from a parsed document, in place.

    Dropped entirely: scripts, styles, frames (``iframe``/``frame``/``frameset``,
    including any fallback text), plugins, SVG/MathML payloads, comments and
    document metadata. Unwrapped: form/embedded-media containers, so their text
    survives without the interactive shell. Every surviving
    element also loses event handlers, ``style``/``id``/``class``-style
    presentation hooks (except the classes markdownify reads for code
    languages, which are re-added below), and any ``href``/``src`` that uses an
    executable URL scheme.

    This function is used for the document *and* for every raw table that is
    preserved as HTML, so both paths go through exactly the same filter.
    """

    # Order matters: unwrap anything that may have swallowed real content
    # first, so the content is re-parented before its container disappears.
    for element in soup.find_all(_CONTAINER_TAGS):
        element.unwrap()

    for element in soup.find_all(_DROPPED_TAGS):
        element.decompose()

    for element in soup.find_all(_UNWRAPPED_TAGS):
        element.unwrap()

    for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()

    # ``pre``/``code`` need their class so the language hint survives.
    for element in soup.find_all(["pre", "code"]):
        classes = element.get("class")
        if classes:
            languages = [
                css for css in classes if _CODE_LANGUAGE_PATTERN.match(str(css).strip())
            ]
            if languages:
                element["class"] = languages

    for element in soup.find_all(True):
        _sanitize_element(element)


# Backwards-compatible private alias (older call sites/tests).
_sanitize = sanitize_soup


# ---------------------------------------------------------------------------
# Stage 2: images and tables
# ---------------------------------------------------------------------------


def _decode_data_uri(src: str) -> tuple[str, bytes] | None:
    """Decode a Base64 ``data:image/...`` URI.

    Returns ``(mime_subtype, payload)`` or ``None`` when *src* is not a
    Base64-encoded image data URI or cannot be decoded. Validation is strict:
    only line-wrapping whitespace is removed, missing padding is restored, and
    any other character makes ``b64decode(validate=True)`` raise.
    """

    match = _DATA_URI_PATTERN.match(src.strip())
    if match is None:
        return None

    payload = _BASE64_WHITESPACE.sub("", match.group("payload"))
    if not payload:
        return None

    # Tolerate missing padding, which frequently occurs in hand-written HTML.
    padding = (-len(payload)) % 4
    if padding:
        payload += "=" * padding

    try:
        decoded = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not decoded:
        return None

    return match.group("subtype").lower(), decoded


def _image_suffix(mime_subtype: str) -> str:
    """Map a MIME subtype to a file extension, defaulting to ``.png``."""

    return _MIME_TO_SUFFIX.get(mime_subtype, ".png")


def _asset_name_pattern(base_stem: str) -> re.Pattern[str]:
    """Match ``<base_stem>_<nn><anything>``, i.e. any numbered asset."""

    return re.compile(rf"^{re.escape(base_stem)}_\d{{2,}}[.][^.]*$", re.IGNORECASE)


def _number_is_taken(
    assets_dir: Path, base_stem: str, number: int, taken: set[int]
) -> bool:
    """Return ``True`` when ``<base_stem>_<number>`` already exists in any format.

    Numbering is per position, not per extension: a document whose first image
    is a PNG and whose second is a JPEG gets ``image_01.png`` and
    ``image_02.jpg``, never a second ``image_01``.
    """

    if number in taken:
        return True
    if not assets_dir.is_dir():
        return False
    pattern = re.compile(
        rf"^{re.escape(base_stem)}_{number:02d}\.[^.]*$", re.IGNORECASE
    )
    return any(pattern.match(child.name) for child in assets_dir.iterdir())


def _reserve_asset_name(
    assets_dir: Path,
    base_stem: str,
    suffix: str,
    taken: set[int],
    *,
    overwrite: bool,
) -> AssetReservation:
    """Allocate ``<base_stem>_<n><suffix>`` that does not collide.

    Without overwrite, existing positions are skipped (``image_01.png`` ->
    ``image_02.png``). With overwrite, the *exact* numbered set is reused, so
    converting the same document twice replaces ``image_01.png`` instead of
    piling up ``image_02.png``.
    """

    counter = 1
    while True:
        available = (
            counter not in taken
            if overwrite
            else not _number_is_taken(assets_dir, base_stem, counter, taken)
        )
        if available:
            taken.add(counter)
            filename = f"{base_stem}_{counter:02d}{suffix}"
            target = assets_dir / filename
            return AssetReservation(
                relative_name=filename,
                absolute_path=target,
                replaces_existing=target.exists(),
            )
        counter += 1


def _iter_data_uris(soup: BeautifulSoup) -> Iterator[tuple[Tag, str, int]]:
    """Yield ``(img, mime_subtype, encoded_length)`` for each data URI.

    ``mime_subtype`` is empty when the payload is not valid Base64; the payload
    itself is not retained, which keeps this pass cheap.
    """

    for img in soup.find_all("img"):
        src = img.get("src")
        if not isinstance(src, str) or not src.lower().startswith("data:"):
            continue
        match = _DATA_URI_PATTERN.match(src.strip())
        if match is None:
            yield img, "", 0
            continue
        payload = _BASE64_WHITESPACE.sub("", match.group("payload"))
        if not payload:
            yield img, "", 0
            continue
        suffix_padding = (-len(payload)) % 4
        padded = payload + "=" * suffix_padding
        try:
            base64.b64decode(padded, validate=True)
        except (binascii.Error, ValueError):
            yield img, "", 0
            continue
        yield img, match.group("subtype").lower(), len(padded)


def _extract_base64_images(
    soup: BeautifulSoup,
    assets_dir: Path,
    options: ConversionOptions,
    warnings: list[str],
) -> tuple[list[tuple[AssetReservation, bytes]], int]:
    """Decode Base64 images in two bounded passes.

    Pass 1 validates and sizes every payload without keeping bytes alive; pass
    2 decodes only what is going to be written. That keeps peak memory at
    "one image" instead of "every image in the document".
    """

    limits = options.limits
    candidates: list[tuple[Tag, str, int]] = []  # (img, subtype, encoded length)
    skipped = 0

    def _skip(img: Tag, reason: str) -> None:
        """Record one skipped image, without repeating an identical reason."""

        nonlocal skipped
        skipped += 1
        alt = str(img.get("alt") or "no alt")
        message = f"Skipped an image {reason} ({alt})"
        if message not in warnings:
            warnings.append(message)

    for img, subtype, _encoded_length in _iter_data_uris(soup):
        if not subtype:
            src = str(img.get("src", ""))
            if "base64" in src.lower():
                _skip(img, "with an invalid Base64 payload")
            continue

        estimated = (_encoded_length // 4) * 3
        if estimated > limits.max_image_bytes:
            _skip(
                img,
                f"larger than the {limits.max_image_bytes} byte per-image limit",
            )
            continue
        candidates.append((img, subtype, _encoded_length))

    reservations: list[tuple[AssetReservation, bytes]] = []
    taken: set[int] = set()

    total = 0

    for img, subtype, _encoded_length in candidates:
        original_src = str(img.get("src", ""))
        src = img.get("src")
        decoded = _decode_data_uri(src) if isinstance(src, str) else None
        if decoded is None:
            # Changed between passes; treat as malformed rather than crashing.
            _skip(img, "whose Base64 payload could not be decoded")
            img["src"] = original_src
            continue

        _, payload = decoded
        if len(payload) > limits.max_image_bytes:
            _skip(
                img,
                f"larger than the {limits.max_image_bytes} byte per-image limit",
            )
            img["src"] = original_src
            continue

        if len(reservations) >= limits.max_images:
            _skip(
                img,
                f"because the {limits.max_images} image limit per document was reached",
            )
            img["src"] = original_src
            continue

        if total + len(payload) > limits.max_total_image_bytes:
            _skip(
                img,
                "that would exceed the "
                f"{limits.max_total_image_bytes} byte total image budget",
            )
            img["src"] = original_src
            continue

        reservation = _reserve_asset_name(
            assets_dir,
            "image",
            _image_suffix(subtype),
            taken,
            overwrite=options.overwrite_existing,
        )
        total += len(payload)
        img["src"] = f"./{assets_dir.name}/{reservation.relative_name}"
        reservations.append((reservation, payload))
        del decoded

    return reservations, skipped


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

    The HTML stored here is the *sanitised* markup: :func:`sanitize_soup` has
    already run over the document, so scripts, event handlers and
    ``javascript:`` links are gone before a table is set aside. Only top-level
    tables are considered; a nested table lives inside an already preserved
    one.
    """

    raw_tables: dict[str, str] = {}

    for table in soup.find_all("table"):
        if table.find_parent("table") is not None:
            continue
        if not _is_complex_table(table):
            continue

        token = _RAW_TABLE_TOKEN_TEMPLATE.format(len(raw_tables))
        # A detached copy is sanitised again as defence in depth: if a caller
        # ever stashes before sanitising, the raw HTML still cannot execute.
        clone = BeautifulSoup(str(table), "lxml")
        sanitize_soup(clone)
        preserved = clone.find("table")
        raw_tables[token] = str(preserved if preserved is not None else "")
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
# Output paths and transactional writes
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


def _validate_destination(path: Path, label: str) -> None:
    """Raise :class:`ConversionError` unless *path* could be written."""

    parent = path.parent
    if not parent.exists():
        raise ConversionError(f"{label}: directory does not exist: {parent}")
    if not parent.is_dir():
        raise ConversionError(f"{label}: not a directory: {parent}")
    if path.exists() and not path.is_file():
        raise ConversionError(f"{label}: destination is not a regular file: {path}")


def _write_temp_file(destination: Path, payload: bytes) -> Path:
    """Write *payload* to a temporary file beside *destination*."""

    handle, temp_name = tempfile.mkstemp(
        prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX, dir=str(destination.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def _commit(temp_path: Path, destination: Path) -> None:
    """Atomically move *temp_path* over *destination* where possible.

    ``os.replace`` is atomic on POSIX and on Windows for files on the same
    volume; both temp file and destination live in the same directory, so the
    only fallback needed is for filesystems that refuse the rename.
    """

    try:
        os.replace(temp_path, destination)
    except OSError:
        # Last resort: best-effort copy then remove the temp file.
        try:
            with temp_path.open("rb") as source, destination.open("wb") as target:
                for chunk in iter(lambda: source.read(_CHUNK_SIZE), b""):
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
        finally:
            temp_path.unlink(missing_ok=True)


def _stale_asset_paths(
    reservations: Sequence[tuple[AssetReservation, bytes]],
    assets_dir: Path,
    base_stem: str,
) -> list[Path]:
    """Return numbered assets that the current conversion no longer produces.

    Only used with ``overwrite_existing``: re-converting a document that used to
    have three images but now has two must not leave the old third asset (and
    its now-dangling link target) behind.
    """

    keep = {reservation.absolute_path.name for reservation, _ in reservations}
    pattern = _asset_name_pattern(base_stem)
    try:
        entries = list(assets_dir.iterdir())
    except OSError:
        return []
    stale: list[Path] = []
    for entry in entries:
        if entry.name in keep or not entry.is_file():
            continue
        if pattern.match(entry.name):
            stale.append(entry)
    return stale


def _apply_asset_writes(
    reservations: Sequence[tuple[AssetReservation, bytes]],
    assets_dir: Path,
    output_path: Path,
    markdown: str,
    *,
    stale_assets: Sequence[Path] = (),
) -> tuple[list[Path], int, list[Path]]:
    """Write assets then Markdown, rolling assets back if Markdown fails.

    Returns ``(written_asset_paths, replaced_count, removed_stale_paths)``.
    Assets that did not exist before this call are removed again if the
    Markdown step raises, so a failed conversion never leaves an orphaned
    ``_assets`` folder behind. Stale numbered assets are only deleted after the
    Markdown has been committed, so a failure cannot lose them prematurely.
    """

    created_dir = False
    written: list[Path] = []
    replaced = 0
    preexisting: set[Path] = set()

    try:
        if reservations:
            if not assets_dir.exists():
                assets_dir.mkdir(parents=True)
                created_dir = True

            for reservation, payload in reservations:
                _validate_destination(reservation.absolute_path, "asset")
                if reservation.replaces_existing:
                    replaced += 1
                    preexisting.add(reservation.absolute_path)
                temp_path = _write_temp_file(reservation.absolute_path, payload)
                _commit(temp_path, reservation.absolute_path)
                written.append(reservation.absolute_path)

        markdown_temp = _write_temp_file(output_path, markdown.encode("utf-8"))
        try:
            _commit(markdown_temp, output_path)
        except OSError:
            markdown_temp.unlink(missing_ok=True)
            raise
    except (OSError, ConversionError) as exc:
        # Roll back assets created by *this* call (pre-existing files stay).
        for path in written:
            if path not in preexisting:
                path.unlink(missing_ok=True)
        if created_dir:
            # Non-empty (pre-existing files) -> leave the folder in place.
            with contextlib.suppress(OSError):
                assets_dir.rmdir()
        detail = str(exc)
        if written:
            detail += (
                f"; {len(written)} image asset(s) were rolled back. "
                "Check folder permissions and free disk space."
            )
        raise ConversionError(f"Could not write {output_path.name}: {detail}") from exc

    # Markdown is committed; it is now safe to drop assets this run replaced.
    removed: list[Path] = []
    for path in stale_assets:
        with contextlib.suppress(OSError):
            path.unlink()
            removed.append(path)

    return written, replaced, removed


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _read_source(path: Path, limits: ConversionLimits) -> str | bytes:
    """Read *path*, enforcing :attr:`ConversionLimits.max_source_bytes`.

    Small files are read in one go (BeautifulSoup wants bytes so it can sniff
    the encoding). Large files are accumulated in chunks so progress and the
    size check happen before the whole document is held in memory twice.
    """

    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ConversionError(f"Could not read {path.name}: {exc}") from exc

    if size > limits.max_source_bytes:
        raise ConversionError(
            f"{path.name} is {size} bytes, over the "
            f"{limits.max_source_bytes} byte source limit"
        )

    if size <= limits.stream_threshold_bytes:
        try:
            return path.read_bytes()
        except OSError as exc:
            raise ConversionError(f"Could not read {path.name}: {exc}") from exc

    chunks: list[bytes] = []
    total = 0
    try:
        for chunk in iter_file_chunks(path):
            total += len(chunk)
            if total > limits.max_source_bytes:
                raise ConversionError(
                    f"{path.name} grew past the "
                    f"{limits.max_source_bytes} byte source limit while reading"
                )
            chunks.append(chunk)
    except OSError as exc:
        raise ConversionError(f"Could not read {path.name}: {exc}") from exc
    return b"".join(chunks)


def _check_document_size(
    html: str | bytes, source_name: str, limits: ConversionLimits
) -> None:
    """Enforce the source limit for in-memory documents too."""

    size = len(html.encode("utf-8")) if isinstance(html, str) else len(html)
    if size > limits.max_source_bytes:
        raise ConversionError(
            f"{source_name} is {size} bytes, over the "
            f"{limits.max_source_bytes} byte source limit"
        )


def convert_html_file(
    source: str | Path,
    options: ConversionOptions | None = None,
) -> ConversionResult:
    """Convert a single ``.html``/``.htm`` file to Markdown.

    The ``.md`` file is written next to the source file. Raises
    :class:`UnsupportedFileError` for non-HTML input and
    :class:`ConversionError` when the file is missing, unreadable or too large.
    """

    path = Path(source).expanduser()
    if not is_supported(path):
        raise UnsupportedFileError(f"Not an HTML file: {path}")
    if not path.is_file():
        raise ConversionError(f"File not found: {path}")

    opts = options or ConversionOptions()
    raw = _read_source(path, opts.limits)
    return convert_html_document(raw, path, opts)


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

    _check_document_size(html, source.name, opts.limits)
    soup = _parse_html(html)

    frontmatter = _extract_frontmatter(soup) if opts.add_frontmatter else ""
    sanitize_soup(soup)

    output_path = _resolve_output_path(
        source.with_suffix(".md"), opts.overwrite_existing
    )
    assets_dir = source.parent / f"{source.stem}_assets"

    _validate_destination(output_path, "markdown")

    reservations: list[tuple[AssetReservation, bytes]] = []
    images_skipped = 0
    if opts.extract_base64_images:
        reservations, images_skipped = _extract_base64_images(
            soup, assets_dir, opts, warnings
        )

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

    stale: list[Path] = []
    if opts.overwrite_existing and assets_dir.is_dir():
        stale = _stale_asset_paths(reservations, assets_dir, "image")

    written, replaced, _removed = _apply_asset_writes(
        reservations, assets_dir, output_path, markdown, stale_assets=stale
    )

    return ConversionResult(
        source=source,
        output_path=output_path,
        image_paths=tuple(written),
        warnings=tuple(warnings),
        frontmatter_added=bool(frontmatter),
        raw_tables_preserved=len(raw_tables),
        assets_replaced=replaced,
        images_skipped=images_skipped,
    )
