from __future__ import annotations

from bisect import bisect_right
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .document import KdlDocument

from .types import (
    CSTArgEntry,
    CSTDocument,
    CSTEntry,
    CSTIdentifier,
    CSTNode,
    CSTPropEntry,
    CSTTypeAnnotation,
    CSTValue,
    KDLParseError,
    Position,
    Span,
)


# KDL newline set (CRLF treated as single newline)
_NEWLINES: frozenset[str] = frozenset(
    {"\n", "\r", "\u0085", "\u000b", "\u000c", "\u2028", "\u2029"}
)

# KDL unicode-space (excluding newlines)
_UNICODE_SPACES: frozenset[str] = frozenset(
    {
        "\u0009",
        "\u0020",
        "\u00a0",
        "\u1680",
        "\u2000",
        "\u2001",
        "\u2002",
        "\u2003",
        "\u2004",
        "\u2005",
        "\u2006",
        "\u2007",
        "\u2008",
        "\u2009",
        "\u200a",
        "\u202f",
        "\u205f",
        "\u3000",
    }
)
_UNICODE_SPACES_STR = "\t \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"

_DISALLOWED_IDENT_CHARS: frozenset[str] = frozenset('\\/(){};[]"=#')

# Bare identifiers that are reserved in KDL2 (must use # prefix or quotes)
_RESERVED_BARE_IDS: frozenset[str] = frozenset(
    {"true", "false", "null", "inf", "nan", "-inf"}
)

_NEWLINE_RE = re.compile(r"\r\n|[\n\r\u0085\u000b\u000c\u2028\u2029]")
_DISALLOWED_RE = re.compile(
    r"[\x00-\x08\x0e-\x1f\x7f\ud800-\udfff\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_BLOCK_COMMENT_SEARCH_RE = re.compile(r"/\*|\*/")


def _is_ident_continue(ch: str) -> bool:
    if not ch:
        return False
    if ch in _DISALLOWED_IDENT_CHARS:
        return False
    if ch in _UNICODE_SPACES or ch in _NEWLINES:
        return False
    return True


def _build_line_starts(source: str) -> list[int]:
    return [0] + [m.end() for m in _NEWLINE_RE.finditer(source)]


_new_tuple = tuple.__new__


def offset_to_position(line_starts: list[int], offset: int) -> Position:
    line_idx = bisect_right(line_starts, offset) - 1
    if line_idx < 0:
        line_idx = 0
    return _new_tuple(
        Position, (offset, line_idx + 1, offset - line_starts[line_idx] + 1)
    )


_offset_to_position = offset_to_position


def _validate_source(source: str) -> None:
    m = _DISALLOWED_RE.search(source)
    bom_offset = source.find("\ufeff", 1)

    if bom_offset != -1 and (m is None or bom_offset < m.start()):
        pos = _offset_to_position(_build_line_starts(source), bom_offset)
        raise KDLParseError(
            "Disallowed literal BOM U+FEFF outside document start",
            line=pos.line,
            col=pos.column,
            code="bom-outside-start",
        )

    if m is not None:
        offset = m.start()
        pos = _offset_to_position(_build_line_starts(source), offset)
        cp = ord(source[offset])
        if 0xD800 <= cp <= 0xDFFF:
            raise KDLParseError(
                "Disallowed surrogate code point",
                line=pos.line,
                col=pos.column,
                code="surrogate-codepoint",
            )
        if (0x0000 <= cp <= 0x0008) or (0x000E <= cp <= 0x001F) or cp == 0x007F:
            raise KDLParseError(
                f"Disallowed control code point U+{cp:04X}",
                line=pos.line,
                col=pos.column,
                code="control-codepoint",
            )
        if (
            (0x200E <= cp <= 0x200F)
            or (0x202A <= cp <= 0x202E)
            or (0x2066 <= cp <= 0x2069)
        ):
            raise KDLParseError(
                f"Disallowed direction-control code point U+{cp:04X}",
                line=pos.line,
                col=pos.column,
                code="direction-control-codepoint",
            )
        raise KDLParseError(
            f"Disallowed code point U+{cp:04X}",
            line=pos.line,
            col=pos.column,
            code="control-codepoint",
        )


def _parse_int_like(raw: str, base: int) -> int:
    sign = 1
    s = raw
    if s[0] == "+":
        s = s[1:]
    elif s[0] == "-":
        sign = -1
        s = s[1:]

    s = s[2:]
    return sign * int(s.replace("_", ""), base)


def _parse_number(raw: str, group: str) -> int | float:
    if group == "NUM_HEX":
        return _parse_int_like(raw, 16)
    if group == "NUM_OCT":
        return _parse_int_like(raw, 8)
    if group == "NUM_BIN":
        return _parse_int_like(raw, 2)
    norm = raw.replace("_", "")
    if "." in norm or "e" in norm or "E" in norm:
        return float(norm)
    return int(norm)


_WS_ESCAPE_CLASS = r"[\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u0085\u000b\u000c\u2028\u2029]"
_ESCAPE_RE = re.compile(
    r"\\(?:([nrtbf\"\\s])|u\{([^}]*)\}|(" + _WS_ESCAPE_CLASS + r"+)|(u\{.*)|(.|$))",
    re.DOTALL,
)

_ESC_MAP = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
    '"': '"',
    "\\": "\\",
    "s": " ",
}


