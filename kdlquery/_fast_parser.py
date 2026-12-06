"""High-performance single-pass KDL 2.0 parser for ``kdlquery.parse()``.

Parses directly from ``source: str`` using an integer cursor, character
dispatch, and small specialized compiled regexes without allocating an
intermediate token list. Constructs ``KdlDocument``, ``KdlNode``, and
``KdlValue`` instances directly in-flight with lazy span materialization.
"""

from __future__ import annotations

from collections.abc import Callable
import math
import re
from typing import Any

from .document import KdlDocument
from ._syntax import (
    _NEWLINE_RE,
    _NEWLINES,
    _RESERVED_BARE_IDS,
    _UNICODE_SPACES,
    _build_line_starts,
    _decode_multiline,
    _decode_quoted,
    _parse_int_like,
    _validate_source,
    offset_to_position,
)
from .reader import KdlNode, KdlValue
from .types import KDLParseError, _SourceIndex

# Character sets for O(1) membership checks
_DISALLOWED_IDENT_CHARS: frozenset[str] = frozenset('\\/(){};[]"=#')
_NON_IDENT_SET: frozenset[str] = _DISALLOWED_IDENT_CHARS | _UNICODE_SPACES | _NEWLINES
_BARE_IDENT_EXCLUDE: frozenset[str] = _NON_IDENT_SET | frozenset("0123456789+-.")
_ENTRY_STOP_SET: frozenset[str] = _NEWLINES | frozenset({";", "}", "{"})
_SEP_CHARS: frozenset[str] = _NEWLINES | frozenset({";"})
_DIGITS: frozenset[str] = frozenset("0123456789")
_RADIX_PREFIXES: frozenset[str] = frozenset("xXoObB")

# Small specialized compiled regexes (much faster than a 12-branch alternation)
_BLOCK_COMMENT_SEARCH_RE = re.compile(r"/\*|\*/")
_WS_MATCH = re.compile(r"[\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+").match
_SEP_WS_MATCH = re.compile(
    r"[\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u0085\u000b\u000c\u2028\u2029;]+"
).match
_IDENT_PAT = r'[^\\/(){};\[\]"=#\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u0085\u000b\u000c\u2028\u2029]+'
_IDENT_MATCH = re.compile(_IDENT_PAT).match
_ASCII_IDENT = r"[A-Za-z_][A-Za-z0-9_.\-]*"
_ASCII_STR = r'"([\x20\x21\x23-\x5b\x5d-\x7e]*)"'
_RESERVED_TYPES: frozenset[str] = frozenset(f"({r})" for r in _RESERVED_BARE_IDS)

# Pure-ASCII bitmap fast-path matchers (fall back to full Unicode/general paths on miss)
_NODE_HEAD_FAST = re.compile(
    rf"(?:(\({_ASCII_IDENT}\)))?({_ASCII_IDENT})"
    rf"(?: ({_ASCII_IDENT})=(?:"
    rf"{_ASCII_STR}(?=[ \t\n\r;{{}}]|$)"  # 4: key="str"
    r"|(-?[0-9]+(?:\.([0-9]+))?)(?=[ \t\n\r;{}]|$)"  # 5: key=num, 6: frac
    r"|(#true|#false|#null)(?=[ \t\n\r;{}]|$)"  # 7: key=#kw
    rf"|({_ASCII_IDENT})(?=[ \t\n\r;{{}}]|$)"  # 8: key=bare_ident
    r")|(?=[ \t\n\r;{}]|$))"
).match
_ENTRY_FAST = re.compile(
    r" (?:"
    rf"({_ASCII_IDENT})=(?:"
    rf"{_ASCII_STR}(?=[ \t\n\r;{{}}]|$)"  # 2: key="str"
    r"|(-?[0-9]+(?:\.([0-9]+))?)(?=[ \t\n\r;{}]|$)"  # 3: key=int, 4: key=float
    r"|(#true|#false|#null)(?=[ \t\n\r;{}]|$)"  # 5: key=#kw
    rf"|({_ASCII_IDENT})(?=[ \t\n\r;{{}}]|$)"  # 6: key=bare_ident
    r")"
    rf"|{_ASCII_STR}(?=\n|\r|;|}}|{{| [A-Za-z0-9_\"#({{]|$)"  # 7: "str" arg
    r"|(-?[0-9]+(?:\.([0-9]+))?)(?=[ \t\n\r;{}]|$)"  # 8: int arg, 9: float arg
    r"|(#true|#false|#null)(?=[ \t\n\r;{}]|$)"  # 10: #kw arg
    rf"|(\({_ASCII_IDENT}\)){_ASCII_STR}(?=[ \t\n\r;{{}}]|$)"  # 11, 12: (type)"str"
    r"|(\{)[ \t]*\n[ \t]*(?://[\x20-\x7e\t]*\n[ \t]*)*(?=[A-Za-z_}(]|$)"  # 13: open children
    r")"
    r"|(\n[ \t]*(?://[\x20-\x7e\t]*\n[ \t]*)*)(?=[A-Za-z_}(]|$)"  # 14: end node + next line
).match
_RBRACE_FAST = re.compile(
    r"\}[ \t]*\n[ \t]*(?://[\x20-\x7e\t]*\n[ \t]*)*(?=[A-Za-z_}(]|$)"
).match
_PROP_FAST_MATCH = re.compile(
    rf"({_IDENT_PAT})(?:=(?:"
    rf'"([^"\\\n\r\u0085\u000b\u000c\u2028\u2029]*)"'  # 2: simple string
    rf"|([0-9]+)(?=[ \t\n\r;{{}}]|$)"  # 3: simple ASCII int
    rf"|([0-9]+\.[0-9]+)(?=[ \t\n\r;{{}}]|$)"  # 4: simple ASCII float
    rf"|(#true|#false|#null)(?=[ \t\n\r;{{}}]|$)"  # 5: common keyword
    rf"))?"
).match
_HASH_FAST: dict[str, Any] = {"#true": True, "#false": False, "#null": None}
_SIMPLE_TYPE_MATCH = re.compile(
    r'\(([^\\/(){};\[\]"=#\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u0085\u000b\u000c\u2028\u20290-9+\-.]'
    r'[^\\/(){};\[\]"=#\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u0085\u000b\u000c\u2028\u2029]*)\)'
).match
_SIMPLE_STR_MATCH = re.compile(r'"([^"\\\n\r\u0085\u000b\u000c\u2028\u2029]*)"').match
_DEC_MATCH = re.compile(
    r"[+-]?[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9][0-9_]*)?"
).match
_HEX_MATCH = re.compile(r"[+-]?0[xX][0-9a-fA-F][0-9a-fA-F_]*").match
_OCT_MATCH = re.compile(r"[+-]?0[oO][0-7][0-7_]*").match
_BIN_MATCH = re.compile(r"[+-]?0[bB][01][01_]*").match
_LINE_COMMENT_MATCH = re.compile(r"[^\n\r\u0085\u000b\u000c\u2028\u2029]*").match
_SEP_CHAR_SEARCH = re.compile(r"[\n\r\u0085\u000b\u000c\u2028\u2029;]").search
_MULTILINE_SCAN_SEARCH = re.compile(r'"""|\\').search

# Fast KdlValue slot setters (bypass __setattr__ FrozenInstanceError without string lookup)
_obj_new = object.__new__
_kv_set_value: Callable[[KdlValue, Any], None] = getattr(KdlValue, "value").__set__
_kv_set_type: Callable[[KdlValue, str | None], None] = getattr(
    KdlValue, "type_annotation"
).__set__
_kv_set_span: Callable[[KdlValue, Any], None] = getattr(KdlValue, "_span").__set__
_kv_set_start: Callable[[KdlValue, int], None] = getattr(
    KdlValue, "_start_offset"
).__set__
_kv_set_end: Callable[[KdlValue, int], None] = getattr(KdlValue, "_end_offset").__set__
_kv_set_src: Callable[[KdlValue, _SourceIndex | None], None] = getattr(
    KdlValue, "_source_index"
).__set__


