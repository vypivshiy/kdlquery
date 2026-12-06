from __future__ import annotations

from bisect import bisect_right
import math
import re
from typing import TYPE_CHECKING, Any, Generic, NamedTuple, TypeVar, cast, overload

from .builder import (
    AstBuilder,
    CstBuilder,
    TreeBuilder,
    _EMPTY_SPAN,
    _NULL_BUILDER,
    _NullBuilder,
    _make_kdl_value,
)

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
    Token,
    TokenType,
    _SourceIndex,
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


_UNICODE_SPACES_PATTERN = r"[\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+"
_NEWLINE_PATTERN = r"\r\n|[\n\r\u0085\u000b\u000c\u2028\u2029]"
_SLASHDASH_PATTERN = r"/-"
_DELIM_PATTERN = r"[{}()=;]"
_LINE_COMMENT_PATTERN = r"//[^\n\r\u0085\u000b\u000c\u2028\u2029]*"
_STRING_PATTERN = r'"(?!"")(?:[^"\\\n\r\u0085\u000b\u000c\u2028\u2029]|\\[^\n\r\u0085\u000b\u000c\u2028\u2029])*"'
_HEX_PATTERN = r"[+-]?0[xX][0-9a-fA-F][0-9a-fA-F_]*"
_OCT_PATTERN = r"[+-]?0[oO][0-7][0-7_]*"
_BIN_PATTERN = r"[+-]?0[bB][01][01_]*"
_DECIMAL_PATTERN = r"[+-]?[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9][0-9_]*)?"
_HASH_KW_PATTERN = r"#(?:true|false|null|inf|-inf|nan)"

_NON_IDENT_CHARS = r'\\/(){};\[\]"=\#\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\n\r\u0085\u000b\u000c\u2028\u2029'
_IDENT_CHAR = rf"[^{_NON_IDENT_CHARS}]"
_IDENT_PATTERN = (
    rf"(?:[^0-9+\-.{_NON_IDENT_CHARS}]|\.(?![0-9])|[+-](?![0-9]|\.[0-9])){_IDENT_CHAR}*"
)

_WS_RE = re.compile(_UNICODE_SPACES_PATTERN)

_TOKEN_SCAN_RE = re.compile(
    rf"(?:{_UNICODE_SPACES_PATTERN})?(?:"
    rf"({_IDENT_PATTERN})"  # 1: IDENT
    rf"|({_DELIM_PATTERN})"  # 2: DELIM
    rf"|({_STRING_PATTERN})"  # 3: STR
    rf"|({_NEWLINE_PATTERN})"  # 4: NL
    rf"|({_HEX_PATTERN})"  # 5: NUM_HEX
    rf"|({_OCT_PATTERN})"  # 6: NUM_OCT
    rf"|({_BIN_PATTERN})"  # 7: NUM_BIN
    rf"|({_DECIMAL_PATTERN})"  # 8: NUM_DEC
    rf"|({_HASH_KW_PATTERN})"  # 9: HASH_KW
    rf"|({_LINE_COMMENT_PATTERN})"  # 10: LINE_COMMENT
    rf"|({_SLASHDASH_PATTERN})"  # 11: SLASHDASH
    rf")"
)

_DELIM_MAP: dict[str, TokenType] = {
    "{": TokenType.LBRACE,
    "}": TokenType.RBRACE,
    "(": TokenType.LPAREN,
    ")": TokenType.RPAREN,
    "=": TokenType.EQUAL,
    ";": TokenType.SEMI,
}

_HASH_KEYWORDS: tuple[tuple[str, TokenType, Any], ...] = (
    ("#true", TokenType.BOOL, True),
    ("#false", TokenType.BOOL, False),
    ("#null", TokenType.NULL, None),
    ("#-inf", TokenType.KEYWORD_NUMBER, -math.inf),
    ("#inf", TokenType.KEYWORD_NUMBER, math.inf),
    ("#nan", TokenType.KEYWORD_NUMBER, math.nan),
)

_HASH_KW_VALS: dict[str, tuple[TokenType, Any]] = {
    kw: (typ, val) for kw, typ, val in _HASH_KEYWORDS
}

_BLOCK_COMMENT_SEARCH_RE = re.compile(r"/\*|\*/")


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


class RawToken(NamedTuple):
    typ: TokenType
    raw: str
    value: Any
    start_offset: int
    end_offset: int

    @property
    def start(self) -> int:
        return self.start_offset

    @property
    def end(self) -> int:
        return self.end_offset


