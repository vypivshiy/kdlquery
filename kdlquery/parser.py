"""Public KDL 2.0 parser facade."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._fast_parser import parse_fast as _parse_fast
from ._syntax import (
    _build_line_starts,
    _decode_escape_body,
    _offset_to_position,
    offset_to_position,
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
    KDLParseError,
    Position,
    Span,
)

if TYPE_CHECKING:
    from .document import KdlDocument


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
    "_decode_escape_body",
    "_offset_to_position",
    "offset_to_position",
    "parse",
]