def _make_err(source: str, offset: int, msg: str, code: str) -> KDLParseError:
    pos = offset_to_position(_build_line_starts(source), offset)
    return KDLParseError(msg, line=pos.line, col=pos.column, code=code)


def _consume_block_comment(source: str, pos: int) -> int:
    p = pos + 2
    depth = 1
    search = _BLOCK_COMMENT_SEARCH_RE.search
    while depth > 0:
        m = search(source, p)
        if m is None:
            raise _make_err(
                source, pos, "Unterminated block comment", "block-comment/unterminated"
            )
        if m.group(0) == "/*":
            depth += 1
        else:
            depth -= 1
        p = m.end()
    return p


def _try_consume_escline(
    source: str, src_len: int, pos: int
) -> tuple[int, bool] | None:
    p = pos + 1
    while p < src_len and source[p] in _UNICODE_SPACES:
        p += 1

    if p + 1 < src_len and source[p] == "/" and source[p + 1] == "/":
        p += 2
        m = _NEWLINE_RE.search(source, p)
        p = m.start() if m is not None else src_len

    if p >= src_len:
        return p, False

    if source[p] == "\r" and p + 1 < src_len and source[p + 1] == "\n":
        return p + 2, True

    if source[p] in _NEWLINES:
        return p + 1, True

    return None


def _skip_inline_ws(
    source: str, src_len: int, pos: int, pending_escline: bool
) -> tuple[int, bool]:
    """Skip horizontal spaces, block comments, and esclines (not newlines/semicolons)."""
    ws_set = _UNICODE_SPACES
    ws_match = _WS_MATCH
    while pos < src_len:
        ch = source[pos]
        if ch == " ":
            pos += 1
            if pos < src_len and source[pos] in ws_set:
                m = ws_match(source, pos)
                if m is not None:
                    pos = m.end()
            continue
        if ch in ws_set:
            m = ws_match(source, pos)
            if m is not None:
                pos = m.end()
            continue
        if ch == "/":
            if pos + 1 < src_len:
                nxt = source[pos + 1]
                if nxt == "*":
                    pos = _consume_block_comment(source, pos)
                    continue
                if nxt == "/":
                    if pending_escline:
                        raise _make_err(
                            source,
                            pos,
                            "Single-line comment '//' cannot follow an escline '\\' across lines "
                            "because it silently terminates the node in KDL. Use block comments '/* ... */', "
                            "or place comments before the node or after its definition.",
                            "escline-comment-continuation",
                        )
                    m = _LINE_COMMENT_MATCH(source, pos + 2)
                    pos = m.end() if m is not None else pos + 2
                    break
            break
        if ch == "\\":
            res = _try_consume_escline(source, src_len, pos)
            if res is None:
                raise _make_err(
                    source, pos, "Unexpected character '\\'", "unexpected-character"
                )
            pos, pending_escline = res
            continue
        break
    return pos, pending_escline


def _skip_separators(
    source: str,
    src_len: int,
    pos: int,
    pending_escline: bool,
    *,
    track_sep_end: bool = False,
) -> tuple[int, bool, bool, int]:
    """Skip whitespace, newlines, semicolons, comments, and esclines.

    Returns ``(new_pos, pending_escline, saw_separator, last_sep_end)``.
    """
    sep_ws_match = _SEP_WS_MATCH
    sep_chars = _SEP_CHARS
    saw_sep = False
    last_sep_end = -1
    while pos < src_len:
        m = sep_ws_match(source, pos)
        if m is not None:
            end = m.end()
            if not saw_sep:
                if (
                    source[pos] in sep_chars
                    or _SEP_CHAR_SEARCH(source, pos, end) is not None
                ):
                    saw_sep = True
            if track_sep_end and saw_sep:
                for idx in range(end - 1, pos - 1, -1):
                    if source[idx] in sep_chars:
                        last_sep_end = idx + 1
                        break
            if pending_escline and ";" in source[pos:end]:
                pending_escline = False
            pos = end
            if pos >= src_len:
                break
        ch = source[pos]
        if ch == "/":
            if pos + 1 < src_len:
                nxt = source[pos + 1]
                if nxt == "/":
                    if pending_escline:
                        raise _make_err(
                            source,
                            pos,
                            "Single-line comment '//' cannot follow an escline '\\' across lines "
                            "because it silently terminates the node in KDL. Use block comments '/* ... */', "
                            "or place comments before the node or after its definition.",
                            "escline-comment-continuation",
                        )
                    lm = _LINE_COMMENT_MATCH(source, pos + 2)
                    pos = lm.end() if lm is not None else pos + 2
                    continue
                if nxt == "*":
                    pos = _consume_block_comment(source, pos)
                    continue
            break
        if ch == "\\":
            res = _try_consume_escline(source, src_len, pos)
            if res is None:
                raise _make_err(
                    source, pos, "Unexpected character '\\'", "unexpected-character"
                )
            pos, pending_escline = res
            continue
        break
    return pos, pending_escline, saw_sep, last_sep_end


def _read_quoted_or_multiline_string(
    source: str, src_len: int, pos: int
) -> tuple[str, int]:
    """Read a quoted string (with escapes) or multiline string starting at ``pos``."""
    if source.startswith('"""', pos):
        content_start = pos + 3
        if content_start < src_len and not (
            source.startswith("\r\n", content_start)
            or source[content_start] in _NEWLINES
        ):
            raise _make_err(
                source,
                pos,
                'Multiline string must begin with a newline immediately after opening """',
                "multiline-string/no-leading-newline",
            )

        p = content_start
        ml_search = _MULTILINE_SCAN_SEARCH
        while True:
            m = ml_search(source, p)
            if m is None:
                raise _make_err(
                    source,
                    pos,
                    "Unterminated multiline string",
                    "multiline-string/unterminated",
                )
            hit = m.start()
            if source[hit] == '"':
                content = source[content_start:hit]
                end_pos = hit + 3
                try:
                    value = _decode_multiline(content, is_raw=False)
                except ValueError as exc:
                    raise _make_err(
                        source, pos, str(exc), "multiline-string/decode"
                    ) from exc
                return value, end_pos

            # Backslash: either escline or escape sequence
            res = _try_consume_escline(source, src_len, hit)
            if res is not None:
                p = res[0]
            else:
                p = hit + 2 if hit + 1 < src_len else src_len

    p = pos + 1
    while p < src_len:
        ch = source[p]
        if ch == "\\":
            p += 1
            if p >= src_len:
                break
            if source[p] == "\r" and p + 1 < src_len and source[p + 1] == "\n":
                p += 2
                while p < src_len:
                    if source[p] == "\r" and p + 1 < src_len and source[p + 1] == "\n":
                        p += 2
                    elif source[p] in _NEWLINES or source[p] in _UNICODE_SPACES:
                        p += 1
                    else:
                        break
            elif source[p] in _UNICODE_SPACES or source[p] in _NEWLINES:
                while p < src_len:
                    if source[p] == "\r" and p + 1 < src_len and source[p + 1] == "\n":
                        p += 2
                    elif source[p] in _NEWLINES or source[p] in _UNICODE_SPACES:
                        p += 1
                    else:
                        break
            else:
                p += 1
            continue

        if ch in _NEWLINES:
            raise _make_err(
                source, p, "Newline in quoted string", "quoted-string/newline"
            )

        if ch == '"':
            end_pos = p + 1
            try:
                value = _decode_quoted(source[pos:end_pos])
            except ValueError as exc:
                raise _make_err(source, pos, str(exc), "quoted-string/decode") from exc
            return value, end_pos

        p += 1

    raise _make_err(
        source, pos, "Unterminated quoted string", "quoted-string/unterminated"
    )