class KDLLexer:
    def __init__(self, source: str):
        _validate_source(source)
        self.source = source
        self._line_starts_cache: list[int] | None = None
        self._pending_escline: bool = False

    @property
    def _line_starts(self) -> list[int]:
        ls = self._line_starts_cache
        if ls is None:
            ls = _build_line_starts(self.source)
            self._line_starts_cache = ls
        return ls

    def offset_to_position(self, offset: int) -> Position:
        return _offset_to_position(self._line_starts, offset)

    def tokenize_raw(self) -> list[RawToken]:
        source = self.source
        src_len = len(source)
        tokens: list[RawToken] = []
        append = tokens.append
        finditer = _TOKEN_SCAN_RE.finditer
        ws_match = _WS_RE.match
        new_tuple = _new_tuple
        raw_tok_cls = RawToken
        delim_map = _DELIM_MAP
        hash_kw_vals = _HASH_KW_VALS
        reserved = _RESERVED_BARE_IDS
        decode_quoted = _decode_quoted
        parse_int_like = _parse_int_like
        is_ident_continue = _is_ident_continue
        tt_newline = TokenType.NEWLINE
        tt_string = TokenType.STRING
        tt_number = TokenType.NUMBER
        tt_ident = TokenType.IDENT
        tt_slashdash = TokenType.SLASHDASH
        pending_escline = False
        self._pending_escline = False
        pos = 0

        while pos < src_len:
            for m in finditer(source, pos):
                if m.start() != pos:
                    break
                idx = m.lastindex
                tok_start = m.start(idx)  # type: ignore[arg-type]
                end = m.end()

                if idx == 1:  # IDENT
                    raw = m.group(1)
                    if raw in reserved:
                        pos_obj = offset_to_position(self._line_starts, tok_start)
                        raise KDLParseError(
                            f"Reserved identifier {raw!r} is not valid as a bare identifier in KDL2",
                            line=pos_obj.line,
                            col=pos_obj.column,
                            code="reserved-bare-identifier",
                        )
                    pending_escline = False
                    append(
                        new_tuple(raw_tok_cls, (tt_ident, raw, raw, tok_start, end))
                    )
                    pos = end
                elif idx == 2:  # DELIM
                    raw = m.group(2)
                    pending_escline = False
                    append(
                        new_tuple(
                            raw_tok_cls,
                            (delim_map[raw], raw, raw, tok_start, end),
                        )
                    )
                    pos = end
                elif idx == 3:  # STR
                    raw = m.group(3)
                    if "\\" not in raw:
                        str_val = raw[1:-1]
                    else:
                        try:
                            str_val = decode_quoted(raw)
                        except ValueError as exc:
                            pos_obj = offset_to_position(
                                self._line_starts, tok_start
                            )
                            raise KDLParseError(
                                str(exc),
                                line=pos_obj.line,
                                col=pos_obj.column,
                                code="quoted-string/decode",
                            ) from exc
                    pending_escline = False
                    append(
                        new_tuple(
                            raw_tok_cls, (tt_string, raw, str_val, tok_start, end)
                        )
                    )
                    pos = end
                elif idx == 4:  # NL
                    append(
                        new_tuple(
                            raw_tok_cls,
                            (tt_newline, m.group(4), "\n", tok_start, end),
                        )
                    )
                    pos = end
                elif idx == 8:  # NUM_DEC
                    raw = m.group(8)
                    if end < src_len and is_ident_continue(source[end]):
                        pos_obj = offset_to_position(self._line_starts, tok_start)
                        raise KDLParseError(
                            f"Invalid number: {raw!r} immediately followed by {source[end]!r}",
                            line=pos_obj.line,
                            col=pos_obj.column,
                            code="number/invalid-trailing",
                        )
                    clean = raw.replace("_", "") if "_" in raw else raw
                    num_val: int | float = (
                        float(clean)
                        if ("." in clean or "e" in clean or "E" in clean)
                        else int(clean)
                    )
                    pending_escline = False
                    append(
                        new_tuple(
                            raw_tok_cls, (tt_number, raw, num_val, tok_start, end)
                        )
                    )
                    pos = end
                elif idx == 9:  # HASH_KW
                    raw = m.group(9)
                    if end < src_len and is_ident_continue(source[end]):
                        pos_obj = offset_to_position(self._line_starts, tok_start)
                        raise KDLParseError(
                            f"Unexpected character {raw[0]!r}",
                            line=pos_obj.line,
                            col=pos_obj.column,
                            code="unexpected-character",
                        )
                    kw_typ, kw_val = hash_kw_vals[raw]
                    pending_escline = False
                    append(
                        new_tuple(
                            raw_tok_cls, (kw_typ, raw, kw_val, tok_start, end)
                        )
                    )
                    pos = end
                elif idx == 10:  # LINE_COMMENT
                    if pending_escline:
                        pos_obj = offset_to_position(self._line_starts, tok_start)
                        raise KDLParseError(
                            "Single-line comment '//' cannot follow an escline '\\' across lines "
                            "because it silently terminates the node in KDL. Use block comments '/* ... */', "
                            "or place comments before the node or after its definition.",
                            line=pos_obj.line,
                            col=pos_obj.column,
                            code="escline-comment-continuation",
                        )
                    pos = end
                elif idx == 11:  # SLASHDASH
                    pending_escline = False
                    append(
                        new_tuple(
                            raw_tok_cls, (tt_slashdash, "/-", "/-", tok_start, end)
                        )
                    )
                    pos = end
                else:  # NUM_HEX (5), NUM_OCT (6), NUM_BIN (7)
                    raw = m.group(idx)  # type: ignore[arg-type]
                    if end < src_len and is_ident_continue(source[end]):
                        pos_obj = offset_to_position(self._line_starts, tok_start)
                        raise KDLParseError(
                            f"Invalid number: {raw!r} immediately followed by {source[end]!r}",
                            line=pos_obj.line,
                            col=pos_obj.column,
                            code="number/invalid-trailing",
                        )
                    base = 16 if idx == 5 else (8 if idx == 6 else 2)
                    num_val = parse_int_like(raw, base)
                    pending_escline = False
                    append(
                        new_tuple(
                            raw_tok_cls, (tt_number, raw, num_val, tok_start, end)
                        )
                    )
                    pos = end

            if pos >= src_len:
                break

            # Skip any leading whitespace before checking fallback token at pos
            ws_m = ws_match(source, pos)
            if ws_m is not None:
                pos = ws_m.end()
                if pos >= src_len:
                    break

            # Fallback for tokens not matched by _TOKEN_SCAN_RE
            ch = source[pos]
            if source.startswith("/*", pos):
                pos = self._consume_block_comment(pos)
                continue

            if ch == "\\":
                self._pending_escline = pending_escline
                new_pos = self._try_consume_escline(pos)
                pending_escline = self._pending_escline
                if new_pos is not None:
                    pos = new_pos
                    continue
                pos_obj = offset_to_position(self._line_starts, pos)
                raise KDLParseError(
                    "Unexpected character '\\'",
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="unexpected-character",
                )

            if ch == "#":
                tok, new_pos = self._read_hash_prefixed(pos)
                if tok is not None:
                    pending_escline = False
                    append(tok)
                    pos = new_pos
                    continue
                pos_obj = offset_to_position(self._line_starts, pos)
                raise KDLParseError(
                    "Unexpected character '#'",
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="unexpected-character",
                )

            if ch == '"':
                tok, new_pos = self._read_quoted_or_multiline_string(pos)
                pending_escline = False
                append(tok)
                pos = new_pos
                continue

            pos_obj = offset_to_position(self._line_starts, pos)
            raise KDLParseError(
                f"Unexpected character {ch!r}",
                line=pos_obj.line,
                col=pos_obj.column,
                code="unexpected-character",
            )

        self._pending_escline = pending_escline
        append(new_tuple(raw_tok_cls, (TokenType.EOF, "", None, src_len, src_len)))
        return tokens

    def tokenize(self) -> list[Token]:
        raw_tokens = self.tokenize_raw()
        line_starts = self._line_starts
        tokens: list[Token] = []
        for typ, raw, val, start_off, end_off in raw_tokens:
            start_pos = _offset_to_position(line_starts, start_off)
            end_pos = (
                start_pos
                if end_off == start_off
                else _offset_to_position(line_starts, end_off)
            )
            tokens.append(Token(typ, raw, val, Span(start_pos, end_pos)))
        return tokens

    def _try_consume_escline(self, pos: int) -> int | None:
        # escline := '\\' ws* (single-line-comment | newline | eof)
        source = self.source
        src_len = len(source)
        p = pos + 1

        while p < src_len and source[p] in _UNICODE_SPACES:
            p += 1

        if p + 1 < src_len and source[p] == "/" and source[p + 1] == "/":
            p += 2
            m = _NEWLINE_RE.search(source, p)
            if m:
                p = m.start()
            else:
                p = src_len

        if p >= src_len:
            self._pending_escline = False
            return p

        if source.startswith("\r\n", p):
            self._pending_escline = True
            return p + 2

        if source[p] in _NEWLINES:
            self._pending_escline = True
            return p + 1

        return None

    def _consume_block_comment(self, pos: int) -> int:
        source = self.source
        p = pos + 2
        depth = 1
        while depth > 0:
            m = _BLOCK_COMMENT_SEARCH_RE.search(source, p)
            if m is None:
                pos_obj = _offset_to_position(self._line_starts, pos)
                raise KDLParseError(
                    "Unterminated block comment",
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="block-comment/unterminated",
                )
            if m.group(0) == "/*":
                depth += 1
            else:
                depth -= 1
            p = m.end()
        return p

    def _read_hash_prefixed(self, pos: int) -> tuple[RawToken | None, int]:
        source = self.source
        src_len = len(source)

        for kw, typ, val in _HASH_KEYWORDS:
            if source.startswith(kw, pos):
                kw_len = len(kw)
                after = pos + kw_len
                if after >= src_len or not _is_ident_continue(source[after]):
                    return RawToken(typ, kw, val, pos, after), after

        j = pos
        while j < src_len and source[j] == "#":
            j += 1
        hashes = j - pos

        if j >= src_len or source[j] != '"':
            return None, pos

        qlen = 3 if source.startswith('"""', j) else 1
        opening_len = hashes + qlen
        closing = ('"""' if qlen == 3 else '"') + ("#" * hashes)
        content_start = pos + opening_len

        pos_obj = _offset_to_position(self._line_starts, pos)

        if qlen == 3:
            if content_start < src_len and not (
                source.startswith("\r\n", content_start)
                or source[content_start] in _NEWLINES
            ):
                raise KDLParseError(
                    "Multiline raw string must begin with a newline immediately after opening delimiter",
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="multiline-raw-string/no-leading-newline",
                )

        close_idx = source.find(closing, content_start)
        if qlen == 1:
            nl_match = _NEWLINE_RE.search(source, content_start)
            if nl_match is not None and (
                close_idx == -1 or nl_match.start() < close_idx
            ):
                raise KDLParseError(
                    "Newline in single-quote raw string",
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="raw-string/newline",
                )

        if close_idx == -1:
            raise KDLParseError(
                "Unterminated raw string",
                line=pos_obj.line,
                col=pos_obj.column,
                code="raw-string/unterminated",
            )

        content = source[content_start:close_idx]
        end_idx = close_idx + len(closing)
        raw = source[pos:end_idx]

        if qlen == 3:
            try:
                value = _decode_multiline(content, is_raw=True)
            except ValueError as exc:
                raise KDLParseError(
                    str(exc),
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="multiline-raw-string/decode",
                ) from exc
        else:
            value = content

        return RawToken(TokenType.STRING, raw, value, pos, end_idx), end_idx

    def _read_quoted_or_multiline_string(self, pos: int) -> tuple[RawToken, int]:
        source = self.source
        src_len = len(source)
        pos_obj = _offset_to_position(self._line_starts, pos)

        if source.startswith('"""', pos):
            content_start = pos + 3
            if content_start < src_len and not (
                source.startswith("\r\n", content_start)
                or source[content_start] in _NEWLINES
            ):
                raise KDLParseError(
                    'Multiline string must begin with a newline immediately after opening """',
                    line=pos_obj.line,
                    col=pos_obj.column,
                    code="multiline-string/no-leading-newline",
                )

            p = content_start
            while p < src_len:
                if source.startswith('"""', p):
                    content = source[content_start:p]
                    end_pos = p + 3
                    raw = source[pos:end_pos]
                    try:
                        value = _decode_multiline(content, is_raw=False)
                    except ValueError as exc:
                        raise KDLParseError(
                            str(exc),
                            line=pos_obj.line,
                            col=pos_obj.column,
                            code="multiline-string/decode",
                        ) from exc
                    return RawToken(TokenType.STRING, raw, value, pos, end_pos), end_pos

                if source[p] == "\\":
                    new_p = self._try_consume_escline(p)
                    if new_p is not None:
                        p = new_p
                        continue
                    p += 1
                    if p < src_len:
                        p += 1
                    continue

                if source.startswith("\r\n", p):
                    p += 2
                    continue

                p += 1

            raise KDLParseError(
                "Unterminated multiline string",
                line=pos_obj.line,
                col=pos_obj.column,
                code="multiline-string/unterminated",
            )

        p = pos + 1
        while p < src_len:
            ch = source[p]
            if ch == "\\":
                p += 1
                if p >= src_len:
                    break
                if source.startswith("\r\n", p):
                    p += 2
                    while p < src_len:
                        if source.startswith("\r\n", p):
                            p += 2
                        elif source[p] in _NEWLINES or source[p] in _UNICODE_SPACES:
                            p += 1
                        else:
                            break
                elif source[p] in _UNICODE_SPACES or source[p] in _NEWLINES:
                    while p < src_len:
                        if source.startswith("\r\n", p):
                            p += 2
                        elif source[p] in _NEWLINES or source[p] in _UNICODE_SPACES:
                            p += 1
                        else:
                            break
                else:
                    p += 1
                continue

            if ch in _NEWLINES:
                nl_pos = _offset_to_position(self._line_starts, p)
                raise KDLParseError(
                    "Newline in quoted string",
                    line=nl_pos.line,
                    col=nl_pos.column,
                    code="quoted-string/newline",
                )

            if ch == '"':
                end_pos = p + 1
                raw = source[pos:end_pos]
                try:
                    value = _decode_quoted(raw)
                except ValueError as exc:
                    raise KDLParseError(
                        str(exc),
                        line=pos_obj.line,
                        col=pos_obj.column,
                        code="quoted-string/decode",
                    ) from exc
                return RawToken(TokenType.STRING, raw, value, pos, end_pos), end_pos

            p += 1

        raise KDLParseError(
            "Unterminated quoted string",
            line=pos_obj.line,
            col=pos_obj.column,
            code="quoted-string/unterminated",
        )