def _replace_escape(m: re.Match[str]) -> str:
    simple = m.group(1)
    if simple is not None:
        return _ESC_MAP[simple]

    hex_part = m.group(2)
    if hex_part is not None:
        if not (1 <= len(hex_part) <= 6) or not all(
            c in "0123456789abcdefABCDEF" for c in hex_part
        ):
            raise ValueError(f"Invalid \\u{{}} escape: \\u{{{hex_part}}}")
        cp = int(hex_part, 16)
        if 0xD800 <= cp <= 0xDFFF:
            raise ValueError(
                f"Surrogate code point U+{cp:04X} is not a valid Unicode scalar value"
            )
        if cp > 0x10FFFF:
            raise ValueError(
                f"Code point U+{cp:X} exceeds maximum Unicode scalar value U+10FFFF"
            )
        return chr(cp)

    ws = m.group(3)
    if ws is not None:
        return ""

    unterminated_u = m.group(4)
    if unterminated_u is not None:
        raise ValueError("Unterminated \\u{} escape sequence")

    other = m.group(5)
    if not other:
        raise ValueError("Unterminated escape sequence at end of string")
    raise ValueError(f"Invalid escape sequence: \\{other}")


def _decode_escape_body(body: str) -> str:
    """Decode KDL2 escape sequences in an already-stripped string body."""
    if "\\" not in body:
        return body
    return _ESCAPE_RE.sub(_replace_escape, body)


def _decode_quoted(raw: str) -> str:
    """Decode a quoted string. Raises ValueError for invalid escape sequences."""
    return _decode_escape_body(raw[1:-1])


def _count_trailing_backslashes(s: str) -> int:
    count = 0
    i = len(s) - 1
    while i >= 0 and s[i] == "\\":
        count += 1
        i -= 1
    return count


def _extract_prefix_from_closing_raw(raw: str) -> str:
    """Determine the indent prefix from the closing-delimiter line raw string.

    The prefix is all initial literal Unicode-whitespace characters.  Any
    whitespace-escape sequence (``\\<ws>`` or ``\\s``) that follows terminates
    the literal prefix region and is itself silently consumed.  Anything else
    on the closing line is an error.
    """
    rem = raw.lstrip(_UNICODE_SPACES_STR)
    if not rem:
        return raw

    prefix_len = len(raw) - len(rem)
    prefix = raw[:prefix_len]

    i = prefix_len
    while i < len(raw):
        if raw[i] == "\\":
            i += 1
            if i >= len(raw):
                raise ValueError("Unterminated escape on closing delimiter line")
            esc = raw[i]
            if esc in _UNICODE_SPACES or esc in _NEWLINES:
                while i < len(raw) and (
                    raw[i] in _UNICODE_SPACES or raw[i] in _NEWLINES
                ):
                    i += 1
            elif esc == "s":
                i += 1
            else:
                raise ValueError(
                    f"Non-whitespace escape on closing delimiter line: \\{esc!r}"
                )
        else:
            raise ValueError(
                f"Non-whitespace character on closing delimiter line: {raw[i]!r}"
            )
    return prefix