def _read_raw_string(source: str, src_len: int, pos: int) -> tuple[str, int]:
    """Read a raw string (single-line or multiline) starting at ``pos`` (which is ``#``)."""
    j = pos
    while j < src_len and source[j] == "#":
        j += 1
    hashes = j - pos

    if j >= src_len or source[j] != '"':
        raise _make_err(source, pos, "Unexpected character '#'", "unexpected-character")

    qlen = 3 if source.startswith('"""', j) else 1
    opening_len = hashes + qlen
    closing = ('"""' if qlen == 3 else '"') + ("#" * hashes)
    content_start = pos + opening_len

    if qlen == 3:
        if content_start < src_len and not (
            source.startswith("\r\n", content_start)
            or source[content_start] in _NEWLINES
        ):
            raise _make_err(
                source,
                pos,
                "Multiline raw string must begin with a newline immediately after opening delimiter",
                "multiline-raw-string/no-leading-newline",
            )

    close_idx = source.find(closing, content_start)
    if qlen == 1:
        end_bound = src_len if close_idx == -1 else close_idx
        if _NEWLINE_RE.search(source, content_start, end_bound) is not None:
            raise _make_err(
                source, pos, "Newline in single-quote raw string", "raw-string/newline"
            )

    if close_idx == -1:
        raise _make_err(
            source, pos, "Unterminated raw string", "raw-string/unterminated"
        )

    content = source[content_start:close_idx]
    end_idx = close_idx + len(closing)

    if qlen == 3:
        try:
            value = _decode_multiline(content, is_raw=True)
        except ValueError as exc:
            raise _make_err(
                source, pos, str(exc), "multiline-raw-string/decode"
            ) from exc
    else:
        value = content

    return value, end_idx


def _read_hash_value(source: str, src_len: int, pos: int) -> tuple[Any, int, bool]:
    """Read a ``#``-prefixed value (keyword or raw string).

    Returns ``(value, end_pos, is_string)``.
    """
    if pos + 1 >= src_len:
        raise _make_err(source, pos, "Unexpected character '#'", "unexpected-character")
    nxt = source[pos + 1]
    if nxt == "t" and source.startswith("#true", pos):
        end = pos + 5
        if end < src_len and source[end] not in _NON_IDENT_SET:
            raise _make_err(
                source, pos, "Unexpected character '#'", "unexpected-character"
            )
        return True, end, False
    if nxt == "f" and source.startswith("#false", pos):
        end = pos + 6
        if end < src_len and source[end] not in _NON_IDENT_SET:
            raise _make_err(
                source, pos, "Unexpected character '#'", "unexpected-character"
            )
        return False, end, False
    if nxt == "n":
        if source.startswith("#null", pos):
            end = pos + 5
            if end < src_len and source[end] not in _NON_IDENT_SET:
                raise _make_err(
                    source, pos, "Unexpected character '#'", "unexpected-character"
                )
            return None, end, False
        if source.startswith("#nan", pos):
            end = pos + 4
            if end < src_len and source[end] not in _NON_IDENT_SET:
                raise _make_err(
                    source, pos, "Unexpected character '#'", "unexpected-character"
                )
            return math.nan, end, False
    if nxt == "i" and source.startswith("#inf", pos):
        end = pos + 4
        if end < src_len and source[end] not in _NON_IDENT_SET:
            raise _make_err(
                source, pos, "Unexpected character '#'", "unexpected-character"
            )
        return math.inf, end, False
    if nxt == "-" and source.startswith("#-inf", pos):
        end = pos + 5
        if end < src_len and source[end] not in _NON_IDENT_SET:
            raise _make_err(
                source, pos, "Unexpected character '#'", "unexpected-character"
            )
        return -math.inf, end, False
    if nxt == '"' or nxt == "#":
        val, end = _read_raw_string(source, src_len, pos)
        return val, end, True

    raise _make_err(source, pos, "Unexpected character '#'", "unexpected-character")


def _read_number(source: str, src_len: int, pos: int) -> tuple[int | float, int]:
    """Read a KDL 2.0 number (hex, oct, bin, or decimal) starting at ``pos``."""
    p = pos
    if source[p] in "+-":
        p += 1
    if source[p] == "0" and p + 1 < src_len and source[p + 1] in _RADIX_PREFIXES:
        r = source[p + 1]
        if r in "xX":
            m = _HEX_MATCH(source, pos)
            base = 16
        elif r in "oO":
            m = _OCT_MATCH(source, pos)
            base = 8
        else:
            m = _BIN_MATCH(source, pos)
            base = 2
        if m is not None:
            end = m.end()
            if end < src_len and source[end] not in _NON_IDENT_SET:
                raise _make_err(
                    source,
                    pos,
                    f"Invalid number: {m.group(0)!r} immediately followed by {source[end]!r}",
                    "number/invalid-trailing",
                )
            return _parse_int_like(m.group(0), base), end

    m = _DEC_MATCH(source, pos)
    if m is None:
        raise _make_err(
            source, pos, f"Unexpected character {source[pos]!r}", "unexpected-character"
        )
    end = m.end()
    raw = m.group(0)
    if end < src_len and source[end] not in _NON_IDENT_SET:
        raise _make_err(
            source,
            pos,
            f"Invalid number: {raw!r} immediately followed by {source[end]!r}",
            "number/invalid-trailing",
        )
    clean = raw.replace("_", "") if "_" in raw else raw
    if "." in clean or "e" in clean or "E" in clean:
        return float(clean), end
    return int(clean), end


def _read_identifier(source: str, src_len: int, pos: int) -> tuple[str, int]:
    """Read a KDL 2.0 identifier (bare ident or string) at ``pos``."""
    if pos >= src_len:
        raise _make_err(
            source, pos, "Expected identifier, got TokenType.EOF", "expected-identifier"
        )
    ch = source[pos]
    if ch == '"':
        m = _SIMPLE_STR_MATCH(source, pos)
        if m is not None:
            end = m.end()
            if not (end == pos + 2 and end < src_len and source[end] == '"'):
                return m.group(1), end
        return _read_quoted_or_multiline_string(source, src_len, pos)
    if ch == "#":
        val, end, is_str = _read_hash_value(source, src_len, pos)
        if not is_str:
            raise _make_err(
                source, pos, "Expected identifier, got keyword", "expected-identifier"
            )
        return val, end
    if ch in _DIGITS:
        _read_number(source, src_len, pos)
        raise _make_err(
            source,
            pos,
            "Expected identifier, got TokenType.NUMBER",
            "expected-identifier",
        )
    if ch in "+-":
        if pos + 1 < src_len:
            nxt = source[pos + 1]
            if nxt in _DIGITS:
                _read_number(source, src_len, pos)
                raise _make_err(
                    source,
                    pos,
                    "Expected identifier, got TokenType.NUMBER",
                    "expected-identifier",
                )
            if nxt == "." and pos + 2 < src_len and source[pos + 2] in _DIGITS:
                raise _make_err(
                    source,
                    pos,
                    f"Unexpected character {ch!r}",
                    "unexpected-character",
                )
    elif ch == ".":
        if pos + 1 < src_len and source[pos + 1] in _DIGITS:
            raise _make_err(
                source, pos, "Unexpected character '.'", "unexpected-character"
            )
    elif ch in _NON_IDENT_SET:
        if ch in "{}()=;" or ch in _NEWLINES:
            raise _make_err(
                source, pos, f"Expected identifier, got {ch!r}", "expected-identifier"
            )
        if ch == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            raise _make_err(
                source,
                pos,
                "Expected identifier, got TokenType.SLASHDASH",
                "expected-identifier",
            )
        raise _make_err(
            source, pos, f"Unexpected character {ch!r}", "unexpected-character"
        )

    m = _IDENT_MATCH(source, pos)
    if m is None:
        raise _make_err(
            source, pos, f"Unexpected character {ch!r}", "unexpected-character"
        )
    raw = m.group(0)
    if raw in _RESERVED_BARE_IDS:
        raise _make_err(
            source,
            pos,
            f"Reserved identifier {raw!r} is not valid as a bare identifier in KDL2",
            "reserved-bare-identifier",
        )
    return raw, m.end()


