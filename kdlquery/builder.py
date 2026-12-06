from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar, runtime_checkable

from .document import KdlDocument
from .reader import KdlNode, KdlValue, _EMPTY_SPAN
from .types import (
    CSTArgEntry,
    CSTDocument,
    CSTEntry,
    CSTIdentifier,
    CSTNode,
    CSTPropEntry,
    CSTTypeAnnotation,
    CSTValue,
    Span,
)

T_co = TypeVar("T_co", covariant=True)


@runtime_checkable
class TreeBuilder(Protocol[T_co]):
    """Protocol defining the lifecycle events of KDL document tree building."""

    def start_node(
        self,
        name: str,
        type_annotation: str | None,
        span: Span,
        *,
        name_raw: str,
        name_span: Span,
        type_span: Span | None,
    ) -> None:
        """Called when a node is opened.

        Args:
            name: Node identifier.
            type_annotation: Raw type annotation (e.g. ``"(u8)"``) or ``None``.
            span: Span covering node start up to name end.
            name_raw: Raw text representation of the node name.
            name_span: Span of the node name.
            type_span: Span of the type annotation if present, else None.
        """
        ...

    def add_arg(
        self,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        raw: str,
        value_span: Span,
        type_span: Span | None,
        is_bare_ident: bool = False,
    ) -> None:
        """Add a positional argument to the currently open node.

        Args:
            value: Argument value (primitive or decoded value).
            type_annotation: Raw type annotation or ``None``.
            span: Span covering the argument value and its type annotation.
            raw: Raw text representation of the argument.
            value_span: Span of the value literal/identifier.
            type_span: Span of the type annotation if present, else None.
            is_bare_ident: True if value is an unquoted bare identifier.
        """
        ...

    def add_prop(
        self,
        key: str,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        key_raw: str,
        key_span: Span,
        value_raw: str,
        value_span: Span,
        type_span: Span | None,
        is_bare_ident: bool = False,
    ) -> None:
        """Add a named property to the currently open node.

        Args:
            key: Property key identifier.
            value: Property value.
            type_annotation: Raw type annotation or ``None``.
            span: Span covering key, equal sign, and value.
            key_raw: Raw text representation of the property key.
            key_span: Span of the property key.
            value_raw: Raw text representation of the property value.
            value_span: Span of the value literal/identifier.
            type_span: Span of the type annotation if present, else None.
            is_bare_ident: True if value is an unquoted bare identifier.
        """
        ...

    def start_children(self, span: Span) -> None:
        """Called when entering a children block ``{ ... }``.

        Args:
            span: Span of the opening brace ``{`` (or block start).
        """
        ...

    def end_children(self, span: Span) -> None:
        """Called when leaving a children block ``{ ... }``.

        Args:
            span: Span covering the entire children block from ``{`` to ``}``.
        """
        ...

    def end_node(self, span: Span) -> None:
        """Called when the currently open node is closed.

        Args:
            span: Complete span of the node from its start to its terminator.
        """
        ...

    def finish_document(self, span: Span) -> T_co:
        """Finalize and return the constructed document.

        Args:
            span: Span covering the entire document.

        Returns:
            The constructed document (e.g. ``KdlDocument`` or ``CSTDocument``).
        """
        ...