class KDL2CSTParser:
    def parse(self, source: str) -> CSTDocument:
        return _parse_cst_fast(source)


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


T = TypeVar("T")

_VALUE_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.STRING,
        TokenType.NUMBER,
        TokenType.BOOL,
        TokenType.NULL,
        TokenType.KEYWORD_NUMBER,
        TokenType.IDENT,
    }
)


_NODE_TERMINATOR_TYPES: frozenset[TokenType] = frozenset(
    {TokenType.NEWLINE, TokenType.SEMI, TokenType.RBRACE, TokenType.EOF}
)
_NODE_ENTRY_STOP_TYPES: frozenset[TokenType] = frozenset(
    {TokenType.NEWLINE, TokenType.SEMI, TokenType.RBRACE, TokenType.EOF, TokenType.LBRACE}
)
_SEPARATOR_TYPES: frozenset[TokenType] = frozenset({TokenType.NEWLINE, TokenType.SEMI})
_IDENT_TOKEN_TYPES: frozenset[TokenType] = frozenset({TokenType.IDENT, TokenType.STRING})
_EMPTY_EOF_TOKEN = RawToken(TokenType.EOF, "", None, 0, 0)


class _Parser(Generic[T]):
    @overload
    def __init__(
        self: _Parser[CSTDocument],
        tokens: list[RawToken] | list[Token],
        source: str | None = None,
        builder: None = None,
        line_starts: list[int] | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: _Parser[T],
        tokens: list[RawToken] | list[Token],
        source: str | None = None,
        builder: TreeBuilder[T] = ...,
        line_starts: list[int] | None = None,
    ) -> None: ...

    def __init__(
        self,
        tokens: list[RawToken] | list[Token],
        source: str | None = None,
        builder: TreeBuilder[Any] | None = None,
        line_starts: list[int] | None = None,
    ):
        self.source = source
        self.i = 0
        if builder is None:
            self.builder: TreeBuilder[Any] = CstBuilder()
        else:
            self.builder = builder

        self._offset_map: dict[int, Position] | None = None
        if tokens and isinstance(tokens[0], Token):
            adapted_tokens: list[RawToken] = []
            offset_map: dict[int, Position] = {}
            for t in tokens:
                adapted_tokens.append(
                    RawToken(
                        t.typ,
                        t.raw,
                        t.value,
                        t.span.start.offset,
                        t.span.end.offset,
                    )
                )
                offset_map[t.span.start.offset] = t.span.start
                offset_map[t.span.end.offset] = t.span.end
            self.tokens: list[RawToken] = adapted_tokens
            self._offset_map = offset_map
        else:
            self.tokens = cast(list[RawToken], tokens)

        if not self.tokens:
            self.tokens = [_EMPTY_EOF_TOKEN]
        self._n: int = len(self.tokens)
        self._eof: RawToken = self.tokens[-1]

        if line_starts is not None:
            self._line_starts: list[int] | None = line_starts
        elif source is not None and type(self.builder) is not AstBuilder:
            self._line_starts = _build_line_starts(source)
        else:
            self._line_starts = None

        self._line_idx: int = 0
        self._source_index: _SourceIndex | None = (
            _SourceIndex(source, line_starts)
            if (source is not None and type(self.builder) is AstBuilder)
            else None
        )

    def _pos_from_line_starts(self, ls: list[int], offset: int) -> Position:
        idx = self._line_idx
        n = len(ls)
        if idx < n and ls[idx] <= offset:
            if idx + 1 >= n or offset < ls[idx + 1]:
                return _new_tuple(Position, (offset, idx + 1, offset - ls[idx] + 1))
            idx += 1
            if idx + 1 >= n or offset < ls[idx + 1]:
                self._line_idx = idx
                return _new_tuple(Position, (offset, idx + 1, offset - ls[idx] + 1))
        idx = bisect_right(ls, offset) - 1
        if idx < 0:
            idx = 0
        self._line_idx = idx
        return _new_tuple(Position, (offset, idx + 1, offset - ls[idx] + 1))

    def _pos(self, offset: int) -> Position:
        ls = self._line_starts
        if ls is None and self.source is not None:
            if self._source_index is not None and self._source_index._line_starts is not None:
                ls = self._source_index._line_starts
            else:
                ls = _build_line_starts(self.source)
                if self._source_index is not None:
                    self._source_index._line_starts = ls
            self._line_starts = ls
        if ls is not None:
            return self._pos_from_line_starts(ls, offset)
        if self._offset_map is not None and offset in self._offset_map:
            return self._offset_map[offset]
        return _new_tuple(Position, (offset, 1, offset + 1))

    def _span(self, start_offset: int, end_offset: int) -> Span:
        ls = self._line_starts
        if ls is not None:
            start_pos = self._pos_from_line_starts(ls, start_offset)
            end_pos = (
                start_pos
                if end_offset == start_offset
                else self._pos_from_line_starts(ls, end_offset)
            )
            return _new_tuple(Span, (start_pos, end_pos))
        start_pos = self._pos(start_offset)
        end_pos = start_pos if end_offset == start_offset else self._pos(end_offset)
        return _new_tuple(Span, (start_pos, end_pos))

    def parse_document(self) -> T:
        tokens = self.tokens
        tt_eof = TokenType.EOF
        tt_slashdash = TokenType.SLASHDASH
        seps = _SEPARATOR_TYPES

        self._skip_separators()
        start_offset = tokens[self.i].start_offset

        while tokens[self.i].typ != tt_eof:
            if tokens[self.i].typ == tt_slashdash:
                self.i += 1
                self._skip_separators()
                self._parse_discarded_component(allow_node=True)
                consumed = self._consume_terminators()
                if not consumed and tokens[self.i].typ != tt_eof:
                    raise self._error_here(
                        "Expected newline or semicolon after node",
                        code="expected-eol",
                    )
                self._skip_separators()
                continue

            self._parse_node()
            i = self.i
            if tokens[i].typ in seps:
                i += 1
                while tokens[i].typ in seps:
                    i += 1
                self.i = i
            elif tokens[i].typ != tt_eof:
                raise self._error_here(
                    "Expected newline or semicolon after node",
                    code="expected-eol",
                )

        if self._source_index is not None:
            doc = cast(AstBuilder, self.builder).doc
            doc._span = None
            doc._start_offset = start_offset
            doc._end_offset = tokens[self.i].end_offset
            doc._source_index = self._source_index
            return doc  # type: ignore[return-value]

        if self.builder is _NULL_BUILDER or type(self.builder) is _NullBuilder:
            doc_span = _EMPTY_SPAN
        else:
            doc_span = self._span(start_offset, tokens[self.i].end_offset)
        res = self.builder.finish_document(doc_span)
        return res  # type: ignore[no-any-return]

    def _parse_discarded_component(self, *, allow_node: bool) -> None:
        # Slashdash can drop node / argument / property / children block.
        # We parse and discard exactly one component.
        if self._at(TokenType.LBRACE):
            self._discard_children_block()
            return

        saved_builder = self.builder
        self.builder = _NULL_BUILDER
        try:
            if allow_node:
                self._parse_node()
            else:
                self._parse_entry()
        finally:
            self.builder = saved_builder

    def _discard_children_block(self) -> None:
        self._expect(TokenType.LBRACE)
        depth = 1
        while depth > 0:
            tok = self._peek()
            if tok.typ == TokenType.EOF:
                pos = self._pos(tok.start_offset)
                raise KDLParseError(
                    "Unterminated children block",
                    line=pos.line,
                    col=pos.column,
                    code="children-block/unterminated",
                )
            if tok.typ == TokenType.LBRACE:
                depth += 1
            elif tok.typ == TokenType.RBRACE:
                depth -= 1
            self._advance()

    def _parse_node(self) -> None:
        builder = self.builder
        is_null = builder is _NULL_BUILDER or type(builder) is _NullBuilder
        is_ast = type(builder) is AstBuilder
        tokens = self.tokens
        tt_lparen = TokenType.LPAREN
        tt_lbrace = TokenType.LBRACE
        tt_rbrace = TokenType.RBRACE
        tt_slashdash = TokenType.SLASHDASH
        tt_eof = TokenType.EOF
        entry_stops = _NODE_ENTRY_STOP_TYPES
        seps = _SEPARATOR_TYPES
        ident_types = _IDENT_TOKEN_TYPES

        # Fast-path type annotation check (most nodes have no type annotation)
        if tokens[self.i].typ == tt_lparen:
            node_type_raw, type_start_offset, type_end_offset = (
                self._try_consume_type_annotation(is_null=is_null)
            )
        else:
            node_type_raw = None
            type_start_offset = -1
            type_end_offset = -1

        name_tok = tokens[self.i]
        if name_tok.typ not in ident_types:
            raise self._error_tok(
                name_tok,
                f"Expected identifier, got {name_tok.typ}",
                code="expected-identifier",
            )
        self.i += 1
        node_start_offset = (
            type_start_offset if type_start_offset >= 0 else name_tok.start_offset
        )
        prev_end = name_tok.end_offset

        ast_node: Any = None
        if is_ast:
            ast_builder = cast(AstBuilder, builder)
            ast_node = ast_builder._start_node_fast(name_tok.value, node_type_raw)
            start_span = _EMPTY_SPAN
            name_span = _EMPTY_SPAN
        elif is_null:
            type_span: Span | None = None
            name_span = _EMPTY_SPAN
            start_span = _EMPTY_SPAN
            builder.start_node(
                str(name_tok.value),
                node_type_raw,
                start_span,
                name_raw=name_tok.raw,
                name_span=name_span,
                type_span=type_span,
            )
        else:
            type_span = (
                self._span(type_start_offset, type_end_offset)
                if type_start_offset >= 0
                else None
            )
            name_span = self._span(name_tok.start_offset, name_tok.end_offset)
            start_span = _new_tuple(
                Span,
                (
                    type_span.start if type_span is not None else name_span.start,
                    name_span.end,
                ),
            )
            if type(builder) is CstBuilder:
                builder._start_node_fast(
                    str(name_tok.value),
                    name_tok.raw,
                    name_span,
                    node_type_raw,
                    type_span,
                    start_span,
                )
            else:
                builder.start_node(
                    str(name_tok.value),
                    node_type_raw,
                    start_span,
                    name_raw=name_tok.raw,
                    name_span=name_span,
                    type_span=type_span,
                )

        has_children_block = False

        while True:
            next_tok = tokens[self.i]
            nt = next_tok.typ
            if nt in entry_stops:
                break
            if nt == tt_slashdash:
                self.i += 1
                self._skip_separators()
                if tokens[self.i].typ == tt_lbrace:
                    self._discard_children_block()
                    break
                self._parse_discarded_component(allow_node=False)
                continue
            # Require Node Space before each entry
            if next_tok.start_offset == prev_end:
                raise self._error_tok(
                    next_tok,
                    "Expected whitespace before entry",
                    code="expected-whitespace",
                )
            prev_end = self._parse_entry(ast_node)

        while True:
            cur_typ = tokens[self.i].typ
            if cur_typ == tt_slashdash:
                self.i += 1
                self._skip_separators()
                if tokens[self.i].typ == tt_lbrace:
                    self._discard_children_block()
                    self._skip_separators()
                    continue
                raise self._error_here(
                    "Slashdash in node tail must precede children block",
                    code="slashdash/no-children-block",
                )

            if cur_typ != tt_lbrace:
                break
            lbrace = tokens[self.i]
            self.i += 1
            if has_children_block:
                raise self._error_here(
                    "Node cannot have multiple children blocks",
                    code="node/multiple-children-blocks",
                )
            has_children_block = True
            if not is_ast:
                lbrace_span = (
                    _EMPTY_SPAN
                    if is_null
                    else self._span(lbrace.start_offset, lbrace.end_offset)
                )
                builder.start_children(lbrace_span)

            i = self.i
            while tokens[i].typ in seps:
                i += 1
            self.i = i

            while tokens[self.i].typ != tt_rbrace:
                cur_typ = tokens[self.i].typ
                if cur_typ == tt_slashdash:
                    self.i += 1
                    self._skip_separators()
                    self._parse_discarded_component(allow_node=True)
                    self._skip_separators()
                    continue

                if cur_typ == tt_eof:
                    raise self._error_here(
                        "Unterminated children block",
                        code="children-block/unterminated",
                    )
                self._parse_node()
                i = self.i
                while tokens[i].typ in seps:
                    i += 1
                self.i = i

            rbrace = tokens[self.i]
            self.i += 1
            if not is_ast:
                children_block_span = (
                    _EMPTY_SPAN
                    if is_null
                    else _new_tuple(
                        Span, (lbrace_span.start, self._pos(rbrace.end_offset))
                    )
                )
                builder.end_children(children_block_span)

        if is_ast:
            end_offset = (
                tokens[self.i - 1].end_offset if self.i > 0 else name_tok.end_offset
            )
            src_idx = self._source_index
            if src_idx is not None:
                ast_node._span = None
                ast_node._start_offset = node_start_offset
                ast_node._end_offset = end_offset
                ast_node._source_index = src_idx
            else:
                ast_node.span = self._span(node_start_offset, end_offset)
            cast(AstBuilder, builder)._stack.pop()
        elif is_null:
            builder.end_node(_EMPTY_SPAN)
        else:
            end_pos = (
                self._pos(tokens[self.i - 1].end_offset)
                if self.i > 0
                else name_span.end
            )
            builder.end_node(_new_tuple(Span, (start_span.start, end_pos)))

    def _parse_entry(self, ast_node: Any = None) -> int:
        builder = self.builder
        is_ast = ast_node is not None
        is_null = (not is_ast) and (
            builder is _NULL_BUILDER or type(builder) is _NullBuilder
        )
        tokens = self.tokens
        i = self.i
        tok0 = tokens[i]

        key_tok: RawToken | None = None
        if (
            tok0.typ in _IDENT_TOKEN_TYPES
            and i + 1 < self._n
            and tokens[i + 1].typ == TokenType.EQUAL
        ):
            key_tok = tok0
            i += 2
            self.i = i
            tok0 = tokens[i]

        if tok0.typ == TokenType.LPAREN:
            val_type_raw, type_start_offset, type_end_offset = (
                self._try_consume_type_annotation(is_null=is_null)
            )
            i = self.i
            val_tok = tokens[i]
        else:
            val_type_raw = None
            type_start_offset = -1
            type_end_offset = -1
            val_tok = tok0

        if val_tok.typ not in _VALUE_TOKEN_TYPES:
            raise self._error_tok(
                val_tok, f"Expected value, got {val_tok.typ}", code="expected-value"
            )
        self.i = i + 1
        val = val_tok.value

        if is_ast:
            src_idx = self._source_index
            if key_tok is not None:
                if src_idx is not None:
                    ast_node.properties[key_tok.value] = _make_kdl_value._from_offsets(
                        val,
                        val_type_raw,
                        key_tok.start_offset,
                        val_tok.end_offset,
                        src_idx,
                    )
                else:
                    entry_span = self._span(key_tok.start_offset, val_tok.end_offset)
                    ast_node.properties[key_tok.value] = _make_kdl_value(
                        val, entry_span, val_type_raw
                    )
            else:
                val_start = (
                    type_start_offset
                    if type_start_offset >= 0
                    else val_tok.start_offset
                )
                if src_idx is not None:
                    ast_node.args.append(
                        _make_kdl_value._from_offsets(
                            val,
                            val_type_raw,
                            val_start,
                            val_tok.end_offset,
                            src_idx,
                        )
                    )
                else:
                    val_span = self._span(val_start, val_tok.end_offset)
                    ast_node.args.append(_make_kdl_value(val, val_span, val_type_raw))
            return val_tok.end_offset

        is_bare_ident = val_tok.typ == TokenType.IDENT and type_start_offset < 0
        if val_tok.typ == TokenType.IDENT:
            val = str(val)

        if is_null:
            type_span: Span | None = None
            val_span = _EMPTY_SPAN
            val_raw = val_tok.raw
        elif type_start_offset >= 0:
            type_span = self._span(type_start_offset, type_end_offset)
            val_span = _new_tuple(
                Span, (type_span.start, self._pos(val_tok.end_offset))
            )
            val_raw = self._slice(type_start_offset, val_tok.end_offset)
        else:
            type_span = None
            val_span = self._span(val_tok.start_offset, val_tok.end_offset)
            val_raw = val_tok.raw

        if key_tok is not None:
            if is_null:
                key_span = _EMPTY_SPAN
                entry_span = _EMPTY_SPAN
            else:
                key_span = self._span(key_tok.start_offset, key_tok.end_offset)
                entry_span = _new_tuple(Span, (key_span.start, val_span.end))

            if type(builder) is CstBuilder:
                builder._add_prop_fast(
                    str(key_tok.value),
                    key_tok.raw,
                    key_span,
                    val,
                    val_raw,
                    val_span,
                    val_type_raw,
                    type_span,
                    is_bare_ident,
                    entry_span,
                )
            else:
                builder.add_prop(
                    str(key_tok.value),
                    val,
                    val_type_raw,
                    entry_span,
                    key_raw=key_tok.raw,
                    key_span=key_span,
                    value_raw=val_raw,
                    value_span=val_span,
                    type_span=type_span,
                    is_bare_ident=is_bare_ident,
                )
        else:
            if type(builder) is CstBuilder:
                builder._add_arg_fast(
                    val,
                    val_raw,
                    val_span,
                    val_type_raw,
                    type_span,
                    is_bare_ident,
                    val_span,
                )
            else:
                builder.add_arg(
                    val,
                    val_type_raw,
                    val_span,
                    raw=val_raw,
                    value_span=val_span,
                    type_span=type_span,
                    is_bare_ident=is_bare_ident,
                )

        return val_tok.end_offset

    def _try_consume_type_annotation(
        self, *, is_null: bool
    ) -> tuple[str | None, int, int]:
        tokens = self.tokens
        i = self.i
        if tokens[i].typ != TokenType.LPAREN:
            return None, -1, -1
        lparen = tokens[i]
        self.i = i + 1
        self._consume_identifier_token()
        rparen = self._expect(TokenType.RPAREN)
        start_offset = lparen.start_offset
        end_offset = rparen.end_offset
        raw = None if is_null else self._slice(start_offset, end_offset)
        return raw, start_offset, end_offset

    def _consume_identifier_token(self) -> RawToken:
        tok = self.tokens[self.i]
        if tok.typ not in _IDENT_TOKEN_TYPES:
            raise self._error_tok(
                tok, f"Expected identifier, got {tok.typ}", code="expected-identifier"
            )
        self.i += 1
        return tok

    def _consume_value_token(self) -> RawToken:
        tok = self.tokens[self.i]
        if tok.typ not in _VALUE_TOKEN_TYPES:
            raise self._error_tok(
                tok, f"Expected value, got {tok.typ}", code="expected-value"
            )
        self.i += 1
        return tok

    def _is_node_terminator(self) -> bool:
        return self.tokens[self.i].typ in _NODE_TERMINATOR_TYPES

    def _consume_terminators(self) -> bool:
        tokens = self.tokens
        seps = _SEPARATOR_TYPES
        i = self.i
        if tokens[i].typ not in seps:
            return False
        i += 1
        while tokens[i].typ in seps:
            i += 1
        self.i = i
        return True

    def _skip_separators(self) -> None:
        tokens = self.tokens
        seps = _SEPARATOR_TYPES
        i = self.i
        while tokens[i].typ in seps:
            i += 1
        self.i = i

    def _is_identifier_token(self, tok: RawToken) -> bool:
        return tok.typ in _IDENT_TOKEN_TYPES

    def _slice(self, start: int, end: int) -> str:
        if self.source is not None:
            return self.source[start:end]
        out: list[str] = []
        for idx in range(max(0, self.i - 10), min(self._n, self.i + 10)):
            t = self.tokens[idx]
            if t.end_offset <= start:
                continue
            if t.start_offset >= end:
                break
            out.append(t.raw)
        return "".join(out)

    def _at(self, typ: TokenType) -> bool:
        return self.tokens[self.i].typ == typ

    def _match(self, typ: TokenType) -> bool:
        if self.tokens[self.i].typ == typ:
            self.i += 1
            return True
        return False

    def _expect(self, typ: TokenType) -> RawToken:
        tok = self.tokens[self.i]
        if tok.typ != typ:
            raise self._error_tok(
                tok, f"Expected {typ}, got {tok.typ}", code="expected-token"
            )
        self.i += 1
        return tok

    def _advance(self) -> RawToken:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def _peek(self, n: int = 0) -> RawToken:
        idx = self.i + n
        if idx >= self._n:
            return self._eof
        return self.tokens[idx]

    def _prev(self) -> RawToken:
        if self.i == 0:
            return self.tokens[0]
        return self.tokens[self.i - 1]

    def _error_tok(
        self, tok: RawToken, message: str, *, code: str = ""
    ) -> KDLParseError:
        pos = self._pos(tok.start_offset)
        return KDLParseError(
            message,
            line=pos.line,
            col=pos.column,
            code=code,
        )

    def _error_here(self, message: str, *, code: str = "") -> KDLParseError:
        return self._error_tok(self._peek(), message, code=code)


from ._fast_cst_parser import parse_cst_fast as _parse_cst_fast  # noqa: E402
from ._fast_parser import parse_fast as _parse_fast  # noqa: E402

__all__ = [
    "AstBuilder",
    "CSTArgEntry",
    "CSTDocument",
    "CSTEntry",
    "CSTIdentifier",
    "CSTNode",
    "CSTPropEntry",
    "CSTTypeAnnotation",
    "CSTValue",
    "CstBuilder",
    "KDL2CSTParser",
    "KDLParseError",
    "KDLLexer",
    "Position",
    "RawToken",
    "Span",
    "Token",
    "TokenType",
    "TreeBuilder",
    "_Parser",
    "_build_line_starts",
    "_offset_to_position",
    "offset_to_position",
    "parse",
]