def _read_type_annotation(
    source: str, src_len: int, pos: int, *, capture_raw: bool = True
) -> tuple[str | None, int, int, bool]:
    """Read ``( <ident> )`` starting at ``(`` at ``pos``.

    Returns ``(raw_or_none, start_offset, end_offset, pending_escline)``.
    """
    type_start = pos
    pos += 1
    pos, _ = _skip_inline_ws(source, src_len, pos, False)
    _, pos = _read_identifier(source, src_len, pos)
    pos, _ = _skip_inline_ws(source, src_len, pos, False)
    if pos >= src_len or source[pos] != ")":
        raise _make_err(
            source,
            pos,
            "Expected TokenType.RPAREN",
            "expected-token",
        )
    type_end = pos + 1
    raw = source[type_start:type_end] if capture_raw else None
    return raw, type_start, type_end, False


def _read_value(source: str, src_len: int, pos: int) -> tuple[Any, int]:
    """Read any KDL 2.0 value (string, number, keyword, raw string, or bare ident)."""
    if pos >= src_len:
        raise _make_err(
            source, pos, "Expected value, got TokenType.EOF", "expected-value"
        )
    ch = source[pos]
    if ch == '"':
        m = _SIMPLE_STR_MATCH(source, pos)
        if m is not None:
            end = m.end()
            if not (end == pos + 2 and end < src_len and source[end] == '"'):
                return m.group(1), end
        return _read_quoted_or_multiline_string(source, src_len, pos)
    if ch in _DIGITS:
        return _read_number(source, src_len, pos)
    if ch == "#":
        val, end, _ = _read_hash_value(source, src_len, pos)
        return val, end
    if ch in "+-":
        if pos + 1 < src_len:
            nxt = source[pos + 1]
            if nxt in _DIGITS:
                return _read_number(source, src_len, pos)
            if nxt == "." and pos + 2 < src_len and source[pos + 2] in _DIGITS:
                raise _make_err(
                    source, pos, f"Unexpected character {ch!r}", "unexpected-character"
                )
    elif ch == ".":
        if pos + 1 < src_len and source[pos + 1] in _DIGITS:
            raise _make_err(
                source, pos, "Unexpected character '.'", "unexpected-character"
            )
    elif ch in _NON_IDENT_SET:
        if ch in "{}()=;" or ch in _NEWLINES:
            raise _make_err(
                source, pos, f"Expected value, got {ch!r}", "expected-value"
            )
        if ch == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            raise _make_err(
                source,
                pos,
                "Expected value, got TokenType.SLASHDASH",
                "expected-value",
            )
        raise _make_err(
            source, pos, f"Unexpected character {ch!r}", "unexpected-character"
        )

    m = _IDENT_MATCH(source, pos)
    if m is None:
        raise _make_err(
            source, pos, f"Unexpected character {ch!r}", "unexpected-character"
        )
    raw = m.group(0)
    if raw in _RESERVED_BARE_IDS:
        raise _make_err(
            source,
            pos,
            f"Reserved identifier {raw!r} is not valid as a bare identifier in KDL2",
            "reserved-bare-identifier",
        )
    return raw, m.end()


def _raise_missing_ws_or_lex_err(source: str, src_len: int, pos: int) -> None:
    """Called only on error path when ``pos == prev_end`` before an entry.

    Mirrors lexer-first error precedence for invalid characters (e.g. ``foo#bar``,
    ``foo[bar]``, or unterminated/newline-containing quotes like ``foo"bar\\n``).
    """
    ch = source[pos]
    if ch in "[]":
        raise _make_err(
            source, pos, f"Unexpected character {ch!r}", "unexpected-character"
        )
    if ch == "#":
        # Validate hash token first so invalid #bar raises unexpected-character
        _read_hash_value(source, src_len, pos)
    elif ch == '"':
        # Validate string token first so unclosed string raises quoted-string/newline|unterminated
        m = _SIMPLE_STR_MATCH(source, pos)
        if m is None or (
            m.end() == pos + 2 and m.end() < src_len and source[m.end()] == '"'
        ):
            _read_quoted_or_multiline_string(source, src_len, pos)
    raise _make_err(
        source,
        pos,
        "Expected whitespace before entry",
        "expected-whitespace",
    )


def _discard_children_block(source: str, src_len: int, pos: int) -> tuple[int, int]:
    """Skip a ``{ ... }`` block with proper lexical tokenization of contents.

    Assumes ``source[pos] == '{'``. Returns ``(end_pos, last_tok_end)``.
    """
    pos += 1
    depth = 1
    pending_escline = False
    while depth > 0:
        pos, pending_escline, _, _ = _skip_separators(
            source, src_len, pos, pending_escline
        )
        if pos >= src_len:
            raise _make_err(
                source,
                pos,
                "Unterminated children block",
                "children-block/unterminated",
            )
        ch = source[pos]
        if ch == "{":
            depth += 1
            pos += 1
            pending_escline = False
        elif ch == "}":
            depth -= 1
            pos += 1
            pending_escline = False
        elif ch == '"':
            m = _SIMPLE_STR_MATCH(source, pos)
            if m is not None:
                end = m.end()
                if not (end == pos + 2 and end < src_len and source[end] == '"'):
                    pos = end
                    pending_escline = False
                    continue
            _, pos = _read_quoted_or_multiline_string(source, src_len, pos)
            pending_escline = False
        elif ch == "#":
            _, pos, _ = _read_hash_value(source, src_len, pos)
            pending_escline = False
        elif ch == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            pos += 2
            pending_escline = False
        elif ch in "()=":
            pos += 1
            pending_escline = False
        elif ch in _DIGITS:
            _, pos = _read_number(source, src_len, pos)
            pending_escline = False
        else:
            _, pos = _read_value(source, src_len, pos)
            pending_escline = False
    return pos, pos


def _discard_entry(source: str, src_len: int, pos: int) -> tuple[int, int, bool]:
    """Parse and discard one entry (arg or prop). Returns ``(pos, last_tok_end, pending_escline)``."""
    ch = source[pos] if pos < src_len else ""
    if ch == "(":
        _, _, pos, pending_escline = _read_type_annotation(
            source, src_len, pos, capture_raw=False
        )
        pos, pending_escline = _skip_inline_ws(source, src_len, pos, pending_escline)
        _, pos = _read_value(source, src_len, pos)
        return pos, pos, False

    if (
        ch == '"'
        or (ch == "#" and pos + 1 < src_len and source[pos + 1] in '"#')
        or (ch and ch not in _NON_IDENT_SET and ch not in _DIGITS)
    ):
        if ch in "+-" and pos + 1 < src_len and source[pos + 1] in _DIGITS:
            _, pos = _read_number(source, src_len, pos)
            return pos, pos, False
        _, val_end = _read_value(source, src_len, pos)
        after_ws, pe = _skip_inline_ws(source, src_len, val_end, False)
        if after_ws < src_len and source[after_ws] == "=":
            pos = after_ws + 1
            pos, pe = _skip_inline_ws(source, src_len, pos, False)
            if pos < src_len and source[pos] == "(":
                _, _, pos, pe = _read_type_annotation(
                    source, src_len, pos, capture_raw=False
                )
                pos, pe = _skip_inline_ws(source, src_len, pos, pe)
            _, pos = _read_value(source, src_len, pos)
            return pos, pos, False
        return after_ws, val_end, pe

    _, pos = _read_value(source, src_len, pos)
    return pos, pos, False