class AstBuilder:
    """Directly constructs a KdlDocument without intermediate CST allocations.

    Wires parent references (node.parent = parent) and document references
    (node._document = doc) in-flight during parsing.
    """

    def __init__(self) -> None:
        self.doc: KdlDocument = KdlDocument(nodes=[])
        self.nodes: list[KdlNode] = self.doc.nodes
        self._stack: list[KdlNode] = []

    def _start_node_fast(
        self, name: str, type_annotation: str | None
    ) -> KdlNode:
        stack = self._stack
        node = object.__new__(KdlNode)
        node.name = name
        node.type_annotation = type_annotation
        node.args = []
        node.properties = {}
        node.children = []
        node._span = None
        node._start_offset = 0
        node._end_offset = 0
        node._source_index = None
        node._document = self.doc
        if stack:
            parent = stack[-1]
            node.parent = parent
            parent.children.append(node)
        else:
            node.parent = None
            self.nodes.append(node)
        stack.append(node)
        return node

    def start_node(
        self,
        name: str,
        type_annotation: str | None,
        span: Span,
        *,
        name_raw: str = "",
        name_span: Span | None = None,
        type_span: Span | None = None,
        **kwargs: Any,
    ) -> None:
        node = KdlNode(
            name=name,
            type_annotation=type_annotation,
            span=span,
        )
        node._document = self.doc
        if self._stack:
            parent = self._stack[-1]
            node.parent = parent
            parent.children.append(node)
        else:
            node.parent = None
            self.nodes.append(node)
        self._stack.append(node)

    def add_arg(
        self,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        raw: str = "",
        value_span: Span | None = None,
        type_span: Span | None = None,
        is_bare_ident: bool = False,
        **kwargs: Any,
    ) -> None:
        if self._stack:
            self._stack[-1].args.append(
                KdlValue(
                    value=value,
                    span=span,
                    type_annotation=type_annotation,
                )
            )

    def add_prop(
        self,
        key: str,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        key_raw: str = "",
        key_span: Span | None = None,
        value_raw: str = "",
        value_span: Span | None = None,
        type_span: Span | None = None,
        is_bare_ident: bool = False,
        **kwargs: Any,
    ) -> None:
        if self._stack:
            self._stack[-1].properties[key] = KdlValue(
                value=value,
                span=span,
                type_annotation=type_annotation,
            )

    def start_children(self, span: Span) -> None:
        pass

    def end_children(self, span: Span) -> None:
        pass

    def end_node(self, span: Span) -> None:
        if self._stack:
            node = self._stack.pop()
            node.span = span

    def finish_document(self, span: Span) -> KdlDocument:
        self.doc.span = span
        return self.doc


@dataclass(slots=True)
class _CstNodeFrame:
    name: CSTIdentifier
    type_annotation: CSTTypeAnnotation | None
    entries: list[CSTEntry] = field(default_factory=list)
    children: list[CSTNode] = field(default_factory=list)
    has_children_block: bool = False
    children_block_span: Span | None = None


_new_tuple = tuple.__new__


def _build_cst_value(
    value: Any,
    raw: str,
    span: Span,
    type_annotation: str | None,
    type_span: Span | None,
    is_bare_ident: bool = False,
) -> CSTValue | CSTIdentifier:
    if is_bare_ident:
        return _new_tuple(CSTIdentifier, (str(value), raw, span))
    type_ann = (
        _new_tuple(
            CSTTypeAnnotation,
            (type_annotation, type_span if type_span is not None else span),
        )
        if type_annotation is not None
        else None
    )
    return _new_tuple(CSTValue, (value, raw, span, type_ann))