def _multiline_extract_prefix(
    lines: list[str], *, is_raw: bool
) -> tuple[str, list[str]]:
    """Return (prefix, content_lines) from the split lines of a multiline string body.

    The closing-delimiter's indentation defines the required prefix.
    Two cases:
    - Normal: the last element of *lines* is the closing-delimiter's line.
    - Escline-before-close: the second-to-last line ends with an odd number of
      backslashes (an escline), meaning its trailing ``\\`` + the following newline
      was consumed by the escline mechanism.  The "effective closing raw" is the
      content before that ``\\`` concatenated with the last line.  If that combined
      text is not purely whitespace, a ValueError is raised.
    """
    if not is_raw and len(lines) >= 2:
        n = _count_trailing_backslashes(lines[-2])
        if n % 2 == 1:
            effective_closing = lines[-2][:-1] + lines[-1]
            prefix = _extract_prefix_from_closing_raw(effective_closing)
            return prefix, lines[:-2]

    closing_raw = lines[-1]
    prefix = _extract_prefix_from_closing_raw(closing_raw)
    return prefix, lines[:-1]


def _multiline_resolve_esclines(lines: list[str]) -> list[str]:
    """Merge continuation lines created by esclines (lines ending with odd-count backslashes)."""
    result: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        n = _count_trailing_backslashes(line)
        if n % 2 == 1:
            merged = line[:-1]
            i += 1
            while i < len(lines):
                nxt = lines[i]
                n2 = _count_trailing_backslashes(nxt)
                if n2 % 2 == 1:
                    merged += nxt[:-1]
                    i += 1
                else:
                    merged += nxt
                    i += 1
                    break
            result.append(merged)
        else:
            result.append(line)
            i += 1
    return result


def _decode_multiline(content: str, *, is_raw: bool = False) -> str:
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\n"):
        text = text[1:]

    lines = text.split("\n")

    prefix, content_lines = _multiline_extract_prefix(lines, is_raw=is_raw)

    if not is_raw:
        logical_lines = _multiline_resolve_esclines(content_lines)
    else:
        logical_lines = content_lines

    result_lines: list[str] = []
    for line in logical_lines:
        if not line or not line.strip(_UNICODE_SPACES_STR):
            result_lines.append("")
        elif line.startswith(prefix):
            result_lines.append(line[len(prefix) :])
        else:
            raise ValueError(
                f"Content line does not match required prefix {prefix!r}: {line!r}"
            )
    result = "\n".join(result_lines)

    if not is_raw:
        result = _decode_escape_body(result)

    return result


class KDL2CSTParser:
    def parse(self, source: str) -> CSTDocument:
        from ._fast_cst_parser import parse_cst_fast

        return parse_cst_fast(source)


def parse(source: str) -> KdlDocument:
    """Parse a KDL 2.0 string into a mutable KdlDocument tree.

    Comments and slashdashed (``/-``) nodes/arguments/properties are
    discarded during parsing. Every returned ``KdlNode`` has its
    ``parent`` and ``document`` back-references wired automatically.

    For low-level source-span inspection of raw entries, use
    :class:`kdlquery.parser.KDL2CSTParser` instead.

    Args:
        source: A valid KDL 2.0 document string.

    Returns:
        A mutable :class:`KdlDocument` ready for querying, navigation,
        and serialization via :meth:`KdlDocument.to_kdl`.

    Raises:
        KDLParseError: If ``source`` violates KDL 2.0 syntax (inspect
            ``err.code`` and ``err.hint`` for structured diagnostics).
    """
    return _parse_fast(source)


from ._fast_parser import parse_fast as _parse_fast  # noqa: E402

__all__ = [
    "CSTArgEntry",
    "CSTDocument",
    "CSTEntry",
    "CSTIdentifier",
    "CSTNode",
    "CSTPropEntry",
    "CSTTypeAnnotation",
    "CSTValue",
    "KDL2CSTParser",
    "KDLParseError",
    "Position",
    "Span",
    "_build_line_starts",
    "_offset_to_position",
    "offset_to_position",
    "parse",
]