def _discard_node(source: str, src_len: int, pos: int) -> tuple[int, int, bool]:
    """Parse and discard one node (or standalone children block).

    Returns ``(pos, last_tok_end, pending_escline)``.
    """
    if pos < src_len and source[pos] == "{":
        pos, last_end = _discard_children_block(source, src_len, pos)
        return pos, last_end, False

    pending_escline = False
    if pos < src_len and source[pos] == "(":
        _, _, pos, pending_escline = _read_type_annotation(
            source, src_len, pos, capture_raw=False
        )
        pos, pending_escline = _skip_inline_ws(source, src_len, pos, pending_escline)

    _, pos = _read_identifier(source, src_len, pos)
    prev_end = pos
    last_tok_end = pos
    pending_escline = False

    while True:
        pos, pending_escline = _skip_inline_ws(source, src_len, pos, pending_escline)
        if pos >= src_len or source[pos] in _ENTRY_STOP_SET:
            break
        if source[pos] == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            pos += 2
            pos, pending_escline, _, _ = _skip_separators(source, src_len, pos, False)
            if pos < src_len and source[pos] == "{":
                pos, last_tok_end = _discard_children_block(source, src_len, pos)
                pending_escline = False
                break
            pos, last_tok_end, pending_escline = _discard_entry(source, src_len, pos)
            continue
        if pos == prev_end:
            _raise_missing_ws_or_lex_err(source, src_len, pos)
        pos, last_tok_end, pending_escline = _discard_entry(source, src_len, pos)
        prev_end = last_tok_end

    has_children = False
    while True:
        pos, pending_escline = _skip_inline_ws(source, src_len, pos, pending_escline)
        if pos >= src_len:
            break
        if source[pos] == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            pos += 2
            pos, pending_escline, _, _ = _skip_separators(source, src_len, pos, False)
            if pos < src_len and source[pos] == "{":
                pos, last_tok_end = _discard_children_block(source, src_len, pos)
                pos, pending_escline, _, sep_end = _skip_separators(
                    source, src_len, pos, False, track_sep_end=True
                )
                if sep_end >= 0:
                    last_tok_end = sep_end
                continue
            raise _make_err(
                source,
                pos,
                "Slashdash in node tail must precede children block",
                "slashdash/no-children-block",
            )
        if source[pos] != "{":
            break
        pos += 1
        if has_children:
            pos_err, _ = _skip_inline_ws(source, src_len, pos, False)
            raise _make_err(
                source,
                pos_err,
                "Node cannot have multiple children blocks",
                "node/multiple-children-blocks",
            )
        has_children = True
        pending_escline = False
        pos, pending_escline, _, _ = _skip_separators(source, src_len, pos, False)
        while True:
            if pos >= src_len:
                raise _make_err(
                    source,
                    pos,
                    "Unterminated children block",
                    "children-block/unterminated",
                )
            if source[pos] == "}":
                pos += 1
                last_tok_end = pos
                pending_escline = False
                break
            if source[pos] == "/" and pos + 1 < src_len and source[pos + 1] == "-":
                pos += 2
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, False
                )
                pos, last_tok_end, pending_escline = _discard_node(source, src_len, pos)
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, pending_escline
                )
                continue
            pos, last_tok_end, pending_escline = _discard_node(source, src_len, pos)
            pos, pending_escline, _, _ = _skip_separators(
                source, src_len, pos, pending_escline
            )

    return pos, last_tok_end, pending_escline


