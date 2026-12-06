"""High-performance single-pass KDL 2.0 CST parser for ``KDL2CSTParser.parse()``.

Parses directly from ``source: str`` using an integer cursor, character
dispatch, ASCII bitmap fast-path regexes, and incremental ``(line, col_base)``
tracking — without allocating an intermediate ``RawToken`` list, building a
``line_starts`` table, or calling ``bisect_right()``.
"""

from __future__ import annotations

import gc
import re
from typing import Any

from ._fast_parser import (
    _ASCII_IDENT,
    _ASCII_STR,
    _BARE_IDENT_EXCLUDE,
    _DIGITS,
    _ENTRY_STOP_SET,
    _HASH_FAST,
    _IDENT_MATCH,
    _LINE_COMMENT_MATCH,
    _NODE_HEAD_FAST,
    _NON_IDENT_SET,
    _PROP_FAST_MATCH,
    _RESERVED_TYPES,
    _SEP_CHAR_SEARCH,
    _SEP_CHARS,
    _SEP_WS_MATCH,
    _SIMPLE_STR_MATCH,
    _SIMPLE_TYPE_MATCH,
    _WS_MATCH,
    _consume_block_comment,
    _discard_children_block,
    _discard_entry,
    _discard_node,
    _make_err,
    _raise_missing_ws_or_lex_err,
    _read_hash_value,
    _read_number,
    _read_quoted_or_multiline_string,
    _read_type_annotation,
    _try_consume_escline,
)
from ._syntax import (
    _NEWLINE_RE,
    _NEWLINES,
    _RESERVED_BARE_IDS,
    _UNICODE_SPACES,
    _validate_source,
)
from .types import (
    CSTArgEntry,
    CSTDocument,
    CSTEntry,
    CSTIdentifier,
    CSTNode,
    CSTPropEntry,
    CSTTypeAnnotation,
    CSTValue,
    Position,
    Span,
)

_new_tuple = tuple.__new__
_NEWLINE_FINDITER = _NEWLINE_RE.finditer

# Pure-ASCII bitmap fast-path matchers for CST parsing.
# Separating single-newline (no comment) from multi-newline (with comments)
# avoids .count() / .rfind() on ~95% of lines.
_CST_ENTRY_FAST = re.compile(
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
    r"|(\n)[ \t]*(?=[A-Za-z_}(]|$)"  # 14: end node + single newline
    r"|(\n[ \t]*(?://[\x20-\x7e\t]*\n[ \t]*)+)(?=[A-Za-z_}(]|$)"  # 15: end node + comment line(s)
).match

_CST_RBRACE_SINGLE_FAST = re.compile(r"\}[ \t]*(\n)[ \t]*(?=[A-Za-z_}(]|$)").match

_CST_RBRACE_COMMENT_FAST = re.compile(
    r"\}[ \t]*\n[ \t]*(?://[\x20-\x7e\t]*\n[ \t]*)+(?=[A-Za-z_}(]|$)"
).match


def _advance_lines(
    source: str, start: int, end: int, line: int, col_base: int
) -> tuple[int, int]:
    """Advance ``(line, col_base)`` across all KDL newlines in ``source[start:end]``."""
    for m in _NEWLINE_FINDITER(source, start, end):
        line += 1
        col_base = 1 - m.end()
    return line, col_base


def _skip_inline_ws_lines(
    source: str,
    src_len: int,
    pos: int,
    pending_escline: bool,
    line: int,
    col_base: int,
) -> tuple[int, bool, int, int]:
    """Skip horizontal spaces, block comments, and esclines while tracking lines."""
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
                    new_pos = _consume_block_comment(source, pos)
                    line, col_base = _advance_lines(
                        source, pos, new_pos, line, col_base
                    )
                    pos = new_pos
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
                    break
            break
        if ch == "\\":
            res = _try_consume_escline(source, src_len, pos)
            if res is None:
                raise _make_err(
                    source, pos, "Unexpected character '\\'", "unexpected-character"
                )
            pos, pending_escline = res
            if pending_escline:
                line += 1
                col_base = 1 - pos
            continue
        break
    return pos, pending_escline, line, col_base


def _skip_separators_lines(
    source: str,
    src_len: int,
    pos: int,
    pending_escline: bool,
    line: int,
    col_base: int,
    *,
    track_sep_end: bool = False,
) -> tuple[int, bool, bool, int, int, Position | None]:
    """Skip whitespace, newlines, semicolons, comments, and esclines while tracking lines.

    Returns ``(new_pos, pending_escline, saw_separator, line, col_base, last_sep_pos)``.
    """
    sep_ws_match = _SEP_WS_MATCH
    sep_chars = _SEP_CHARS
    saw_sep = False
    last_sep_pos: Position | None = None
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
                sep_end = -1
                for idx in range(end - 1, pos - 1, -1):
                    if source[idx] in sep_chars:
                        sep_end = idx + 1
                        break
                if sep_end >= 0:
                    s_line, s_cb = _advance_lines(source, pos, sep_end, line, col_base)
                    last_sep_pos = _new_tuple(
                        Position, (sep_end, s_line, sep_end + s_cb)
                    )
                    line, col_base = _advance_lines(source, sep_end, end, s_line, s_cb)
                else:
                    line, col_base = _advance_lines(source, pos, end, line, col_base)
            else:
                line, col_base = _advance_lines(source, pos, end, line, col_base)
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
                    new_pos = _consume_block_comment(source, pos)
                    line, col_base = _advance_lines(
                        source, pos, new_pos, line, col_base
                    )
                    pos = new_pos
                    continue
            break
        if ch == "\\":
            res = _try_consume_escline(source, src_len, pos)
            if res is None:
                raise _make_err(
                    source, pos, "Unexpected character '\\'", "unexpected-character"
                )
            pos, pending_escline = res
            if pending_escline:
                line += 1
                col_base = 1 - pos
            continue
        break
    return pos, pending_escline, saw_sep, line, col_base, last_sep_pos


def _read_identifier_cst(
    source: str, src_len: int, pos: int, line: int, col_base: int
) -> tuple[str, str, int, int, int]:
    """Read a KDL 2.0 identifier (bare ident or string) at ``pos``.

    Returns ``(value, raw, end_pos, line, col_base)``.
    """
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
                return m.group(1), m.group(0), end, line, col_base
        val, end = _read_quoted_or_multiline_string(source, src_len, pos)
        line, col_base = _advance_lines(source, pos, end, line, col_base)
        return val, source[pos:end], end, line, col_base
    if ch == "#":
        val, end, is_str = _read_hash_value(source, src_len, pos)
        if not is_str:
            raise _make_err(
                source, pos, "Expected identifier, got keyword", "expected-identifier"
            )
        line, col_base = _advance_lines(source, pos, end, line, col_base)
        return val, source[pos:end], end, line, col_base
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
    return raw, raw, m.end(), line, col_base