class CstBuilder:
    """Builds a full immutable CSTDocument with CSTNode and CSTEntry objects.

    Preserves lossless tokens and spans for tooling and round-trip CST transformations.
    """

    def __init__(self) -> None:
        self.nodes: list[CSTNode] = []
        self._stack: list[_CstNodeFrame] = []

    def _start_node_fast(
        self,
        name: str,
        name_raw: str,
        name_span: Span,
        type_annotation: str | None,
        type_span: Span | None,
        span: Span,
    ) -> None:
        name_id = _new_tuple(CSTIdentifier, (name, name_raw, name_span))
        type_ann = (
            _new_tuple(
                CSTTypeAnnotation,
                (type_annotation, type_span if type_span is not None else span),
            )
            if type_annotation is not None
            else None
        )
        self._stack.append(_CstNodeFrame(name=name_id, type_annotation=type_ann))

    def _add_arg_fast(
        self,
        value: Any,
        raw: str,
        value_span: Span,
        type_annotation: str | None,
        type_span: Span | None,
        is_bare_ident: bool,
        span: Span,
    ) -> None:
        if not self._stack:
            return
        if is_bare_ident:
            val_obj: CSTValue | CSTIdentifier = _new_tuple(
                CSTIdentifier, (str(value), raw, value_span)
            )
        else:
            type_ann = (
                _new_tuple(
                    CSTTypeAnnotation,
                    (
                        type_annotation,
                        type_span if type_span is not None else value_span,
                    ),
                )
                if type_annotation is not None
                else None
            )
            val_obj = _new_tuple(CSTValue, (value, raw, value_span, type_ann))
        self._stack[-1].entries.append(_new_tuple(CSTArgEntry, (val_obj, span)))

    def _add_prop_fast(
        self,
        key: str,
        key_raw: str,
        key_span: Span,
        value: Any,
        value_raw: str,
        value_span: Span,
        type_annotation: str | None,
        type_span: Span | None,
        is_bare_ident: bool,
        span: Span,
    ) -> None:
        if not self._stack:
            return
        key_id = _new_tuple(CSTIdentifier, (key, key_raw, key_span))
        if is_bare_ident:
            val_obj: CSTValue | CSTIdentifier = _new_tuple(
                CSTIdentifier, (str(value), value_raw, value_span)
            )
        else:
            type_ann = (
                _new_tuple(
                    CSTTypeAnnotation,
                    (
                        type_annotation,
                        type_span if type_span is not None else value_span,
                    ),
                )
                if type_annotation is not None
                else None
            )
            val_obj = _new_tuple(CSTValue, (value, value_raw, value_span, type_ann))
        self._stack[-1].entries.append(
            _new_tuple(CSTPropEntry, (key_id, val_obj, span))
        )

    def start_node(
        self,
        name: str,
        type_annotation: str | None,
        span: Span,
        *,
        name_raw: str,
        name_span: Span,
        type_span: Span | None,
    ) -> None:
        self._start_node_fast(
            name, name_raw, name_span, type_annotation, type_span, span
        )

    def add_arg(
        self,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        raw: str,
        value_span: Span,
        type_span: Span | None,
        is_bare_ident: bool = False,
    ) -> None:
        self._add_arg_fast(
            value, raw, value_span, type_annotation, type_span, is_bare_ident, span
        )

    def add_prop(
        self,
        key: str,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        key_raw: str,
        key_span: Span,
        value_raw: str,
        value_span: Span,
        type_span: Span | None,
        is_bare_ident: bool = False,
    ) -> None:
        self._add_prop_fast(
            key,
            key_raw,
            key_span,
            value,
            value_raw,
            value_span,
            type_annotation,
            type_span,
            is_bare_ident,
            span,
        )

    def start_children(self, span: Span) -> None:
        if self._stack:
            self._stack[-1].has_children_block = True

    def end_children(self, span: Span) -> None:
        if self._stack:
            frame = self._stack[-1]
            frame.has_children_block = True
            frame.children_block_span = span

    def end_node(self, span: Span) -> None:
        if not self._stack:
            return
        frame = self._stack.pop()
        node = _new_tuple(
            CSTNode,
            (
                frame.name,
                frame.type_annotation,
                frame.entries,
                frame.children,
                span,
                frame.has_children_block,
                frame.children_block_span,
            ),
        )
        if self._stack:
            self._stack[-1].children.append(node)
        else:
            self.nodes.append(node)

    def finish_document(self, span: Span) -> CSTDocument:
        return _new_tuple(CSTDocument, (self.nodes, span))


_make_kdl_value = KdlValue


class _NullBuilder:
    """Builder that discards all events (used for slashdash components)."""

    def start_node(
        self,
        name: str,
        type_annotation: str | None,
        span: Span,
        *,
        name_raw: str = "",
        name_span: Span | None = None,
        type_span: Span | None = None,
        **kwargs: Any,
    ) -> None:
        pass

    def add_arg(
        self,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        raw: str = "",
        value_span: Span | None = None,
        type_span: Span | None = None,
        is_bare_ident: bool = False,
        **kwargs: Any,
    ) -> None:
        pass

    def add_prop(
        self,
        key: str,
        value: Any,
        type_annotation: str | None,
        span: Span,
        *,
        key_raw: str = "",
        key_span: Span | None = None,
        value_raw: str = "",
        value_span: Span | None = None,
        type_span: Span | None = None,
        is_bare_ident: bool = False,
        **kwargs: Any,
    ) -> None:
        pass

    def start_children(self, span: Span) -> None:
        pass

    def end_children(self, span: Span) -> None:
        pass

    def end_node(self, span: Span) -> None:
        pass

    def finish_document(self, span: Span) -> None:
        return None


_NULL_BUILDER = _NullBuilder()

__all__ = [
    "TreeBuilder",
    "AstBuilder",
    "CstBuilder",
    "_NullBuilder",
    "_NULL_BUILDER",
    "_EMPTY_SPAN",
]