def parse_fast(source: str) -> KdlDocument:
    """Single-pass KDL 2.0 parser producing a ``KdlDocument`` directly."""
    _validate_source(source)

    src_len = len(source)
    src_idx = _SourceIndex(source)
    doc = _obj_new(KdlDocument)
    root_nodes: list[KdlNode] = []
    doc.nodes = root_nodes
    doc._span = None
    doc._source_index = src_idx

    # Bind hot locals
    ws_set = _UNICODE_SPACES
    ws_match = _WS_MATCH
    sep_ws_match = _SEP_WS_MATCH
    ident_match = _IDENT_MATCH
    node_head_fast = _NODE_HEAD_FAST
    entry_fast = _ENTRY_FAST
    rbrace_fast = _RBRACE_FAST
    prop_fast_match = _PROP_FAST_MATCH
    hash_fast = _HASH_FAST
    simple_type_match = _SIMPLE_TYPE_MATCH
    simple_str_match = _SIMPLE_STR_MATCH
    bare_ident_exclude = _BARE_IDENT_EXCLUDE
    entry_stop_set = _ENTRY_STOP_SET
    sep_chars = _SEP_CHARS
    digits = _DIGITS
    reserved = _RESERVED_BARE_IDS
    reserved_types = _RESERVED_TYPES
    obj_new = _obj_new
    kdl_node_cls = KdlNode
    kdl_val_cls = KdlValue
    kv_set_value = _kv_set_value
    kv_set_type = _kv_set_type
    kv_set_span = _kv_set_span
    kv_set_start = _kv_set_start
    kv_set_end = _kv_set_end
    kv_set_src = _kv_set_src
    _int = int
    _float = float

    pos = 0
    pending_escline = False

    # Skip leading whitespace/separators/comments to find document start_offset
    if src_len > 0:
        c0 = source[0]
        if c0 in ws_set or c0 in sep_chars or c0 == "/" or c0 == "\\":
            pos, pending_escline, _, _ = _skip_separators(source, src_len, pos, False)
    doc._start_offset = pos

    stack: list[KdlNode] = []
    cur_parent: KdlNode | None = None
    cur_children: list[KdlNode] = root_nodes

    while True:
        if pos >= src_len:
            if stack:
                raise _make_err(
                    source,
                    pos,
                    "Unterminated children block",
                    "children-block/unterminated",
                )
            break

        ch = source[pos]

        # Closing brace of a children block
        if ch == "}":
            if not stack:
                raise _make_err(
                    source,
                    pos,
                    "Expected identifier, got TokenType.RBRACE",
                    "expected-identifier",
                )
            closed_node = stack.pop()
            if stack:
                cur_parent = stack[-1]
                cur_children = cur_parent.children
            else:
                cur_parent = None
                cur_children = root_nodes

            # Ultra-fast path: '}' followed by newline + indent (+ ASCII comments) + next ASCII node/}/EOF
            rm = rbrace_fast(source, pos)
            if rm is not None:
                closed_node._end_offset = pos + 1
                pos = rm.end()
                pending_escline = False
                continue

            pos += 1
            last_tok_end = pos
            pending_escline = False

            # Fast path: '}' immediately followed by newline
            if pos < src_len and source[pos] == "\n":
                closed_node._end_offset = last_tok_end
                sm = sep_ws_match(source, pos)
                if sm is not None:
                    pos = sm.end()
                if pos < src_len and (source[pos] == "/" or source[pos] == "\\"):
                    if not (
                        source[pos] == "/"
                        and pos + 1 < src_len
                        and source[pos + 1] == "-"
                    ):
                        pos, pending_escline, _, _ = _skip_separators(
                            source, src_len, pos, False
                        )
                continue

            # General tail loop after closing a children block
            while True:
                pos, pending_escline = _skip_inline_ws(
                    source, src_len, pos, pending_escline
                )
                if pos >= src_len:
                    break
                tc = source[pos]
                if tc == "/" and pos + 1 < src_len and source[pos + 1] == "-":
                    pos += 2
                    pos, pending_escline, _, _ = _skip_separators(
                        source, src_len, pos, False
                    )
                    if pos < src_len and source[pos] == "{":
                        pos, last_tok_end = _discard_children_block(
                            source, src_len, pos
                        )
                        pos, pending_escline, _, sep_end = _skip_separators(
                            source, src_len, pos, False, track_sep_end=True
                        )
                        if sep_end >= 0:
                            last_tok_end = sep_end
                        continue
                    raise _make_err(
                        source,
                        pos,
                        "Slashdash in node tail must precede children block",
                        "slashdash/no-children-block",
                    )
                if tc == "{":
                    pos_err, _ = _skip_inline_ws(source, src_len, pos + 1, False)
                    raise _make_err(
                        source,
                        pos_err,
                        "Node cannot have multiple children blocks",
                        "node/multiple-children-blocks",
                    )
                break

            closed_node._end_offset = last_tok_end

            if not stack:
                pos, pending_escline, saw_sep, _ = _skip_separators(
                    source, src_len, pos, pending_escline
                )
                if not saw_sep and pos < src_len:
                    raise _make_err(
                        source,
                        pos,
                        "Expected newline or semicolon after node",
                        "expected-eol",
                    )
            else:
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, pending_escline
                )
            continue

        # Slashdashed node (or slashdashed block inside children)
        if ch == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            pos += 2
            pos, pending_escline, _, _ = _skip_separators(source, src_len, pos, False)
            pos, _, pending_escline = _discard_node(source, src_len, pos)
            if not stack:
                pos, pending_escline, saw_sep, _ = _skip_separators(
                    source, src_len, pos, pending_escline
                )
                if not saw_sep and pos < src_len:
                    raise _make_err(
                        source,
                        pos,
                        "Expected newline or semicolon after node",
                        "expected-eol",
                    )
            else:
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, pending_escline
                )
            continue

        # ------------------------------------------------------------------
        # Parse a node: optional (type), name, entries, optional { children }
        # ------------------------------------------------------------------
        hm = node_head_fast(source, pos)
        hli = 2
        if hm is not None:
            name = hm[2]
            node_type_raw: str | None = hm[1]
            hli = hm.lastindex or 2
            if (
                name not in reserved
                and (node_type_raw is None or node_type_raw not in reserved_types)
                and (
                    hli == 2
                    or (hm[3] not in reserved and (hli != 8 or hm[8] not in reserved))
                )
            ):
                node_start = pos
                pos = hm.end()
            else:
                hm = None
                hli = 2

        if hm is None:
            if ch == "(":
                node_start = pos
                tm = simple_type_match(source, pos)
                if tm is not None and tm.group(1) not in reserved:
                    node_type_raw = tm.group(0)
                    pos = tm.end()
                    pending_escline = False
                    if pos < src_len:
                        ch = source[pos]
                        if (
                            ch in ws_set
                            or ch == "\\"
                            or (
                                ch == "/"
                                and pos + 1 < src_len
                                and source[pos + 1] in "/*"
                            )
                        ):
                            pos, pending_escline = _skip_inline_ws(
                                source, src_len, pos, False
                            )
                            ch = source[pos] if pos < src_len else ""
                    else:
                        ch = ""
                else:
                    node_type_raw, node_start, pos, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    pos, pending_escline = _skip_inline_ws(
                        source, src_len, pos, pending_escline
                    )
                    ch = source[pos] if pos < src_len else ""
            else:
                node_type_raw = None
                node_start = pos

            # Node name (fast path for bare identifier)
            if ch and ch not in bare_ident_exclude:
                m = ident_match(source, pos)
                if m is None:
                    raise _make_err(
                        source,
                        pos,
                        f"Unexpected character {ch!r}",
                        "unexpected-character",
                    )
                name = m.group(0)
                if name in reserved:
                    raise _make_err(
                        source,
                        pos,
                        f"Reserved identifier {name!r} is not valid as a bare identifier in KDL2",
                        "reserved-bare-identifier",
                    )
                pos = m.end()
            else:
                name, pos = _read_identifier(source, src_len, pos)

        pending_escline = False

        # Allocate KdlNode directly in-flight
        node = obj_new(kdl_node_cls)
        node.name = name
        node.type_annotation = node_type_raw
        node_args: list[KdlValue] = []
        node_props: dict[str, KdlValue] = {}
        node_children: list[KdlNode] = []
        node.args = node_args
        node.properties = node_props
        node.children = node_children
        node._span = None
        node._start_offset = node_start
        node._end_offset = 0
        node._source_index = src_idx
        node._document = doc
        node.parent = cur_parent
        cur_children.append(node)

        # Populate first property if batched into _NODE_HEAD_FAST
        if hli != 2 and hm is not None:
            kv = obj_new(kdl_val_cls)
            if hli == 4:
                kv_set_value(kv, hm[4])
            elif hli == 5:
                kv_set_value(kv, _int(hm[5]) if hm[6] is None else _float(hm[5]))
            elif hli == 7:
                kv_set_value(kv, hash_fast[hm[7]])
            else:
                kv_set_value(kv, hm[8])
            kv_set_type(kv, None)
            kv_set_span(kv, None)
            kv_set_start(kv, hm.start(3))
            kv_set_end(kv, pos)
            kv_set_src(kv, src_idx)
            node_props[hm[3]] = kv

        # ------------------------------------------------------------------
        # Ultra-fast ASCII entries loop (handles ~99% of typical KDL lines)
        # ------------------------------------------------------------------
        fast_done = False
        while True:
            em = entry_fast(source, pos)
            if em is None:
                break
            li = em.lastindex
            if li == 2:
                k = em[1]
                if k in reserved:
                    break
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, em[2])
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[k] = kv
                pos = val_end
            elif li == 3:
                k = em[1]
                if k in reserved:
                    break
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, _int(em[3]) if em[4] is None else _float(em[3]))
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[k] = kv
                pos = val_end
            elif li == 14:
                node._end_offset = pos
                pos = em.end()
                fast_done = True
                break
            elif li == 5:
                k = em[1]
                if k in reserved:
                    break
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, hash_fast[em[5]])
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[k] = kv
                pos = val_end
            elif li == 13:
                pos = em.end()
                stack.append(node)
                cur_parent = node
                cur_children = node_children
                fast_done = True
                break
            elif li == 6:
                k = em[1]
                v = em[6]
                if k in reserved or v in reserved:
                    break
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, v)
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[k] = kv
                pos = val_end
            elif li == 7:
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, em[7])
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end
            elif li == 12:
                ta = em[11]
                if ta in reserved_types:
                    break
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, em[12])
                kv_set_type(kv, ta)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end
            elif li == 8:
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, _int(em[8]) if em[9] is None else _float(em[8]))
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end
            elif li == 10:
                val_end = em.end()
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, hash_fast[em[10]])
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, pos + 1)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end

        if fast_done:
            continue

        prev_end = pos
        last_tok_end = pos

        # ------------------------------------------------------------------
        # General entries loop (handles Unicode, escapes, comments, etc.)
        # ------------------------------------------------------------------
        need_tail_loop = False
        stop_ch = ""

        while pos < src_len:
            ch = source[pos]
            # Fast inline space skip
            if ch == " ":
                pos += 1
                if pos >= src_len:
                    break
                ch = source[pos]
                if ch in ws_set:
                    m = ws_match(source, pos)
                    if m is not None:
                        pos = m.end()
                        if pos >= src_len:
                            break
                        ch = source[pos]
            elif ch in ws_set:
                m = ws_match(source, pos)
                if m is not None:
                    pos = m.end()
                    if pos >= src_len:
                        break
                    ch = source[pos]

            # Ultra-fast path 1: bare identifier (property key=val or bare-ident arg)
            # Note: bare_ident_exclude contains ALL entry_stop_set, /, \, ", #, (, digits, +, -, .
            if ch not in bare_ident_exclude:
                if pos == prev_end:
                    raise _make_err(
                        source,
                        pos,
                        "Expected whitespace before entry",
                        "expected-whitespace",
                    )
                entry_start = pos
                m = prop_fast_match(source, pos)
                if m is None:
                    raise _make_err(
                        source,
                        pos,
                        f"Unexpected character {ch!r}",
                        "unexpected-character",
                    )
                li = m.lastindex
                ident_val = m.group(1)
                if ident_val in reserved:
                    raise _make_err(
                        source,
                        pos,
                        f"Reserved identifier {ident_val!r} is not valid as a bare identifier in KDL2",
                        "reserved-bare-identifier",
                    )
                pending_escline = False

                if li == 2:
                    val_end = m.end()
                    val_s = m.group(2)
                    if val_s or val_end >= src_len or source[val_end] != '"':
                        kv = obj_new(kdl_val_cls)
                        kv_set_value(kv, val_s)
                        kv_set_type(kv, None)
                        kv_set_span(kv, None)
                        kv_set_start(kv, entry_start)
                        kv_set_end(kv, val_end)
                        kv_set_src(kv, src_idx)
                        node_props[ident_val] = kv
                        pos = val_end
                        prev_end = val_end
                        last_tok_end = val_end
                        continue
                    # Multiline string key="""...""" -> fall through to general prop handler
                    tok_end = m.end(1)
                elif li == 3:
                    val_end = m.end()
                    kv = obj_new(kdl_val_cls)
                    kv_set_value(kv, int(m.group(3)))
                    kv_set_type(kv, None)
                    kv_set_span(kv, None)
                    kv_set_start(kv, entry_start)
                    kv_set_end(kv, val_end)
                    kv_set_src(kv, src_idx)
                    node_props[ident_val] = kv
                    pos = val_end
                    prev_end = val_end
                    last_tok_end = val_end
                    continue
                elif li == 4:
                    val_end = m.end()
                    kv = obj_new(kdl_val_cls)
                    kv_set_value(kv, float(m.group(4)))
                    kv_set_type(kv, None)
                    kv_set_span(kv, None)
                    kv_set_start(kv, entry_start)
                    kv_set_end(kv, val_end)
                    kv_set_src(kv, src_idx)
                    node_props[ident_val] = kv
                    pos = val_end
                    prev_end = val_end
                    last_tok_end = val_end
                    continue
                elif li == 5:
                    val_end = m.end()
                    kv = obj_new(kdl_val_cls)
                    kv_set_value(kv, hash_fast[m.group(5)])
                    kv_set_type(kv, None)
                    kv_set_span(kv, None)
                    kv_set_start(kv, entry_start)
                    kv_set_end(kv, val_end)
                    kv_set_src(kv, src_idx)
                    node_props[ident_val] = kv
                    pos = val_end
                    prev_end = val_end
                    last_tok_end = val_end
                    continue
                else:
                    tok_end = m.end()

                # Check if '=' follows (complex property value or spaced '=')
                if tok_end < src_len and source[tok_end] == "=":
                    pos = tok_end + 1
                else:
                    after_ws, pe = _skip_inline_ws(source, src_len, tok_end, False)
                    if after_ws < src_len and source[after_ws] == "=":
                        pos = after_ws + 1
                    else:
                        kv = obj_new(kdl_val_cls)
                        kv_set_value(kv, ident_val)
                        kv_set_type(kv, None)
                        kv_set_span(kv, None)
                        kv_set_start(kv, entry_start)
                        kv_set_end(kv, tok_end)
                        kv_set_src(kv, src_idx)
                        node_args.append(kv)
                        prev_end = tok_end
                        last_tok_end = tok_end
                        pos = after_ws
                        pending_escline = pe
                        continue

                # Parse complex property value after '='
                pos, pending_escline = _skip_inline_ws(source, src_len, pos, False)
                if pos < src_len and source[pos] == "(":
                    val_type_raw, _, pos, pending_escline = _read_type_annotation(
                        source, src_len, pos, capture_raw=True
                    )
                    pos, pending_escline = _skip_inline_ws(
                        source, src_len, pos, pending_escline
                    )
                else:
                    val_type_raw = None

                val, val_end = _read_value(source, src_len, pos)
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, val)
                kv_set_type(kv, val_type_raw)
                kv_set_span(kv, None)
                kv_set_start(kv, entry_start)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[ident_val] = kv
                pos = val_end
                prev_end = val_end
                last_tok_end = val_end
                pending_escline = False
                continue

            # Check entry stop characters (\n, ;, }, {)
            if ch in entry_stop_set:
                stop_ch = ch
                break

            # Comments, esclines, or slashdash
            if ch == "/":
                if pos + 1 < src_len:
                    nxt = source[pos + 1]
                    if nxt == "-":
                        pos += 2
                        pos, pending_escline, _, _ = _skip_separators(
                            source, src_len, pos, False
                        )
                        if pos < src_len and source[pos] == "{":
                            pos, last_tok_end = _discard_children_block(
                                source, src_len, pos
                            )
                            pending_escline = False
                            need_tail_loop = True
                            break
                        pos, last_tok_end, pending_escline = _discard_entry(
                            source, src_len, pos
                        )
                        continue
                    if nxt == "/":
                        if pending_escline:
                            raise _make_err(
                                source,
                                pos,
                                "Single-line comment '//' cannot follow an escline '\\' across lines "
                                "because it silently terminates the node in KDL. Use block comments '/* ... */', "
                                "or place comments before the node or after its definition.",
                                "escline-comment-continuation",
                            )
                        lm = _LINE_COMMENT_MATCH(source, pos + 2)
                        pos = lm.end() if lm is not None else pos + 2
                        if pos < src_len:
                            stop_ch = source[pos]
                        break
                    if nxt == "*":
                        pos = _consume_block_comment(source, pos)
                        continue
                raise _make_err(
                    source, pos, "Unexpected character '/'", "unexpected-character"
                )

            if ch == "\\":
                res = _try_consume_escline(source, src_len, pos)
                if res is None:
                    raise _make_err(
                        source, pos, "Unexpected character '\\'", "unexpected-character"
                    )
                pos, pending_escline = res
                continue

            # Require whitespace before each entry
            if pos == prev_end:
                _raise_missing_ws_or_lex_err(source, src_len, pos)

            entry_start = pos

            # Fast path 2: quoted string (could be "key"=val or string arg)
            if ch == '"':
                sm = simple_str_match(source, pos)
                if sm is not None:
                    tok_end = sm.end()
                    if not (
                        tok_end == pos + 2
                        and tok_end < src_len
                        and source[tok_end] == '"'
                    ):
                        str_val = sm.group(1)
                    else:
                        str_val, tok_end = _read_quoted_or_multiline_string(
                            source, src_len, pos
                        )
                else:
                    str_val, tok_end = _read_quoted_or_multiline_string(
                        source, src_len, pos
                    )
                pending_escline = False

                if tok_end < src_len and source[tok_end] == "=":
                    after_eq = tok_end + 1
                elif (
                    tok_end + 1 < src_len
                    and source[tok_end] == " "
                    and source[tok_end + 1] not in bare_ident_exclude
                ):
                    kv = obj_new(kdl_val_cls)
                    kv_set_value(kv, str_val)
                    kv_set_type(kv, None)
                    kv_set_span(kv, None)
                    kv_set_start(kv, entry_start)
                    kv_set_end(kv, tok_end)
                    kv_set_src(kv, src_idx)
                    node_args.append(kv)
                    prev_end = tok_end
                    last_tok_end = tok_end
                    pos = tok_end + 1
                    continue
                else:
                    after_ws, pe = _skip_inline_ws(source, src_len, tok_end, False)
                    if after_ws < src_len and source[after_ws] == "=":
                        after_eq = after_ws + 1
                    else:
                        kv = obj_new(kdl_val_cls)
                        kv_set_value(kv, str_val)
                        kv_set_type(kv, None)
                        kv_set_span(kv, None)
                        kv_set_start(kv, entry_start)
                        kv_set_end(kv, tok_end)
                        kv_set_src(kv, src_idx)
                        node_args.append(kv)
                        prev_end = tok_end
                        last_tok_end = tok_end
                        pos = after_ws
                        pending_escline = pe
                        continue

                pos, pending_escline = _skip_inline_ws(source, src_len, after_eq, False)
                if pos < src_len and source[pos] == "(":
                    val_type_raw, _, pos, pending_escline = _read_type_annotation(
                        source, src_len, pos, capture_raw=True
                    )
                    pos, pending_escline = _skip_inline_ws(
                        source, src_len, pos, pending_escline
                    )
                else:
                    val_type_raw = None
                val, val_end = _read_value(source, src_len, pos)
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, val)
                kv_set_type(kv, val_type_raw)
                kv_set_span(kv, None)
                kv_set_start(kv, entry_start)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[str_val] = kv
                pos = val_end
                prev_end = val_end
                last_tok_end = val_end
                pending_escline = False
                continue

            # Fast path 3: number arg
            if ch in digits:
                val, val_end = _read_number(source, src_len, pos)
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, val)
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, entry_start)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end
                prev_end = val_end
                last_tok_end = val_end
                pending_escline = False
                continue

            # Fast path 4: type-annotated arg (type)val
            if ch == "(":
                type_start = pos
                tm = simple_type_match(source, pos)
                if tm is not None and tm.group(1) not in reserved:
                    val_type_raw = tm.group(0)
                    pos = tm.end()
                    pending_escline = False
                    if pos < src_len:
                        vc = source[pos]
                        if (
                            vc in ws_set
                            or vc == "\\"
                            or (
                                vc == "/"
                                and pos + 1 < src_len
                                and source[pos + 1] in "/*"
                            )
                        ):
                            pos, pending_escline = _skip_inline_ws(
                                source, src_len, pos, False
                            )
                else:
                    val_type_raw, type_start, pos, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    pos, pending_escline = _skip_inline_ws(
                        source, src_len, pos, pending_escline
                    )
                if pos < src_len and source[pos] == '"':
                    sm = simple_str_match(source, pos)
                    if sm is not None:
                        val_end = sm.end()
                        if not (
                            val_end == pos + 2
                            and val_end < src_len
                            and source[val_end] == '"'
                        ):
                            val = sm.group(1)
                        else:
                            val, val_end = _read_quoted_or_multiline_string(
                                source, src_len, pos
                            )
                    else:
                        val, val_end = _read_quoted_or_multiline_string(
                            source, src_len, pos
                        )
                else:
                    val, val_end = _read_value(source, src_len, pos)
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, val)
                kv_set_type(kv, val_type_raw)
                kv_set_span(kv, None)
                kv_set_start(kv, type_start)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end
                prev_end = val_end
                last_tok_end = val_end
                pending_escline = False
                continue

            # Path 5: '#' (keyword arg OR raw-string prop/arg)
            if ch == "#":
                val, tok_end, is_str = _read_hash_value(source, src_len, pos)
                pending_escline = False
                if is_str:
                    after_ws, pe = _skip_inline_ws(source, src_len, tok_end, False)
                    if after_ws < src_len and source[after_ws] == "=":
                        pos, pending_escline = _skip_inline_ws(
                            source, src_len, after_ws + 1, False
                        )
                        if pos < src_len and source[pos] == "(":
                            val_type_raw, _, pos, pending_escline = (
                                _read_type_annotation(
                                    source, src_len, pos, capture_raw=True
                                )
                            )
                            pos, pending_escline = _skip_inline_ws(
                                source, src_len, pos, pending_escline
                            )
                        else:
                            val_type_raw = None
                        pval, val_end = _read_value(source, src_len, pos)
                        kv = obj_new(kdl_val_cls)
                        kv_set_value(kv, pval)
                        kv_set_type(kv, val_type_raw)
                        kv_set_span(kv, None)
                        kv_set_start(kv, entry_start)
                        kv_set_end(kv, val_end)
                        kv_set_src(kv, src_idx)
                        node_props[val] = kv
                        pos = val_end
                        prev_end = val_end
                        last_tok_end = val_end
                        pending_escline = False
                        continue
                    pos = after_ws
                    pending_escline = pe
                else:
                    pos = tok_end

                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, val)
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, entry_start)
                kv_set_end(kv, tok_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                prev_end = tok_end
                last_tok_end = tok_end
                continue

            # Path 6: '+' / '-' / '.' (number or ident prop/arg) or error
            if ch in "+-" and pos + 1 < src_len and source[pos + 1] in digits:
                val, val_end = _read_number(source, src_len, pos)
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, val)
                kv_set_type(kv, None)
                kv_set_span(kv, None)
                kv_set_start(kv, entry_start)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_args.append(kv)
                pos = val_end
                prev_end = val_end
                last_tok_end = val_end
                pending_escline = False
                continue

            ident_val, tok_end = _read_value(source, src_len, pos)
            pending_escline = False
            after_ws, pe = _skip_inline_ws(source, src_len, tok_end, False)
            if after_ws < src_len and source[after_ws] == "=":
                pos, pending_escline = _skip_inline_ws(
                    source, src_len, after_ws + 1, False
                )
                if pos < src_len and source[pos] == "(":
                    val_type_raw, _, pos, pending_escline = _read_type_annotation(
                        source, src_len, pos, capture_raw=True
                    )
                    pos, pending_escline = _skip_inline_ws(
                        source, src_len, pos, pending_escline
                    )
                else:
                    val_type_raw = None
                pval, val_end = _read_value(source, src_len, pos)
                kv = obj_new(kdl_val_cls)
                kv_set_value(kv, pval)
                kv_set_type(kv, val_type_raw)
                kv_set_span(kv, None)
                kv_set_start(kv, entry_start)
                kv_set_end(kv, val_end)
                kv_set_src(kv, src_idx)
                node_props[ident_val] = kv
                pos = val_end
                prev_end = val_end
                last_tok_end = val_end
                pending_escline = False
                continue

            kv = obj_new(kdl_val_cls)
            kv_set_value(kv, ident_val)
            kv_set_type(kv, None)
            kv_set_span(kv, None)
            kv_set_start(kv, entry_start)
            kv_set_end(kv, tok_end)
            kv_set_src(kv, src_idx)
            node_args.append(kv)
            prev_end = tok_end
            last_tok_end = tok_end
            pos = after_ws
            pending_escline = pe

        # ------------------------------------------------------------------
        # Fast-path node finish or children block entry
        # ------------------------------------------------------------------
        if not need_tail_loop:
            if stop_ch == "\n":
                node._end_offset = last_tok_end
                sm = sep_ws_match(source, pos)
                if sm is not None:
                    if pending_escline and ";" in source[pos : sm.end()]:
                        pending_escline = False
                    pos = sm.end()
                if pos < src_len and (source[pos] == "/" or source[pos] == "\\"):
                    if not (
                        source[pos] == "/"
                        and pos + 1 < src_len
                        and source[pos + 1] == "-"
                    ):
                        pos, pending_escline, _, _ = _skip_separators(
                            source, src_len, pos, pending_escline
                        )
                continue
            if stop_ch == "{":
                pos += 1
                pending_escline = False
                stack.append(node)
                cur_parent = node
                cur_children = node_children
                if pos < src_len:
                    sm = sep_ws_match(source, pos)
                    if sm is not None:
                        pos = sm.end()
                    if pos < src_len and (source[pos] == "/" or source[pos] == "\\"):
                        if not (
                            source[pos] == "/"
                            and pos + 1 < src_len
                            and source[pos + 1] == "-"
                        ):
                            pos, pending_escline, _, _ = _skip_separators(
                                source, src_len, pos, False
                            )
                continue
            if stop_ch == ";" or stop_ch in _NEWLINES:
                node._end_offset = last_tok_end
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, pending_escline
                )
                continue
            if stop_ch == "}" or pos >= src_len:
                node._end_offset = last_tok_end
                if not stack and pos < src_len:
                    raise _make_err(
                        source,
                        pos,
                        "Expected newline or semicolon after node",
                        "expected-eol",
                    )
                continue

        # General tail loop (only entered after /- { ... } in entry loop)
        entered_children = False
        while pos < src_len:
            pos, pending_escline = _skip_inline_ws(
                source, src_len, pos, pending_escline
            )
            if pos >= src_len:
                break
            tc = source[pos]
            if tc == "{":
                pos += 1
                pending_escline = False
                stack.append(node)
                cur_parent = node
                cur_children = node_children
                entered_children = True
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, False
                )
                break
            if tc == "/" and pos + 1 < src_len and source[pos + 1] == "-":
                pos += 2
                pos, pending_escline, _, _ = _skip_separators(
                    source, src_len, pos, False
                )
                if pos < src_len and source[pos] == "{":
                    pos, last_tok_end = _discard_children_block(source, src_len, pos)
                    pos, pending_escline, _, sep_end = _skip_separators(
                        source, src_len, pos, False, track_sep_end=True
                    )
                    if sep_end >= 0:
                        last_tok_end = sep_end
                    continue
                raise _make_err(
                    source,
                    pos,
                    "Slashdash in node tail must precede children block",
                    "slashdash/no-children-block",
                )
            break

        if entered_children:
            continue

        node._end_offset = last_tok_end

        if not stack:
            pos, pending_escline, saw_sep, _ = _skip_separators(
                source, src_len, pos, pending_escline
            )
            if not saw_sep and pos < src_len:
                raise _make_err(
                    source,
                    pos,
                    "Expected newline or semicolon after node",
                    "expected-eol",
                )
        else:
            pos, pending_escline, _, _ = _skip_separators(
                source, src_len, pos, pending_escline
            )

    doc._end_offset = src_len
    return doc