def _read_value_cst(
    source: str, src_len: int, pos: int, line: int, col_base: int
) -> tuple[Any, str, int, bool, int, int]:
    """Read any KDL 2.0 value at ``pos``.

    Returns ``(value, raw, end_pos, is_bare_ident, line, col_base)``.
    """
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
                return m.group(1), m.group(0), end, False, line, col_base
        s_val, end = _read_quoted_or_multiline_string(source, src_len, pos)
        line, col_base = _advance_lines(source, pos, end, line, col_base)
        return s_val, source[pos:end], end, False, line, col_base
    if ch in _DIGITS:
        n_val, end = _read_number(source, src_len, pos)
        return n_val, source[pos:end], end, False, line, col_base
    if ch == "#":
        h_val, end, is_str = _read_hash_value(source, src_len, pos)
        if is_str:
            line, col_base = _advance_lines(source, pos, end, line, col_base)
        return h_val, source[pos:end], end, False, line, col_base
    if ch in "+-":
        if pos + 1 < src_len:
            nxt = source[pos + 1]
            if nxt in _DIGITS:
                n_val, end = _read_number(source, src_len, pos)
                return n_val, source[pos:end], end, False, line, col_base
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
    return raw, raw, m.end(), True, line, col_base


def _make_prop_val_obj(
    source: str,
    val: Any,
    val_raw: str,
    val_start_pos: Position,
    val_end_pos: Position,
    val_end: int,
    is_bare_ident: bool,
    val_type_ann: CSTTypeAnnotation | None,
    type_start: int,
) -> CSTValue | CSTIdentifier:
    if val_type_ann is not None:
        v_span = _new_tuple(Span, (val_type_ann.span.start, val_end_pos))
        return _new_tuple(
            CSTValue, (val, source[type_start:val_end], v_span, val_type_ann)
        )
    v_span = _new_tuple(Span, (val_start_pos, val_end_pos))
    if is_bare_ident:
        return _new_tuple(CSTIdentifier, (val, val_raw, v_span))
    return _new_tuple(CSTValue, (val, val_raw, v_span, None))


def parse_cst_fast(source: str) -> CSTDocument:
    """Single-pass KDL 2.0 CST parser producing a ``CSTDocument`` directly."""
    _validate_source(source)
    gc_was_enabled = len(source) >= 4096 and gc.isenabled()
    if gc_was_enabled:
        gc.disable()
    try:
        return _parse_cst_fast_impl(source)
    finally:
        if gc_was_enabled:
            gc.enable()


