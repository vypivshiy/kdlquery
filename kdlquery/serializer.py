"""KDL 2.0 serializer.

Converts the high-level :class:`~kdlquery.reader.KdlNode` /
:class:`~kdlquery.reader.KdlValue` / :class:`~kdlquery.document.KdlDocument`
tree back into KDL 2.0 source text.

The output is spec-compliant (https://kdl.dev/spec, version 2.0.0) but not
necessarily byte-identical to the original source:

- Numbers always render as decimal (hex/octal/binary formats are lost).
- Strings always render as quoted or multi-line (raw strings are not emitted).
- Comments (``//``, ``/* */``, ``/-`` slashdash) are not preserved — they are
  discarded at parse time.
- Children blocks always render multi-line (one child per line).
- BOM and version markers are not emitted.

Public entry points are :func:`value_to_kdl`, :func:`node_to_kdl`,
:func:`doc_to_kdl`. They are also exposed as methods on the corresponding
classes.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import math
import re
from typing import TYPE_CHECKING

from ._syntax import _RESERVED_BARE_IDS, _UNICODE_SPACES
from .reader import KdlValue, _Keyword

if TYPE_CHECKING:
    from .document import KdlDocument
    from .reader import KdlNode


# Simple (single-character) escapes for quoted strings (KDL 2.0 §3.11.1).
_SIMPLE_ESCAPES: dict[str, str] = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\b": "\\b",
    "\f": "\\f",
}

_NEEDS_ESCAPE_RE = re.compile(
    r'[\x00-\x1f"\\\x7f\u0085\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff\ud800-\udfff]'
)

_NON_BARE_IDENT_CHARS = (
    r'\\/(){};\[\]"=\#'
    r"\x00-\x20\x7f"
    r"\u0085\u00a0\u1680\u2000-\u200a\u200e\u200f\u2028-\u202f\u205f\u2066-\u2069\u3000\ufeff"
    r"\ud800-\udfff"
)

_BARE_IDENT_RE = re.compile(
    rf"(?:[^0-9+\-.{_NON_BARE_IDENT_CHARS}]|\.(?![0-9])|[+-](?![0-9]|\.[0-9]))[^{_NON_BARE_IDENT_CHARS}]*\Z"
)


_BARE_IDENT_TRUE: set[str] = set()


@lru_cache(maxsize=4096)
def _is_bare_ident(s: str) -> bool:
    """Return ``True`` if ``s`` can be emitted as a KDL identifier string."""
    if s in _RESERVED_BARE_IDS:
        return False
    if _BARE_IDENT_RE.match(s) is not None:
        if len(_BARE_IDENT_TRUE) < 8192:
            _BARE_IDENT_TRUE.add(s)
        return True
    return False


def _replace_escape_match(m: re.Match[str]) -> str:
    """Return the escaped form for a matched character in a KDL string."""
    ch = m.group(0)
    simple = _SIMPLE_ESCAPES.get(ch)
    if simple is not None:
        return simple
    cp = ord(ch)
    if 0xD800 <= cp <= 0xDFFF:
        raise ValueError(
            f"Cannot serialize surrogate code point U+{cp:04X}; "
            "KDL strings must be Unicode Scalar Values."
        )
    return f"\\u{{{cp:X}}}"


def _escape_quoted(s: str) -> str:
    """Build a single-line KDL quoted string body for ``s`` (with quotes).

    The string must not contain literal newlines; newline characters are
    emitted via the ``\\n`` escape.
    """
    if _NEEDS_ESCAPE_RE.search(s) is None:
        return f'"{s}"'
    return f'"{_NEEDS_ESCAPE_RE.sub(_replace_escape_match, s)}"'


def _serialize_multiline(s: str, depth: int, indent_str: str) -> str:
    """Build a KDL multi-line string for ``s``.

    Uses triple double-quote delimiters. Each non-empty line and the
    closing triple quote share the exact same ``indent_str * (depth + 1)``
    prefix so KDL 2.0 dedenting round-trips losslessly; empty lines remain
    empty. Whitespace-only lines escape their first character so KDL 2.0
    does not collapse them to empty lines.
    """
    inner = indent_str * (depth + 1)
    lines = s.split("\n")
    body_lines: list[str] = []
    for line in lines:
        if not line:
            body_lines.append("")
        else:
            escaped = (
                line
                if _NEEDS_ESCAPE_RE.search(line) is None
                else _NEEDS_ESCAPE_RE.sub(_replace_escape_match, line)
            )
            if all(ch in _UNICODE_SPACES for ch in escaped):
                first = escaped[0]
                escaped = (
                    r"\s" if first == " " else f"\\u{{{ord(first):X}}}"
                ) + escaped[1:]
            body_lines.append(inner + escaped)
    body = "\n".join(body_lines)
    return f'"""\n{body}\n{inner}"""'


def _serialize_string_body(s: str, depth: int, indent_str: str) -> str:
    """Pick the most compact spec-compliant string form for ``s``."""
    if "\n" in s:
        return _serialize_multiline(s, depth, indent_str)
    if _is_bare_ident(s):
        return s
    return _escape_quoted(s)


def _serialize_float(value: float) -> str:
    """Render a Python float as a KDL number literal."""
    if math.isnan(value):
        return "#nan"
    if math.isinf(value):
        return "#inf" if value > 0 else "#-inf"
    return repr(value)


def _serialize_raw_value(
    value: object,
    depth: int,
    indent_str: str,
) -> str:
    """Serialize a bare Python value (unwrapped) to KDL text.

    Order matters: ``bool`` must be checked before ``int`` because Python
    treats ``bool`` as a subclass of ``int``.
    """
    if value is None:
        return "#null"
    if isinstance(value, bool):
        return "#true" if value else "#false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _serialize_float(value)
    if isinstance(value, str):
        return _serialize_string_body(value, depth, indent_str)
    if isinstance(value, _Keyword):
        return value.raw
    raise TypeError(f"Cannot serialize value of type {type(value).__name__!r} as KDL")


def value_to_kdl(
    value: KdlValue,
    *,
    indent: int = 0,
    indent_str: str = "    ",
) -> str:
    """Serialize a :class:`~kdlquery.reader.KdlValue` to KDL 2.0 text.

    Args:
        value: The KdlValue to serialize.
        indent: Current depth (used for multi-line string reindentation).
        indent_str: Indentation unit (default 4 spaces).

    Returns:
        KDL 2.0 representation, including any type annotation prefix.
    """
    body = _serialize_raw_value(value.value, indent, indent_str)
    if value.type_annotation:
        return f"{value.type_annotation} {body}"
    return body


_DEFAULT_INDENTS: tuple[str, ...] = tuple("    " * i for i in range(32))


def _make_emitter(
    indent_str: str,
    out: list[str],
) -> Callable[["KdlNode", int], None]:
    """Build fast single-buffer recursive node emitters."""
    out_append = out.append
    bare_true = _BARE_IDENT_TRUE
    is_bare_ident = _is_bare_ident
    escape_quoted = _escape_quoted
    serialize_multiline = _serialize_multiline
    serialize_raw_value = _serialize_raw_value
    isfinite = math.isfinite
    _type = type
    _str = str
    _int = int
    _bool = bool
    _float = float

    # Pre-cache indentation strings for common depths (0..31)
    indents: tuple[str, ...] | list[str] = (
        _DEFAULT_INDENTS
        if indent_str == "    "
        else [indent_str * i for i in range(32)]
    )

    def _emit_line(node: "KdlNode", depth: int) -> None:
        try:
            prefix = indents[depth]
        except IndexError:
            prefix = indent_str * depth

        name = node.name
        if name in bare_true or is_bare_ident(name):
            name_str = name
        elif "\n" in name:
            name_str = serialize_multiline(name, depth, indent_str)
        else:
            name_str = escape_quoted(name)

        node_ta = node.type_annotation
        if depth:
            out_append(
                f"{prefix}{node_ta} {name_str}" if node_ta else f"{prefix}{name_str}"
            )
        else:
            out_append(f"{node_ta} {name_str}" if node_ta else name_str)

        val_depth = depth + 1

        args = node.args
        if args:
            for arg in args:
                raw = arg.value
                ta = arg.type_annotation
                t = _type(raw)
                if t is _str:
                    if raw in bare_true or is_bare_ident(raw):
                        body = raw
                    elif "\n" in raw:
                        body = serialize_multiline(raw, val_depth, indent_str)
                    else:
                        body = escape_quoted(raw)
                    out_append(f" {ta} {body}" if ta else f" {body}")
                elif t is _int:
                    out_append(f" {ta} {raw}" if ta else f" {raw}")
                elif t is _bool:
                    if ta:
                        out_append(f" {ta} #true" if raw else f" {ta} #false")
                    else:
                        out_append(" #true" if raw else " #false")
                elif raw is None:
                    out_append(f" {ta} #null" if ta else " #null")
                elif t is _float:
                    if isfinite(raw):
                        out_append(f" {ta} {raw!r}" if ta else f" {raw!r}")
                    else:
                        body = (
                            "#nan" if raw != raw else ("#inf" if raw > 0 else "#-inf")
                        )
                        out_append(f" {ta} {body}" if ta else f" {body}")
                else:
                    body = serialize_raw_value(raw, val_depth, indent_str)
                    out_append(f" {ta} {body}" if ta else f" {body}")

        props = node.properties
        if props:
            for key, val in props.items():
                key_str = (
                    key
                    if (key in bare_true or is_bare_ident(key))
                    else escape_quoted(key)
                )
                raw = val.value
                ta = val.type_annotation
                t = _type(raw)
                if t is _str:
                    if raw in bare_true or is_bare_ident(raw):
                        body = raw
                    elif "\n" in raw:
                        body = serialize_multiline(raw, val_depth, indent_str)
                    else:
                        body = escape_quoted(raw)
                    out_append(
                        f" {key_str}={ta} {body}" if ta else f" {key_str}={body}"
                    )
                elif t is _int:
                    out_append(f" {key_str}={ta} {raw}" if ta else f" {key_str}={raw}")
                elif t is _bool:
                    if ta:
                        out_append(
                            f" {key_str}={ta} #true"
                            if raw
                            else f" {key_str}={ta} #false"
                        )
                    else:
                        out_append(f" {key_str}=#true" if raw else f" {key_str}=#false")
                elif raw is None:
                    out_append(f" {key_str}={ta} #null" if ta else f" {key_str}=#null")
                elif t is _float:
                    if isfinite(raw):
                        out_append(
                            f" {key_str}={ta} {raw!r}" if ta else f" {key_str}={raw!r}"
                        )
                    else:
                        body = (
                            "#nan" if raw != raw else ("#inf" if raw > 0 else "#-inf")
                        )
                        out_append(
                            f" {key_str}={ta} {body}" if ta else f" {key_str}={body}"
                        )
                else:
                    body = serialize_raw_value(raw, val_depth, indent_str)
                    out_append(
                        f" {key_str}={ta} {body}" if ta else f" {key_str}={body}"
                    )

        children = node.children
        if not children:
            out_append("\n")
            return

        out_append(" {\n")
        for child in children:
            _emit_line(child, val_depth)
        out_append(f"{prefix}}}\n")

    return _emit_line


def node_to_kdl(
    node: "KdlNode",
    *,
    indent: int = 0,
    indent_str: str = "    ",
    force_children_block: bool = False,
) -> str:
    """Serialize a :class:`~kdlquery.reader.KdlNode` (and subtree) to KDL text.

    Args:
        node: The KdlNode to serialize.
        indent: Starting depth for indentation.
        indent_str: Indentation unit (default 4 spaces).
        force_children_block: When ``True``, emit an empty ``{}`` block
            even if :attr:`~kdlquery.reader.KdlNode.children` is empty.
            Only honored for the top-level node; descendants always
            omit empty blocks.

    Returns:
        KDL 2.0 representation of the node (no trailing newline).
    """
    out: list[str] = []
    emit = _make_emitter(indent_str, out)
    emit(node, indent)
    # Strip leading indent from the root node head (when indent > 0)
    if indent and out:
        prefix = indent_str * indent
        if out[0].startswith(prefix):
            out[0] = out[0][len(prefix) :]
    # Strip the single trailing newline and honor force_children_block
    if not node.children:
        if force_children_block:
            out[-1] = " {}"
        else:
            out.pop()
    else:
        out[-1] = out[-1][:-1]
    return "".join(out)


def doc_to_kdl(doc: "KdlDocument", *, indent_str: str = "    ") -> str:
    """Serialize a :class:`~kdlquery.document.KdlDocument` to KDL text.

    Nodes are joined with newlines and the output ends with a trailing
    newline. An empty document serializes to an empty string.

    Args:
        doc: The KdlDocument to serialize.
        indent_str: Indentation unit (default 4 spaces).

    Returns:
        KDL 2.0 representation of the document.
    """
    nodes = doc.nodes
    if not nodes:
        return ""
    out: list[str] = []
    emit = _make_emitter(indent_str, out)
    for n in nodes:
        emit(n, 0)
    return "".join(out)


__all__ = [
    "value_to_kdl",
    "node_to_kdl",
    "doc_to_kdl",
]
