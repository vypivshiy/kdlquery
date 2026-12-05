"""Pure Python KDL 2.0 parser, CSS3 selector engine, and tree serializer."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from .dict_reader import DictReader
from .document import KdlDocument
from .parser import parse
from .reader import (
    DiagnosticCollector,
    KdlNode,
    KdlValue,
    ReadDiagnostic,
    Reader,
    Severity,
    WalkContext,
    Walker,
    parse_into,
)
from .selector import SelectorError
from .types import KDLParseError, PARSE_ERROR_CODES, Position, Span

# Public high-level API surface
__all__ = [
    # Core Tree & Selectors
    "parse",
    "KdlDocument",
    "KdlNode",
    "KdlValue",
    "SelectorError",
    # Reader & Diagnostics
    "parse_into",
    "Reader",
    "DictReader",
    "WalkContext",
    "Walker",
    "ReadDiagnostic",
    "DiagnosticCollector",
    "Severity",
    # Errors & Spans
    "KDLParseError",
    "PARSE_ERROR_CODES",
    "Span",
    "Position",
]

# Low-level CST & builder symbols kept accessible at runtime for backward compatibility
_LOWLEVEL_EXPORTS: dict[str, str] = {
    # kdlquery.types
    "CSTArgEntry": ".types",
    "CSTDocument": ".types",
    "CSTEntry": ".types",
    "CSTIdentifier": ".types",
    "CSTNode": ".types",
    "CSTPropEntry": ".types",
    "CSTTypeAnnotation": ".types",
    "CSTValue": ".types",
    "Token": ".types",
    "TokenType": ".types",
    # kdlquery.builder
    "AstBuilder": ".builder",
    "CstBuilder": ".builder",
    "TreeBuilder": ".builder",
    # kdlquery.parser
    "KDL2CSTParser": ".parser",
    "KDLLexer": ".parser",
    "offset_to_position": ".parser",
}


if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        """Lazily resolve low-level CST and builder symbols for backward compatibility."""
        submodule_name = _LOWLEVEL_EXPORTS.get(name)
        if submodule_name is not None:
            module = importlib.import_module(submodule_name, __name__)
            value = getattr(module, name)
            globals()[name] = value  # Cache in module dict so subsequent lookups are O(1)
            return value
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """Expose only the primary public API in dir(kdlquery) and IDE autocomplete."""
    return list(__all__)