def _parse_cst_fast_impl(source: str) -> CSTDocument:
    src_len = len(source)
    root_nodes: list[CSTNode] = []

    # Bind hot locals
    ws_set = _UNICODE_SPACES
    ws_match = _WS_MATCH
    sep_ws_match = _SEP_WS_MATCH
    ident_match = _IDENT_MATCH
    node_head_fast = _NODE_HEAD_FAST
    entry_fast = _CST_ENTRY_FAST
    rbrace_single_fast = _CST_RBRACE_SINGLE_FAST
    rbrace_comment_fast = _CST_RBRACE_COMMENT_FAST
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

    new_tuple = _new_tuple
    pos_cls = Position
    span_cls = Span
    ta_cls = CSTTypeAnnotation
    id_cls = CSTIdentifier
    val_cls = CSTValue
    arg_cls = CSTArgEntry
    prop_cls = CSTPropEntry
    node_cls = CSTNode
    doc_cls = CSTDocument
    _int = int
    _float = float
    _len = len

    pos = 0
    line = 1
    col_base = 1  # col = offset + col_base (where col_base = 1 - line_start)
    pending_escline = False

    # Skip leading whitespace/separators/comments to find document start position
    if src_len > 0:
        c0 = source[0]
        if c0 in ws_set or c0 in sep_chars or c0 == "/" or c0 == "\\":
            pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                source, src_len, pos, False, line, col_base
            )
    doc_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))

    # Stack frames for open children blocks:
    # (name_id, type_ann, entries, children, node_start_pos, lbrace_start_pos, parent_children)
    stack: list[
        tuple[
            CSTIdentifier,
            CSTTypeAnnotation | None,
            list[CSTEntry],
            list[CSTNode],
            Position,
            Position,
            list[CSTNode],
        ]
    ] = []
    cur_children: list[CSTNode] = root_nodes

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
            (
                p_name_id,
                p_type_ann,
                p_entries,
                p_children,
                p_start_pos,
                p_lbrace_pos,
                parent_children,
            ) = stack.pop()
            cur_children = parent_children

            rbrace_end_off = pos + 1
            rbrace_end_pos = new_tuple(
                pos_cls, (rbrace_end_off, line, rbrace_end_off + col_base)
            )
            children_block_span = new_tuple(span_cls, (p_lbrace_pos, rbrace_end_pos))

            # Ultra-fast path: '}' + single newline + indent + next ASCII node/}/EOF
            rm = rbrace_single_fast(source, pos)
            if rm is not None:
                node_span = new_tuple(span_cls, (p_start_pos, rbrace_end_pos))
                parent_children.append(
                    new_tuple(
                        node_cls,
                        (
                            p_name_id,
                            p_type_ann,
                            p_entries,
                            p_children,
                            node_span,
                            True,
                            children_block_span,
                        ),
                    )
                )
                line += 1
                col_base = 1 - rm.end(1)
                pos = rm.end()
                pending_escline = False
                continue

            rm = rbrace_comment_fast(source, pos)
            if rm is not None:
                node_span = new_tuple(span_cls, (p_start_pos, rbrace_end_pos))
                parent_children.append(
                    new_tuple(
                        node_cls,
                        (
                            p_name_id,
                            p_type_ann,
                            p_entries,
                            p_children,
                            node_span,
                            True,
                            children_block_span,
                        ),
                    )
                )
                end_rm = rm.end()
                line += source.count("\n", pos + 1, end_rm)
                col_base = -source.rfind("\n", pos + 1, end_rm)
                pos = end_rm
                pending_escline = False
                continue

            pos = rbrace_end_off
            last_end_pos = rbrace_end_pos
            pending_escline = False

            # Fast path: '}' immediately followed by newline
            if pos < src_len and source[pos] == "\n":
                node_span = new_tuple(span_cls, (p_start_pos, rbrace_end_pos))
                parent_children.append(
                    new_tuple(
                        node_cls,
                        (
                            p_name_id,
                            p_type_ann,
                            p_entries,
                            p_children,
                            node_span,
                            True,
                            children_block_span,
                        ),
                    )
                )
                sm = sep_ws_match(source, pos)
                if sm is not None:
                    sm_end = sm.end()
                    line, col_base = _advance_lines(source, pos, sm_end, line, col_base)
                    pos = sm_end
                if pos < src_len and (source[pos] == "/" or source[pos] == "\\"):
                    if not (
                        source[pos] == "/"
                        and pos + 1 < src_len
                        and source[pos + 1] == "-"
                    ):
                        pos, pending_escline, _, line, col_base, _ = (
                            _skip_separators_lines(
                                source, src_len, pos, False, line, col_base
                            )
                        )
                continue

            # General tail loop after closing a children block
            while True:
                pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                    source, src_len, pos, pending_escline, line, col_base
                )
                if pos >= src_len:
                    break
                tc = source[pos]
                if tc == "/" and pos + 1 < src_len and source[pos + 1] == "-":
                    pos += 2
                    pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                        source, src_len, pos, False, line, col_base
                    )
                    if pos < src_len and source[pos] == "{":
                        disc_start = pos
                        pos, disc_end = _discard_children_block(source, src_len, pos)
                        line, col_base = _advance_lines(
                            source, disc_start, pos, line, col_base
                        )
                        last_end_pos = new_tuple(
                            pos_cls, (disc_end, line, disc_end + col_base)
                        )
                        pos, pending_escline, _, line, col_base, sep_pos = (
                            _skip_separators_lines(
                                source,
                                src_len,
                                pos,
                                False,
                                line,
                                col_base,
                                track_sep_end=True,
                            )
                        )
                        if sep_pos is not None:
                            last_end_pos = sep_pos
                        continue
                    raise _make_err(
                        source,
                        pos,
                        "Slashdash in node tail must precede children block",
                        "slashdash/no-children-block",
                    )
                if tc == "{":
                    pos_err, _, _, _ = _skip_inline_ws_lines(
                        source, src_len, pos + 1, False, line, col_base
                    )
                    raise _make_err(
                        source,
                        pos_err,
                        "Node cannot have multiple children blocks",
                        "node/multiple-children-blocks",
                    )
                break

            node_span = new_tuple(span_cls, (p_start_pos, last_end_pos))
            parent_children.append(
                new_tuple(
                    node_cls,
                    (
                        p_name_id,
                        p_type_ann,
                        p_entries,
                        p_children,
                        node_span,
                        True,
                        children_block_span,
                    ),
                )
            )

            if not stack:
                pos, pending_escline, saw_sep, line, col_base, _ = (
                    _skip_separators_lines(
                        source, src_len, pos, pending_escline, line, col_base
                    )
                )
                if not saw_sep and pos < src_len:
                    raise _make_err(
                        source,
                        pos,
                        "Expected newline or semicolon after node",
                        "expected-eol",
                    )
            else:
                pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                    source, src_len, pos, pending_escline, line, col_base
                )
            continue

        # Slashdashed node (or slashdashed block inside children)
        if ch == "/" and pos + 1 < src_len and source[pos + 1] == "-":
            pos += 2
            pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                source, src_len, pos, False, line, col_base
            )
            disc_start = pos
            pos, _, pending_escline = _discard_node(source, src_len, pos)
            line, col_base = _advance_lines(source, disc_start, pos, line, col_base)
            if not stack:
                pos, pending_escline, saw_sep, line, col_base, _ = (
                    _skip_separators_lines(
                        source, src_len, pos, pending_escline, line, col_base
                    )
                )
                if not saw_sep and pos < src_len:
                    raise _make_err(
                        source,
                        pos,
                        "Expected newline or semicolon after node",
                        "expected-eol",
                    )
            else:
                pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                    source, src_len, pos, pending_escline, line, col_base
                )
            continue

        # ------------------------------------------------------------------
        # Parse a node: optional (type), name, entries, optional { children }
        # ------------------------------------------------------------------
        node_entries: list[CSTEntry] = []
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
                if node_type_raw is not None:
                    ta_end = pos + _len(node_type_raw)
                    node_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    name_start_pos = new_tuple(
                        pos_cls, (ta_end, line, ta_end + col_base)
                    )
                    ta_span = new_tuple(span_cls, (node_start_pos, name_start_pos))
                    node_type_ann: CSTTypeAnnotation | None = new_tuple(
                        ta_cls, (node_type_raw, ta_span)
                    )
                    name_end = ta_end + _len(name)
                else:
                    node_type_ann = None
                    node_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    name_start_pos = node_start_pos
                    name_end = pos + _len(name)
                name_end_pos = new_tuple(pos_cls, (name_end, line, name_end + col_base))
                name_span = new_tuple(span_cls, (name_start_pos, name_end_pos))
                name_id = new_tuple(id_cls, (name, name, name_span))
                pos = hm.end()

                # Populate first property if batched into _NODE_HEAD_FAST
                if hli != 2:
                    k = hm[3]
                    k_start = name_end + 1
                    k_end = k_start + _len(k)
                    v_start = k_end + 1
                    k_start_pos = new_tuple(
                        pos_cls, (k_start, line, k_start + col_base)
                    )
                    k_end_pos = new_tuple(pos_cls, (k_end, line, k_end + col_base))
                    v_start_pos = new_tuple(
                        pos_cls, (v_start, line, v_start + col_base)
                    )
                    v_end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    k_id = new_tuple(
                        id_cls, (k, k, new_tuple(span_cls, (k_start_pos, k_end_pos)))
                    )
                    v_span = new_tuple(span_cls, (v_start_pos, v_end_pos))
                    if hli == 4:
                        v_obj: CSTValue | CSTIdentifier = new_tuple(
                            val_cls, (hm[4], source[v_start:pos], v_span, None)
                        )
                    elif hli == 5:
                        raw_n = hm[5]
                        v_obj = new_tuple(
                            val_cls,
                            (
                                _int(raw_n) if hm[6] is None else _float(raw_n),
                                raw_n,
                                v_span,
                                None,
                            ),
                        )
                    elif hli == 7:
                        raw_kw = hm[7]
                        v_obj = new_tuple(
                            val_cls, (hash_fast[raw_kw], raw_kw, v_span, None)
                        )
                    else:
                        raw_id = hm[8]
                        v_obj = new_tuple(id_cls, (raw_id, raw_id, v_span))
                    node_entries.append(
                        new_tuple(
                            prop_cls,
                            (
                                k_id,
                                v_obj,
                                new_tuple(span_cls, (k_start_pos, v_end_pos)),
                            ),
                        )
                    )
            else:
                hm = None

        if hm is None:
            if ch == "(":
                type_start = pos
                type_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                tm = simple_type_match(source, pos)
                if tm is not None and tm.group(1) not in reserved:
                    node_type_raw = tm.group(0)
                    pos = tm.end()
                    type_end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    ta_span = new_tuple(span_cls, (type_start_pos, type_end_pos))
                    node_type_ann = new_tuple(ta_cls, (node_type_raw, ta_span))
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
                            pos, pending_escline, line, col_base = (
                                _skip_inline_ws_lines(
                                    source, src_len, pos, False, line, col_base
                                )
                            )
                            ch = source[pos] if pos < src_len else ""
                    else:
                        ch = ""
                else:
                    node_type_raw, type_start, type_end, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    line, col_base = _advance_lines(
                        source, type_start, type_end, line, col_base
                    )
                    type_end_pos = new_tuple(
                        pos_cls, (type_end, line, type_end + col_base)
                    )
                    ta_span = new_tuple(span_cls, (type_start_pos, type_end_pos))
                    node_type_ann = new_tuple(ta_cls, (node_type_raw or "", ta_span))
                    pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                        source, src_len, type_end, pending_escline, line, col_base
                    )
                    ch = source[pos] if pos < src_len else ""
                node_start_pos = type_start_pos
            else:
                node_type_ann = None
                node_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))

            # Node name (fast path for bare identifier)
            name_start_pos = (
                node_start_pos
                if node_type_ann is None
                else new_tuple(pos_cls, (pos, line, pos + col_base))
            )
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
                name_raw = name
            else:
                name, name_raw, pos, line, col_base = _read_identifier_cst(
                    source, src_len, pos, line, col_base
                )
            name_end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
            name_span = new_tuple(span_cls, (name_start_pos, name_end_pos))
            name_id = new_tuple(id_cls, (name, name_raw, name_span))

        pending_escline = False
        entries_append = node_entries.append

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
                s = em[2]
                k_start = pos + 1
                k_end = k_start + _len(k)
                v_start = k_end + 1
                val_end = v_start + _len(s) + 2
                k_sp = new_tuple(pos_cls, (k_start, line, k_start + col_base))
                k_ep = new_tuple(pos_cls, (k_end, line, k_end + col_base))
                v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls, (k, k, new_tuple(span_cls, (k_sp, k_ep)))
                            ),
                            new_tuple(
                                val_cls,
                                (
                                    s,
                                    source[v_start:val_end],
                                    new_tuple(span_cls, (v_sp, v_ep)),
                                    None,
                                ),
                            ),
                            new_tuple(span_cls, (k_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
            elif li == 3:
                k = em[1]
                if k in reserved:
                    break
                raw_n = em[3]
                k_start = pos + 1
                k_end = k_start + _len(k)
                v_start = k_end + 1
                val_end = v_start + _len(raw_n)
                k_sp = new_tuple(pos_cls, (k_start, line, k_start + col_base))
                k_ep = new_tuple(pos_cls, (k_end, line, k_end + col_base))
                v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls, (k, k, new_tuple(span_cls, (k_sp, k_ep)))
                            ),
                            new_tuple(
                                val_cls,
                                (
                                    _int(raw_n) if em[4] is None else _float(raw_n),
                                    raw_n,
                                    new_tuple(span_cls, (v_sp, v_ep)),
                                    None,
                                ),
                            ),
                            new_tuple(span_cls, (k_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
            elif li == 14:
                end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                cur_children.append(
                    new_tuple(
                        node_cls,
                        (
                            name_id,
                            node_type_ann,
                            node_entries,
                            [],
                            new_tuple(span_cls, (node_start_pos, end_pos)),
                            False,
                            None,
                        ),
                    )
                )
                line += 1
                col_base = -pos  # 1 - (pos + 1)
                pos = em.end()
                fast_done = True
                break
            elif li == 5:
                k = em[1]
                if k in reserved:
                    break
                raw_kw = em[5]
                k_start = pos + 1
                k_end = k_start + _len(k)
                v_start = k_end + 1
                val_end = v_start + _len(raw_kw)
                k_sp = new_tuple(pos_cls, (k_start, line, k_start + col_base))
                k_ep = new_tuple(pos_cls, (k_end, line, k_end + col_base))
                v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls, (k, k, new_tuple(span_cls, (k_sp, k_ep)))
                            ),
                            new_tuple(
                                val_cls,
                                (
                                    hash_fast[raw_kw],
                                    raw_kw,
                                    new_tuple(span_cls, (v_sp, v_ep)),
                                    None,
                                ),
                            ),
                            new_tuple(span_cls, (k_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
            elif li == 13:
                lbrace_off = pos + 1
                lbrace_pos = new_tuple(
                    pos_cls, (lbrace_off, line, lbrace_off + col_base)
                )
                node_children: list[CSTNode] = []
                stack.append(
                    (
                        name_id,
                        node_type_ann,
                        node_entries,
                        node_children,
                        node_start_pos,
                        lbrace_pos,
                        cur_children,
                    )
                )
                cur_children = node_children
                end_em = em.end()
                nl_off = pos + 2
                if (
                    source[nl_off] == "\n"
                    and source.find("\n", nl_off + 1, end_em) == -1
                ):
                    line += 1
                    col_base = -nl_off
                else:
                    line += source.count("\n", nl_off, end_em)
                    col_base = -source.rfind("\n", nl_off, end_em)
                pos = end_em
                fast_done = True
                break
            elif li == 6:
                k = em[1]
                v = em[6]
                if k in reserved or v in reserved:
                    break
                k_start = pos + 1
                k_end = k_start + _len(k)
                v_start = k_end + 1
                val_end = v_start + _len(v)
                k_sp = new_tuple(pos_cls, (k_start, line, k_start + col_base))
                k_ep = new_tuple(pos_cls, (k_end, line, k_end + col_base))
                v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls, (k, k, new_tuple(span_cls, (k_sp, k_ep)))
                            ),
                            new_tuple(
                                id_cls, (v, v, new_tuple(span_cls, (v_sp, v_ep)))
                            ),
                            new_tuple(span_cls, (k_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
            elif li == 7:
                s = em[7]
                v_start = pos + 1
                val_end = v_start + _len(s) + 2
                v_span = new_tuple(
                    span_cls,
                    (
                        new_tuple(pos_cls, (v_start, line, v_start + col_base)),
                        new_tuple(pos_cls, (val_end, line, val_end + col_base)),
                    ),
                )
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls, (s, source[v_start:val_end], v_span, None)
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
            elif li == 12:
                ta = em[11]
                if ta in reserved_types:
                    break
                s = em[12]
                ta_start = pos + 1
                ta_end = ta_start + _len(ta)
                val_end = ta_end + _len(s) + 2
                ta_sp = new_tuple(pos_cls, (ta_start, line, ta_start + col_base))
                ta_ep = new_tuple(pos_cls, (ta_end, line, ta_end + col_base))
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_span = new_tuple(span_cls, (ta_sp, v_ep))
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls,
                                (
                                    s,
                                    source[ta_start:val_end],
                                    v_span,
                                    new_tuple(
                                        ta_cls,
                                        (ta, new_tuple(span_cls, (ta_sp, ta_ep))),
                                    ),
                                ),
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
            elif li == 8:
                raw_n = em[8]
                v_start = pos + 1
                val_end = v_start + _len(raw_n)
                v_span = new_tuple(
                    span_cls,
                    (
                        new_tuple(pos_cls, (v_start, line, v_start + col_base)),
                        new_tuple(pos_cls, (val_end, line, val_end + col_base)),
                    ),
                )
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls,
                                (
                                    _int(raw_n) if em[9] is None else _float(raw_n),
                                    raw_n,
                                    v_span,
                                    None,
                                ),
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
            elif li == 10:
                raw_kw = em[10]
                v_start = pos + 1
                val_end = v_start + _len(raw_kw)
                v_span = new_tuple(
                    span_cls,
                    (
                        new_tuple(pos_cls, (v_start, line, v_start + col_base)),
                        new_tuple(pos_cls, (val_end, line, val_end + col_base)),
                    ),
                )
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls, (hash_fast[raw_kw], raw_kw, v_span, None)
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
            elif li == 15:
                end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                cur_children.append(
                    new_tuple(
                        node_cls,
                        (
                            name_id,
                            node_type_ann,
                            node_entries,
                            [],
                            new_tuple(span_cls, (node_start_pos, end_pos)),
                            False,
                            None,
                        ),
                    )
                )
                end_em = em.end()
                line += source.count("\n", pos, end_em)
                col_base = -source.rfind("\n", pos, end_em)
                pos = end_em
                fast_done = True
                break

        if fast_done:
            continue

        prev_end = pos
        last_end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))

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
                k_sp = new_tuple(pos_cls, (entry_start, line, entry_start + col_base))
                k_end = m.end(1)
                k_ep = new_tuple(pos_cls, (k_end, line, k_end + col_base))

                if li == 2:
                    val_end = m.end()
                    val_s = m.group(2)
                    if val_s or val_end >= src_len or source[val_end] != '"':
                        v_start = k_end + 1
                        v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                        v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                        entries_append(
                            new_tuple(
                                prop_cls,
                                (
                                    new_tuple(
                                        id_cls,
                                        (
                                            ident_val,
                                            ident_val,
                                            new_tuple(span_cls, (k_sp, k_ep)),
                                        ),
                                    ),
                                    new_tuple(
                                        val_cls,
                                        (
                                            val_s,
                                            source[v_start:val_end],
                                            new_tuple(span_cls, (v_sp, v_ep)),
                                            None,
                                        ),
                                    ),
                                    new_tuple(span_cls, (k_sp, v_ep)),
                                ),
                            )
                        )
                        pos = val_end
                        prev_end = val_end
                        last_end_pos = v_ep
                        continue
                    tok_end = k_end
                elif li == 3:
                    val_end = m.end()
                    raw_n = m.group(3)
                    v_start = k_end + 1
                    v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                    v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                    entries_append(
                        new_tuple(
                            prop_cls,
                            (
                                new_tuple(
                                    id_cls,
                                    (
                                        ident_val,
                                        ident_val,
                                        new_tuple(span_cls, (k_sp, k_ep)),
                                    ),
                                ),
                                new_tuple(
                                    val_cls,
                                    (
                                        _int(raw_n),
                                        raw_n,
                                        new_tuple(span_cls, (v_sp, v_ep)),
                                        None,
                                    ),
                                ),
                                new_tuple(span_cls, (k_sp, v_ep)),
                            ),
                        )
                    )
                    pos = val_end
                    prev_end = val_end
                    last_end_pos = v_ep
                    continue
                elif li == 4:
                    val_end = m.end()
                    raw_n = m.group(4)
                    v_start = k_end + 1
                    v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                    v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                    entries_append(
                        new_tuple(
                            prop_cls,
                            (
                                new_tuple(
                                    id_cls,
                                    (
                                        ident_val,
                                        ident_val,
                                        new_tuple(span_cls, (k_sp, k_ep)),
                                    ),
                                ),
                                new_tuple(
                                    val_cls,
                                    (
                                        _float(raw_n),
                                        raw_n,
                                        new_tuple(span_cls, (v_sp, v_ep)),
                                        None,
                                    ),
                                ),
                                new_tuple(span_cls, (k_sp, v_ep)),
                            ),
                        )
                    )
                    pos = val_end
                    prev_end = val_end
                    last_end_pos = v_ep
                    continue
                elif li == 5:
                    val_end = m.end()
                    raw_kw = m.group(5)
                    v_start = k_end + 1
                    v_sp = new_tuple(pos_cls, (v_start, line, v_start + col_base))
                    v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                    entries_append(
                        new_tuple(
                            prop_cls,
                            (
                                new_tuple(
                                    id_cls,
                                    (
                                        ident_val,
                                        ident_val,
                                        new_tuple(span_cls, (k_sp, k_ep)),
                                    ),
                                ),
                                new_tuple(
                                    val_cls,
                                    (
                                        hash_fast[raw_kw],
                                        raw_kw,
                                        new_tuple(span_cls, (v_sp, v_ep)),
                                        None,
                                    ),
                                ),
                                new_tuple(span_cls, (k_sp, v_ep)),
                            ),
                        )
                    )
                    pos = val_end
                    prev_end = val_end
                    last_end_pos = v_ep
                    continue
                else:
                    tok_end = m.end()

                # Check if '=' follows (complex property value or spaced '=')
                if tok_end < src_len and source[tok_end] == "=":
                    pos = tok_end + 1
                else:
                    after_ws, pe, line, col_base = _skip_inline_ws_lines(
                        source, src_len, tok_end, False, line, col_base
                    )
                    if after_ws < src_len and source[after_ws] == "=":
                        pos = after_ws + 1
                    else:
                        id_span = new_tuple(span_cls, (k_sp, k_ep))
                        entries_append(
                            new_tuple(
                                arg_cls,
                                (
                                    new_tuple(id_cls, (ident_val, ident_val, id_span)),
                                    id_span,
                                ),
                            )
                        )
                        prev_end = tok_end
                        last_end_pos = k_ep
                        pos = after_ws
                        pending_escline = pe
                        continue

                # Parse complex property value after '='
                pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                    source, src_len, pos, False, line, col_base
                )
                val_type_ann: CSTTypeAnnotation | None = None
                type_start = -1
                if pos < src_len and source[pos] == "(":
                    type_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    val_type_raw, type_start, type_end, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    line, col_base = _advance_lines(
                        source, type_start, type_end, line, col_base
                    )
                    type_end_pos = new_tuple(
                        pos_cls, (type_end, line, type_end + col_base)
                    )
                    val_type_ann = new_tuple(
                        ta_cls,
                        (
                            val_type_raw or "",
                            new_tuple(span_cls, (type_start_pos, type_end_pos)),
                        ),
                    )
                    pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                        source, src_len, type_end, pending_escline, line, col_base
                    )

                v_sp = new_tuple(pos_cls, (pos, line, pos + col_base))
                val, val_raw, val_end, is_bare, line, col_base = _read_value_cst(
                    source, src_len, pos, line, col_base
                )
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_obj = _make_prop_val_obj(
                    source,
                    val,
                    val_raw,
                    v_sp,
                    v_ep,
                    val_end,
                    is_bare,
                    val_type_ann,
                    type_start,
                )
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls,
                                (
                                    ident_val,
                                    ident_val,
                                    new_tuple(span_cls, (k_sp, k_ep)),
                                ),
                            ),
                            v_obj,
                            new_tuple(span_cls, (k_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
                prev_end = val_end
                last_end_pos = v_ep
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
                        pos, pending_escline, _, line, col_base, _ = (
                            _skip_separators_lines(
                                source, src_len, pos, False, line, col_base
                            )
                        )
                        if pos < src_len and source[pos] == "{":
                            disc_start = pos
                            pos, disc_end = _discard_children_block(
                                source, src_len, pos
                            )
                            line, col_base = _advance_lines(
                                source, disc_start, pos, line, col_base
                            )
                            last_end_pos = new_tuple(
                                pos_cls, (disc_end, line, disc_end + col_base)
                            )
                            pending_escline = False
                            need_tail_loop = True
                            break
                        disc_start = pos
                        pos, disc_end, pending_escline = _discard_entry(
                            source, src_len, pos
                        )
                        d_line, d_cb = _advance_lines(
                            source, disc_start, disc_end, line, col_base
                        )
                        last_end_pos = new_tuple(
                            pos_cls, (disc_end, d_line, disc_end + d_cb)
                        )
                        line, col_base = _advance_lines(
                            source, disc_end, pos, d_line, d_cb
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
                        new_pos = _consume_block_comment(source, pos)
                        line, col_base = _advance_lines(
                            source, pos, new_pos, line, col_base
                        )
                        pos = new_pos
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
                if pending_escline:
                    line += 1
                    col_base = 1 - pos
                continue

            # Require whitespace before each entry
            if pos == prev_end:
                _raise_missing_ws_or_lex_err(source, src_len, pos)

            entry_start = pos
            entry_sp = new_tuple(pos_cls, (entry_start, line, entry_start + col_base))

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
                        str_raw = sm.group(0)
                    else:
                        str_val, tok_end = _read_quoted_or_multiline_string(
                            source, src_len, pos
                        )
                        line, col_base = _advance_lines(
                            source, pos, tok_end, line, col_base
                        )
                        str_raw = source[pos:tok_end]
                else:
                    str_val, tok_end = _read_quoted_or_multiline_string(
                        source, src_len, pos
                    )
                    line, col_base = _advance_lines(
                        source, pos, tok_end, line, col_base
                    )
                    str_raw = source[pos:tok_end]
                pending_escline = False
                tok_ep = new_tuple(pos_cls, (tok_end, line, tok_end + col_base))

                if tok_end < src_len and source[tok_end] == "=":
                    after_eq = tok_end + 1
                elif (
                    tok_end + 1 < src_len
                    and source[tok_end] == " "
                    and source[tok_end + 1] not in bare_ident_exclude
                ):
                    v_span = new_tuple(span_cls, (entry_sp, tok_ep))
                    entries_append(
                        new_tuple(
                            arg_cls,
                            (
                                new_tuple(val_cls, (str_val, str_raw, v_span, None)),
                                v_span,
                            ),
                        )
                    )
                    prev_end = tok_end
                    last_end_pos = tok_ep
                    pos = tok_end + 1
                    continue
                else:
                    after_ws, pe, line, col_base = _skip_inline_ws_lines(
                        source, src_len, tok_end, False, line, col_base
                    )
                    if after_ws < src_len and source[after_ws] == "=":
                        after_eq = after_ws + 1
                    else:
                        v_span = new_tuple(span_cls, (entry_sp, tok_ep))
                        entries_append(
                            new_tuple(
                                arg_cls,
                                (
                                    new_tuple(
                                        val_cls, (str_val, str_raw, v_span, None)
                                    ),
                                    v_span,
                                ),
                            )
                        )
                        prev_end = tok_end
                        last_end_pos = tok_ep
                        pos = after_ws
                        pending_escline = pe
                        continue

                pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                    source, src_len, after_eq, False, line, col_base
                )
                val_type_ann = None
                type_start = -1
                if pos < src_len and source[pos] == "(":
                    type_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    val_type_raw, type_start, type_end, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    line, col_base = _advance_lines(
                        source, type_start, type_end, line, col_base
                    )
                    type_end_pos = new_tuple(
                        pos_cls, (type_end, line, type_end + col_base)
                    )
                    val_type_ann = new_tuple(
                        ta_cls,
                        (
                            val_type_raw or "",
                            new_tuple(span_cls, (type_start_pos, type_end_pos)),
                        ),
                    )
                    pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                        source, src_len, type_end, pending_escline, line, col_base
                    )
                v_sp = new_tuple(pos_cls, (pos, line, pos + col_base))
                val, val_raw, val_end, is_bare, line, col_base = _read_value_cst(
                    source, src_len, pos, line, col_base
                )
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_obj = _make_prop_val_obj(
                    source,
                    val,
                    val_raw,
                    v_sp,
                    v_ep,
                    val_end,
                    is_bare,
                    val_type_ann,
                    type_start,
                )
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls,
                                (
                                    str_val,
                                    str_raw,
                                    new_tuple(span_cls, (entry_sp, tok_ep)),
                                ),
                            ),
                            v_obj,
                            new_tuple(span_cls, (entry_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
                prev_end = val_end
                last_end_pos = v_ep
                pending_escline = False
                continue

            # Fast path 3: number arg
            if ch in digits:
                val, val_end = _read_number(source, src_len, pos)
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_span = new_tuple(span_cls, (entry_sp, v_ep))
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls,
                                (val, source[entry_start:val_end], v_span, None),
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
                prev_end = val_end
                last_end_pos = v_ep
                pending_escline = False
                continue

            # Fast path 4: type-annotated arg (type)val
            if ch == "(":
                type_start = pos
                tm = simple_type_match(source, pos)
                if tm is not None and tm.group(1) not in reserved:
                    val_type_raw = tm.group(0)
                    pos = tm.end()
                    type_end_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    val_type_ann = new_tuple(
                        ta_cls,
                        (val_type_raw, new_tuple(span_cls, (entry_sp, type_end_pos))),
                    )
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
                            pos, pending_escline, line, col_base = (
                                _skip_inline_ws_lines(
                                    source, src_len, pos, False, line, col_base
                                )
                            )
                else:
                    val_type_raw, type_start, type_end, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    line, col_base = _advance_lines(
                        source, type_start, type_end, line, col_base
                    )
                    type_end_pos = new_tuple(
                        pos_cls, (type_end, line, type_end + col_base)
                    )
                    val_type_ann = new_tuple(
                        ta_cls,
                        (
                            val_type_raw or "",
                            new_tuple(span_cls, (entry_sp, type_end_pos)),
                        ),
                    )
                    pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                        source, src_len, type_end, pending_escline, line, col_base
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
                            line, col_base = _advance_lines(
                                source, pos, val_end, line, col_base
                            )
                    else:
                        val, val_end = _read_quoted_or_multiline_string(
                            source, src_len, pos
                        )
                        line, col_base = _advance_lines(
                            source, pos, val_end, line, col_base
                        )
                else:
                    val, _, val_end, _, line, col_base = _read_value_cst(
                        source, src_len, pos, line, col_base
                    )
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_span = new_tuple(span_cls, (entry_sp, v_ep))
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls,
                                (
                                    val,
                                    source[type_start:val_end],
                                    v_span,
                                    val_type_ann,
                                ),
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
                prev_end = val_end
                last_end_pos = v_ep
                pending_escline = False
                continue

            # Path 5: '#' (keyword arg OR raw-string prop/arg)
            if ch == "#":
                val, tok_end, is_str = _read_hash_value(source, src_len, pos)
                pending_escline = False
                raw_hash = source[entry_start:tok_end]
                if is_str:
                    line, col_base = _advance_lines(
                        source, entry_start, tok_end, line, col_base
                    )
                    tok_ep = new_tuple(pos_cls, (tok_end, line, tok_end + col_base))
                    after_ws, pe, line, col_base = _skip_inline_ws_lines(
                        source, src_len, tok_end, False, line, col_base
                    )
                    if after_ws < src_len and source[after_ws] == "=":
                        pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                            source, src_len, after_ws + 1, False, line, col_base
                        )
                        val_type_ann = None
                        type_start = -1
                        if pos < src_len and source[pos] == "(":
                            type_start_pos = new_tuple(
                                pos_cls, (pos, line, pos + col_base)
                            )
                            val_type_raw, type_start, type_end, pending_escline = (
                                _read_type_annotation(
                                    source, src_len, pos, capture_raw=True
                                )
                            )
                            line, col_base = _advance_lines(
                                source, type_start, type_end, line, col_base
                            )
                            type_end_pos = new_tuple(
                                pos_cls, (type_end, line, type_end + col_base)
                            )
                            val_type_ann = new_tuple(
                                ta_cls,
                                (
                                    val_type_raw or "",
                                    new_tuple(span_cls, (type_start_pos, type_end_pos)),
                                ),
                            )
                            pos, pending_escline, line, col_base = (
                                _skip_inline_ws_lines(
                                    source,
                                    src_len,
                                    type_end,
                                    pending_escline,
                                    line,
                                    col_base,
                                )
                            )
                        v_sp = new_tuple(pos_cls, (pos, line, pos + col_base))
                        pval, pval_raw, val_end, is_bare, line, col_base = (
                            _read_value_cst(source, src_len, pos, line, col_base)
                        )
                        v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                        v_obj = _make_prop_val_obj(
                            source,
                            pval,
                            pval_raw,
                            v_sp,
                            v_ep,
                            val_end,
                            is_bare,
                            val_type_ann,
                            type_start,
                        )
                        entries_append(
                            new_tuple(
                                prop_cls,
                                (
                                    new_tuple(
                                        id_cls,
                                        (
                                            val,
                                            raw_hash,
                                            new_tuple(span_cls, (entry_sp, tok_ep)),
                                        ),
                                    ),
                                    v_obj,
                                    new_tuple(span_cls, (entry_sp, v_ep)),
                                ),
                            )
                        )
                        pos = val_end
                        prev_end = val_end
                        last_end_pos = v_ep
                        pending_escline = False
                        continue
                    pos = after_ws
                    pending_escline = pe
                else:
                    tok_ep = new_tuple(pos_cls, (tok_end, line, tok_end + col_base))
                    pos = tok_end

                v_span = new_tuple(span_cls, (entry_sp, tok_ep))
                entries_append(
                    new_tuple(
                        arg_cls,
                        (new_tuple(val_cls, (val, raw_hash, v_span, None)), v_span),
                    )
                )
                prev_end = tok_end
                last_end_pos = tok_ep
                continue

            # Path 6: '+' / '-' / '.' (number or ident prop/arg) or error
            if ch in "+-" and pos + 1 < src_len and source[pos + 1] in digits:
                val, val_end = _read_number(source, src_len, pos)
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_span = new_tuple(span_cls, (entry_sp, v_ep))
                entries_append(
                    new_tuple(
                        arg_cls,
                        (
                            new_tuple(
                                val_cls,
                                (val, source[entry_start:val_end], v_span, None),
                            ),
                            v_span,
                        ),
                    )
                )
                pos = val_end
                prev_end = val_end
                last_end_pos = v_ep
                pending_escline = False
                continue

            ident_val, ident_raw, tok_end, is_bare, line, col_base = _read_value_cst(
                source, src_len, pos, line, col_base
            )
            pending_escline = False
            tok_ep = new_tuple(pos_cls, (tok_end, line, tok_end + col_base))
            after_ws, pe, line, col_base = _skip_inline_ws_lines(
                source, src_len, tok_end, False, line, col_base
            )
            if after_ws < src_len and source[after_ws] == "=":
                pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                    source, src_len, after_ws + 1, False, line, col_base
                )
                val_type_ann = None
                type_start = -1
                if pos < src_len and source[pos] == "(":
                    type_start_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                    val_type_raw, type_start, type_end, pending_escline = (
                        _read_type_annotation(source, src_len, pos, capture_raw=True)
                    )
                    line, col_base = _advance_lines(
                        source, type_start, type_end, line, col_base
                    )
                    type_end_pos = new_tuple(
                        pos_cls, (type_end, line, type_end + col_base)
                    )
                    val_type_ann = new_tuple(
                        ta_cls,
                        (
                            val_type_raw or "",
                            new_tuple(span_cls, (type_start_pos, type_end_pos)),
                        ),
                    )
                    pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                        source, src_len, type_end, pending_escline, line, col_base
                    )
                v_sp = new_tuple(pos_cls, (pos, line, pos + col_base))
                pval, pval_raw, val_end, p_is_bare, line, col_base = _read_value_cst(
                    source, src_len, pos, line, col_base
                )
                v_ep = new_tuple(pos_cls, (val_end, line, val_end + col_base))
                v_obj = _make_prop_val_obj(
                    source,
                    pval,
                    pval_raw,
                    v_sp,
                    v_ep,
                    val_end,
                    p_is_bare,
                    val_type_ann,
                    type_start,
                )
                entries_append(
                    new_tuple(
                        prop_cls,
                        (
                            new_tuple(
                                id_cls,
                                (
                                    ident_val,
                                    ident_raw,
                                    new_tuple(span_cls, (entry_sp, tok_ep)),
                                ),
                            ),
                            v_obj,
                            new_tuple(span_cls, (entry_sp, v_ep)),
                        ),
                    )
                )
                pos = val_end
                prev_end = val_end
                last_end_pos = v_ep
                pending_escline = False
                continue

            v_span = new_tuple(span_cls, (entry_sp, tok_ep))
            v_arg: CSTValue | CSTIdentifier = (
                new_tuple(id_cls, (ident_val, ident_raw, v_span))
                if is_bare
                else new_tuple(val_cls, (ident_val, ident_raw, v_span, None))
            )
            entries_append(new_tuple(arg_cls, (v_arg, v_span)))
            prev_end = tok_end
            last_end_pos = tok_ep
            pos = after_ws
            pending_escline = pe

        # ------------------------------------------------------------------
        # Fast-path node finish or children block entry
        # ------------------------------------------------------------------
        if not need_tail_loop:
            if stop_ch == "\n":
                cur_children.append(
                    new_tuple(
                        node_cls,
                        (
                            name_id,
                            node_type_ann,
                            node_entries,
                            [],
                            new_tuple(span_cls, (node_start_pos, last_end_pos)),
                            False,
                            None,
                        ),
                    )
                )
                sm = sep_ws_match(source, pos)
                if sm is not None:
                    sm_end = sm.end()
                    if pending_escline and ";" in source[pos:sm_end]:
                        pending_escline = False
                    line, col_base = _advance_lines(source, pos, sm_end, line, col_base)
                    pos = sm_end
                if pos < src_len and (source[pos] == "/" or source[pos] == "\\"):
                    if not (
                        source[pos] == "/"
                        and pos + 1 < src_len
                        and source[pos + 1] == "-"
                    ):
                        pos, pending_escline, _, line, col_base, _ = (
                            _skip_separators_lines(
                                source, src_len, pos, pending_escline, line, col_base
                            )
                        )
                continue
            if stop_ch == "{":
                lbrace_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                pos += 1
                pending_escline = False
                node_children = []
                stack.append(
                    (
                        name_id,
                        node_type_ann,
                        node_entries,
                        node_children,
                        node_start_pos,
                        lbrace_pos,
                        cur_children,
                    )
                )
                cur_children = node_children
                if pos < src_len:
                    sm = sep_ws_match(source, pos)
                    if sm is not None:
                        sm_end = sm.end()
                        line, col_base = _advance_lines(
                            source, pos, sm_end, line, col_base
                        )
                        pos = sm_end
                    if pos < src_len and (source[pos] == "/" or source[pos] == "\\"):
                        if not (
                            source[pos] == "/"
                            and pos + 1 < src_len
                            and source[pos + 1] == "-"
                        ):
                            pos, pending_escline, _, line, col_base, _ = (
                                _skip_separators_lines(
                                    source, src_len, pos, False, line, col_base
                                )
                            )
                continue
            if stop_ch == ";" or stop_ch in _NEWLINES:
                cur_children.append(
                    new_tuple(
                        node_cls,
                        (
                            name_id,
                            node_type_ann,
                            node_entries,
                            [],
                            new_tuple(span_cls, (node_start_pos, last_end_pos)),
                            False,
                            None,
                        ),
                    )
                )
                pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                    source, src_len, pos, pending_escline, line, col_base
                )
                continue
            if stop_ch == "}" or pos >= src_len:
                cur_children.append(
                    new_tuple(
                        node_cls,
                        (
                            name_id,
                            node_type_ann,
                            node_entries,
                            [],
                            new_tuple(span_cls, (node_start_pos, last_end_pos)),
                            False,
                            None,
                        ),
                    )
                )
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
            pos, pending_escline, line, col_base = _skip_inline_ws_lines(
                source, src_len, pos, pending_escline, line, col_base
            )
            if pos >= src_len:
                break
            tc = source[pos]
            if tc == "{":
                lbrace_pos = new_tuple(pos_cls, (pos, line, pos + col_base))
                pos += 1
                pending_escline = False
                node_children = []
                stack.append(
                    (
                        name_id,
                        node_type_ann,
                        node_entries,
                        node_children,
                        node_start_pos,
                        lbrace_pos,
                        cur_children,
                    )
                )
                cur_children = node_children
                entered_children = True
                pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                    source, src_len, pos, False, line, col_base
                )
                break
            if tc == "/" and pos + 1 < src_len and source[pos + 1] == "-":
                pos += 2
                pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                    source, src_len, pos, False, line, col_base
                )
                if pos < src_len and source[pos] == "{":
                    disc_start = pos
                    pos, disc_end = _discard_children_block(source, src_len, pos)
                    line, col_base = _advance_lines(
                        source, disc_start, pos, line, col_base
                    )
                    last_end_pos = new_tuple(
                        pos_cls, (disc_end, line, disc_end + col_base)
                    )
                    pos, pending_escline, _, line, col_base, sep_pos = (
                        _skip_separators_lines(
                            source,
                            src_len,
                            pos,
                            False,
                            line,
                            col_base,
                            track_sep_end=True,
                        )
                    )
                    if sep_pos is not None:
                        last_end_pos = sep_pos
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

        cur_children.append(
            new_tuple(
                node_cls,
                (
                    name_id,
                    node_type_ann,
                    node_entries,
                    [],
                    new_tuple(span_cls, (node_start_pos, last_end_pos)),
                    False,
                    None,
                ),
            )
        )

        if not stack:
            pos, pending_escline, saw_sep, line, col_base, _ = _skip_separators_lines(
                source, src_len, pos, pending_escline, line, col_base
            )
            if not saw_sep and pos < src_len:
                raise _make_err(
                    source,
                    pos,
                    "Expected newline or semicolon after node",
                    "expected-eol",
                )
        else:
            pos, pending_escline, _, line, col_base, _ = _skip_separators_lines(
                source, src_len, pos, pending_escline, line, col_base
            )

    doc_end_pos = (
        doc_start_pos
        if src_len == doc_start_pos.offset
        else new_tuple(pos_cls, (src_len, line, src_len + col_base))
    )
    return new_tuple(
        doc_cls, (root_nodes, new_tuple(span_cls, (doc_start_pos, doc_end_pos)))
    )
