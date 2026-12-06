from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import FrozenInstanceError, dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from .types import (
    CSTArgEntry,
    CSTDocument,
    CSTNode,
    CSTPropEntry,
    CSTValue,
    Position,
    Span,
    _SourceIndex,
)

if TYPE_CHECKING:
    from .document import KdlDocument


# Sentinel span for synthetic (parser-unattached) nodes/values.
_EMPTY_SPAN: Span = Span(Position(0, 0, 0), Position(0, 0, 0))


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------


class Severity(str, Enum):
    """Severity level of a read diagnostic."""

    ERROR = "error"
    WARNING = "warning"


# ---------------------------------------------------------------------------
# ReadDiagnostic
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReadDiagnostic:
    """A diagnostic message produced during tree reading.

    Attributes:
        message: Human-readable description of the diagnostic.
        severity: Severity level (error or warning).
        span: Source location the diagnostic refers to.
        path: Slash-separated path to the node within the document.
        hint: Optional suggestion for resolving the issue.
        code: Optional machine-readable diagnostic code.
        label: Optional short label for the diagnostic.
        notes: Optional additional context lines.
    """

    message: str
    severity: Severity
    span: Span
    path: str = ""
    hint: str = ""
    code: str = ""
    label: str | None = None
    notes: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# DiagnosticCollector
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class DiagnosticCollector:
    """Collects diagnostic messages during tree walking with path tracking.

    Maintains a stack of path segments so that each diagnostic is
    automatically annotated with its location within the document tree.

    Attributes:
        diagnostics: Read-only list of collected diagnostics.
        path: Current slash-separated path (e.g. ``"root/child"``).
    """

    _diagnostics: list[ReadDiagnostic] = field(
        default_factory=list,
    )
    _path_segments: list[str] = field(default_factory=list)

    @property
    def diagnostics(self) -> list[ReadDiagnostic]:
        """list[ReadDiagnostic]: All diagnostics collected so far."""
        return self._diagnostics

    @property
    def path(self) -> str:
        """str: Current path built from pushed segments."""
        return "/".join(self._path_segments)

    def push(self, segment: str) -> None:
        """Push a path segment onto the stack.

        Args:
            segment: Path segment (typically a node name).
        """
        self._path_segments.append(segment)

    def pop(self) -> None:
        """Pop the most recently pushed path segment."""
        self._path_segments.pop()

    def error(
        self,
        message: str,
        *,
        span: Span,
        hint: str = "",
        code: str = "",
        label: str | None = None,
        notes: list[str] | None = None,
    ) -> None:
        """Record an error-level diagnostic.

        Args:
            message: Human-readable error description.
            span: Source location this error refers to.
            hint: Optional suggestion for resolving the error.
            code: Optional machine-readable error code.
            label: Optional short label.
            notes: Optional additional context lines.
        """
        self._diagnostics.append(
            ReadDiagnostic(
                message=message,
                severity=Severity.ERROR,
                span=span,
                path=self.path,
                hint=hint,
                code=code,
                label=label,
                notes=tuple(notes) if notes else (),
            )
        )

    def warning(
        self,
        message: str,
        *,
        span: Span,
        hint: str = "",
        code: str = "",
        label: str | None = None,
        notes: list[str] | None = None,
    ) -> None:
        """Record a warning-level diagnostic.

        Args:
            message: Human-readable warning description.
            span: Source location this warning refers to.
            hint: Optional suggestion for resolving the warning.
            code: Optional machine-readable warning code.
            label: Optional short label.
            notes: Optional additional context lines.
        """
        self._diagnostics.append(
            ReadDiagnostic(
                message=message,
                severity=Severity.WARNING,
                span=span,
                path=self.path,
                hint=hint,
                code=code,
                label=label,
                notes=tuple(notes) if notes else (),
            )
        )


# ---------------------------------------------------------------------------
# _Keyword — raw literal sentinel for KdlValue
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Keyword:
    """Marker wrapping a raw KDL literal (e.g. ``#true``, ``#null``, ``#inf``).

    Distinguishes a value that should be emitted verbatim from a Python
    equivalent that gets converted by the serializer. Used by
    :meth:`KdlValue.keyword`.
    """

    raw: str


# ---------------------------------------------------------------------------
# KdlValue
# ---------------------------------------------------------------------------


_obj_new = object.__new__
_obj_setattr = object.__setattr__


class KdlValue:
    """A typed value extracted from a KDL node entry.

    Represents either a positional argument or a named property value
    in the high-level tree model. Immutable (frozen) with lazy ``span``
    materialization when parsed from source text.

    Attributes:
        value: The parsed Python value (str, int, float, bool, None, or
            ``_Keyword`` for raw literals such as ``#true``).
        span: Source location of this value in the original document.
            Defaults to an empty span for synthetic values created via
            :meth:`create`.
        type_annotation: Raw type annotation string (e.g. ``"(u8)"``),
            or ``None`` if untyped.
    """

    __slots__ = (
        "value",
        "type_annotation",
        "_span",
        "_start_offset",
        "_end_offset",
        "_source_index",
    )

    value: Any
    type_annotation: str | None
    _span: Span | None
    _start_offset: int
    _end_offset: int
    _source_index: _SourceIndex | None

    def __init__(
        self,
        value: Any,
        span: Span = _EMPTY_SPAN,
        type_annotation: str | None = None,
    ) -> None:
        _obj_setattr(self, "value", value)
        _obj_setattr(self, "type_annotation", type_annotation)
        _obj_setattr(self, "_span", span)
        _obj_setattr(self, "_start_offset", 0)
        _obj_setattr(self, "_end_offset", 0)
        _obj_setattr(self, "_source_index", None)

    @classmethod
    def _from_offsets(
        cls,
        value: Any,
        type_annotation: str | None,
        start_offset: int,
        end_offset: int,
        source_index: _SourceIndex,
    ) -> "KdlValue":
        self = _obj_new(cls)
        _obj_setattr(self, "value", value)
        _obj_setattr(self, "type_annotation", type_annotation)
        _obj_setattr(self, "_span", None)
        _obj_setattr(self, "_start_offset", start_offset)
        _obj_setattr(self, "_end_offset", end_offset)
        _obj_setattr(self, "_source_index", source_index)
        return self

    @property
    def span(self) -> Span:
        s = self._span
        if s is not None:
            return s
        idx = self._source_index
        if idx is None:
            return _EMPTY_SPAN
        s = idx.span_for(self._start_offset, self._end_offset)
        _obj_setattr(self, "_span", s)
        return s

    def __setattr__(self, name: str, value: Any) -> None:
        raise FrozenInstanceError(f"cannot assign to field {name!r}")

    def __delattr__(self, name: str) -> None:
        raise FrozenInstanceError(f"cannot delete field {name!r}")

    def __eq__(self, other: object) -> bool:
        if type(other) is not KdlValue:
            return NotImplemented
        return (
            self.value == other.value
            and self.type_annotation == other.type_annotation
            and self.span == other.span
        )

    def __hash__(self) -> int:
        return hash((self.value, self.span, self.type_annotation))

    def __repr__(self) -> str:
        return (
            f"KdlValue(value={self.value!r}, span={self.span!r}, "
            f"type_annotation={self.type_annotation!r})"
        )

    @classmethod
    def create(
        cls,
        value: Any,
        type_annotation: str | None = None,
    ) -> "KdlValue":
        """Build a synthetic KdlValue from a Python value.

        ``True``/``False``/``None``/``int``/``float``/``str`` are
        accepted as-is and serialized via type inference. For raw KDL
        literal passthrough (e.g. a custom ``#foo`` keyword), use
        :meth:`keyword` instead.

        Args:
            value: A Python primitive to wrap.
            type_annotation: Optional raw type annotation like ``"(u8)"``.

        Returns:
            A frozen KdlValue with an empty span.
        """
        return cls(value=value, type_annotation=type_annotation)

    @classmethod
    def keyword(cls, raw: str) -> "KdlValue":
        """Build a KdlValue that emits ``raw`` verbatim during serialization.

        Use for raw KDL literals such as ``#true``, ``#null``, ``#inf``,
        or implementation-defined keywords. No validation is performed;
        the caller is responsible for spec compliance.

        Args:
            raw: The literal text to emit (e.g. ``"#null"``).

        Returns:
            A frozen KdlValue wrapping a :class:`_Keyword` marker.
        """
        return cls(value=_Keyword(raw))

    def to_kdl(
        self,
        *,
        indent: int = 0,
        indent_str: str = "    ",
    ) -> str:
        """Serialize this value to KDL 2.0 text.

        Args:
            indent: Current depth for multi-line string reindentation.
            indent_str: Indentation unit (default 4 spaces).

        Returns:
            KDL 2.0 representation of this value.
        """
        from .serializer import value_to_kdl

        return value_to_kdl(self, indent=indent, indent_str=indent_str)


def _coerce_value(
    val: KdlValue | Any,
    type_annotation: str | None = None,
) -> KdlValue:
    """Coerce a raw Python primitive or KdlValue into a KdlValue."""
    if isinstance(val, KdlValue):
        if type_annotation is not None:
            return KdlValue(
                value=val.value,
                span=val.span,
                type_annotation=type_annotation,
            )
        return val
    return KdlValue.create(val, type_annotation=type_annotation)


# ---------------------------------------------------------------------------
# KdlNode
# ---------------------------------------------------------------------------


class KdlNode:
    """A node in a parsed KDL document tree.

    Corresponds to a single KDL node with its name, optional type annotation,
    positional arguments, named properties, and child nodes.

    Containers (``args``, ``properties``, ``children``) are mutable to
    support tree editing. Use :meth:`create` for synthetic nodes and
    the ``add_*``/``insert_*``/``remove_*``/``set_prop`` methods for
    mutation; each method wires parent and document back-references
    automatically.

    Attributes:
        name: Node identifier string.
        type_annotation: Raw type annotation on the node itself, or ``None``.
        args: Positional argument values in source order.
        properties: Named property values keyed by property name.
        children: Child nodes in source order.
        span: Source location of this node in the original document.
        parent: Parent node, or ``None`` for root-level nodes.
    """

    __slots__ = (
        "name",
        "type_annotation",
        "args",
        "properties",
        "children",
        "_span",
        "_start_offset",
        "_end_offset",
        "_source_index",
        "parent",
        "_document",
    )

    name: str
    type_annotation: str | None
    args: list[KdlValue]
    properties: dict[str, KdlValue]
    children: list[KdlNode]
    _span: Span | None
    _start_offset: int
    _end_offset: int
    _source_index: _SourceIndex | None
    parent: KdlNode | None
    _document: Any

    def __init__(
        self,
        name: str,
        type_annotation: str | None = None,
        args: list[KdlValue] | None = None,
        properties: dict[str, KdlValue] | None = None,
        children: list[KdlNode] | None = None,
        span: Span = _EMPTY_SPAN,
    ) -> None:
        self.name = name
        self.type_annotation = type_annotation
        self.args = [] if args is None else args
        self.properties = {} if properties is None else properties
        self.children = [] if children is None else children
        self._span = span
        self._start_offset = 0
        self._end_offset = 0
        self._source_index = None
        self.parent = None
        self._document = None

    @property
    def span(self) -> Span:
        s = self._span
        if s is not None:
            return s
        idx = self._source_index
        if idx is None:
            return _EMPTY_SPAN
        s = idx.span_for(self._start_offset, self._end_offset)
        self._span = s
        return s

    @span.setter
    def span(self, value: Span) -> None:
        self._span = value
        self._source_index = None

    def __eq__(self, other: object) -> bool:
        if type(other) is not KdlNode:
            return NotImplemented
        return (
            self.name == other.name
            and self.type_annotation == other.type_annotation
            and self.args == other.args
            and self.properties == other.properties
            and self.children == other.children
            and self.span == other.span
        )

    def __repr__(self) -> str:
        return (
            f"KdlNode(name={self.name!r}, type_annotation={self.type_annotation!r}, "
            f"args={self.args!r}, properties={self.properties!r}, "
            f"children={self.children!r}, span={self.span!r})"
        )

    @staticmethod
    def _value_type_annotation(entry_value: object) -> str | None:
        """Extract the raw type annotation from a CST value, if present.

        Args:
            entry_value: A CST value object (CSTValue or CSTIdentifier).

        Returns:
            The raw type annotation string, or ``None``.
        """
        if isinstance(entry_value, CSTValue) and entry_value.type_annotation:
            return entry_value.type_annotation.raw
        return None

    @classmethod
    def from_cst(cls, node: CSTNode) -> KdlNode:
        """Construct a KdlNode from a CST node produced by the parser.

        Recursively converts all entries and children to the high-level
        model.

        Args:
            node: The CST node to convert.

        Returns:
            A KdlNode with all entries and children converted. The
            returned node (and its subtree) is mutable.
        """
        args: list[KdlValue] = []
        properties: dict[str, KdlValue] = {}

        for entry in node.entries:
            if isinstance(entry, CSTArgEntry):
                args.append(
                    KdlValue(
                        value=entry.value.value,
                        span=entry.span,
                        type_annotation=cls._value_type_annotation(entry.value),
                    )
                )
            elif isinstance(entry, CSTPropEntry):
                properties[entry.key.value] = KdlValue(
                    value=entry.value.value,
                    span=entry.span,
                    type_annotation=cls._value_type_annotation(entry.value),
                )

        children = [cls.from_cst(c) for c in node.children]
        type_ann = node.type_annotation.raw if node.type_annotation else None

        instance = cls(
            name=node.name.value,
            type_annotation=type_ann,
            args=args,
            properties=properties,
            children=children,
            span=node.span,
        )
        instance._wire_parents()
        return instance

    @classmethod
    def create(
        cls,
        name: str,
        *,
        args: Iterable[KdlValue | Any] | None = None,
        properties: Mapping[str, KdlValue | Any] | None = None,
        children: Iterable[KdlNode] | None = None,
        type_annotation: str | None = None,
    ) -> KdlNode:
        """Build a synthetic KdlNode without a CST.

        Args:
            name (str): Node name (must be a non-empty KDL string).
            args (Iterable[KdlValue | Any] | None): Optional iterable of
                positional KdlValue or raw Python primitive arguments.
                Copied into a fresh list.
            properties (Mapping[str, KdlValue | Any] | None): Optional
                mapping of property name to KdlValue or raw Python primitive.
                Copied into a fresh dict.
            children (Iterable[KdlNode] | None): Optional iterable of child
                KdlNode. Copied into a fresh list; their ``parent`` is wired
                to the new node.
            type_annotation (str | None): Optional raw node type annotation.

        Returns:
            KdlNode: A new KdlNode with parent references wired for children.
        """
        node = cls(
            name=name,
            type_annotation=type_annotation,
            args=[_coerce_value(a) for a in args] if args else [],
            properties=(
                {k: _coerce_value(v) for k, v in properties.items()}
                if properties
                else {}
            ),
            children=list(children) if children else [],
        )
        node._wire_parents()
        return node

    # ------------------------------------------------------------------
    # Mutation API
    # ------------------------------------------------------------------

    def _propagate_document(self, child: KdlNode) -> None:
        """Inherit document reference from this node into ``child``."""
        if self._document is not None:
            child._document = self._document
            for grandchild in child.children:
                self._propagate_document(grandchild)

    def add_child(self, child: KdlNode) -> KdlNode:
        """Append ``child`` to :attr:`children` and wire back-references.

        Args:
            child: The KdlNode to append.

        Returns:
            The appended child (for chaining).
        """
        self.children.append(child)
        child.parent = self
        self._propagate_document(child)
        return child

    def insert_child(self, index: int, child: KdlNode) -> KdlNode:
        """Insert ``child`` at ``index`` within :attr:`children`.

        Args:
            index: Zero-based insertion position (negative indices
                follow Python list semantics).
            child: The KdlNode to insert.

        Returns:
            The inserted child (for chaining).
        """
        self.children.insert(index, child)
        child.parent = self
        self._propagate_document(child)
        return child

    def remove_child(self, index: int) -> KdlNode:
        """Remove and return the child at ``index``.

        Args:
            index (int): Zero-based position of the child to remove.

        Returns:
            KdlNode: The removed KdlNode. Its ``parent`` and ``document``
                back-references (including all descendants) are cleared.
        """
        child = self.children.pop(index)
        child.parent = None
        child._document = None
        for descendant in child.iter_descendants():
            descendant._document = None
        return child

    def add_arg(
        self,
        value: KdlValue | Any,
        *,
        type_annotation: str | None = None,
    ) -> None:
        """Append a positional argument.

        Args:
            value (KdlValue | Any): The KdlValue or raw Python primitive to
                append to :attr:`args`.
            type_annotation (str | None): Optional raw type annotation like
                ``"(u8)"``.
        """
        self.args.append(_coerce_value(value, type_annotation=type_annotation))

    def set_prop(
        self,
        key: str,
        value: KdlValue | Any,
        *,
        type_annotation: str | None = None,
    ) -> None:
        """Set or replace a named property.

        Args:
            key (str): Property name.
            value (KdlValue | Any): The KdlValue or raw Python primitive to
                associate with ``key``.
            type_annotation (str | None): Optional raw type annotation like
                ``"(u8)"``.
        """
        self.properties[key] = _coerce_value(value, type_annotation=type_annotation)

    def remove_prop(self, key: str) -> bool:
        """Remove a named property.

        Args:
            key: Property name to remove.

        Returns:
            ``True`` if the property existed and was removed, ``False``
            otherwise.
        """
        if key in self.properties:
            del self.properties[key]
            return True
        return False

    # ------------------------------------------------------------------
    # Argument / property accessors
    # ------------------------------------------------------------------

    def get_arg(self, index: int, default: Any = None) -> Any:
        """Get a positional argument value by index.

        Args:
            index: Zero-based argument position.
            default: Value returned when the index is out of range.

        Returns:
            The unwrapped argument value, or ``default`` if out of range.
        """
        if 0 <= index < len(self.args):
            return self.args[index].value
        return default

    def get_prop(self, key: str, default: Any = None) -> Any:
        """Get a named property value.

        Args:
            key: Property name.
            default: Value returned when the property is absent.

        Returns:
            The unwrapped property value, or ``default`` if not found.
        """
        if key in self.properties:
            return self.properties[key].value
        return default

    def has_prop(self, key: str) -> bool:
        """Check whether a named property exists.

        Args:
            key: Property name.

        Returns:
            ``True`` if the node has a property with this name.
        """
        return key in self.properties

    def iter_args(self) -> Iterator[Any]:
        """Yield all positional argument values (unwrapped).

        Yields:
            Each argument's Python value in source order.
        """
        for a in self.args:
            yield a.value

    def iter_props(self) -> Iterator[tuple[str, Any]]:
        """Yield all named properties as ``(key, value)`` pairs.

        Yields:
            Tuples of ``(property_name, unwrapped_value)``.
        """
        for k, v in self.properties.items():
            yield k, v.value

    # ------------------------------------------------------------------
    # Parent wiring (internal)
    # ------------------------------------------------------------------

    def _wire_parents(self) -> None:
        """Recursively set ``parent`` on all children."""
        for child in self.children:
            child.parent = self
            child._wire_parents()

    # ------------------------------------------------------------------
    # Tree navigation
    # ------------------------------------------------------------------

    @property
    def root(self) -> KdlNode:
        """Walk up the parent chain to the root node.

        If this node has no parent, returns itself.
        """
        node = self
        while node.parent is not None:
            node = node.parent
        return node

    @property
    def document(self) -> KdlDocument | None:
        """Return the owning :class:`KdlDocument`, if any."""
        return self._document  # type: ignore[no-any-return]

    def depth(self) -> int:
        """Return the depth of this node in the tree.

        Returns ``0`` for root nodes (no parent).
        """
        d = 0
        node = self.parent
        while node is not None:
            d += 1
            node = node.parent
        return d

    def index(self) -> int:
        """Return the position of this node among its siblings.

        Returns ``0`` for root-level nodes that are not attached
        to a document.
        """
        if self.parent is not None:
            for i, child in enumerate(self.parent.children):
                if child is self:
                    return i
            return -1
        if self._document is not None:
            for i, root_node in enumerate(self._document.nodes):
                if root_node is self:
                    return i
        return 0

    def siblings(self) -> list[KdlNode]:
        """Return the sibling list containing this node.

        For child nodes, returns ``parent.children``.  For root-level
        nodes attached to a document, returns ``document.nodes``.
        """
        if self.parent is not None:
            return self.parent.children
        if self._document is not None:
            return self._document.nodes  # type: ignore[no-any-return]
        return [self]

    def iter_descendants(self) -> Iterator[KdlNode]:
        """Iterate all descendant nodes in pre-order (depth-first).

        Yields:
            Each descendant :class:`KdlNode`, parent before children.
        """
        stack: list[KdlNode] = list(reversed(self.children))
        while stack:
            node = stack.pop()
            yield node
            for child in reversed(node.children):
                stack.append(child)

    def parents(self) -> list[KdlNode]:
        """Return all ancestors from direct parent up to root.

        Returns:
            List of :class:`KdlNode` starting with the direct parent
            and ending with the root node.  Empty for root nodes.
        """
        result: list[KdlNode] = []
        node = self.parent
        while node is not None:
            result.append(node)
            node = node.parent
        return result

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_kdl(
        self,
        *,
        indent: int = 0,
        indent_str: str = "    ",
        force_children_block: bool = False,
    ) -> str:
        """Serialize this node (and its subtree) to KDL 2.0 text.

        Args:
            indent: Starting depth for indentation.
            indent_str: Indentation unit (default 4 spaces).
            force_children_block: When ``True``, emit an empty ``{}``
                block even if :attr:`children` is empty. Only honored
                for the top-level node (not propagated to descendants).

        Returns:
            KDL 2.0 representation of this node.
        """
        from .serializer import node_to_kdl

        return node_to_kdl(
            self,
            indent=indent,
            indent_str=indent_str,
            force_children_block=force_children_block,
        )

    # ------------------------------------------------------------------
    # Selector-based parent queries
    # ------------------------------------------------------------------

    def matches(self, selector: str) -> bool:
        """Check whether this node matches a CSS3-like selector.

        Args:
            selector: A CSS3-compatible selector string.

        Returns:
            ``True`` if this node matches the selector.

        Raises:
            SelectorError: If the selector syntax is invalid.
        """
        from .selector import SelectorMatcher, _SingleNodeContext, _parse_selector

        sel = _parse_selector(selector)
        ctx = _SingleNodeContext(self)
        matcher = SelectorMatcher(ctx)
        return any(matcher._matches_complex(self, cs) for cs in sel.selectors)

    def closest(self, selector: str) -> KdlNode | None:
        """Walk up the parent chain and return the first matching ancestor.

        Checks this node first, then walks upward.  Equivalent to the
        DOM ``Element.closest()`` method.

        Args:
            selector: A CSS3-compatible selector string.

        Returns:
            The first ancestor (or self) matching the selector, or
            ``None`` if no match is found.

        Raises:
            SelectorError: If the selector syntax is invalid.
        """
        node: KdlNode | None = self
        while node is not None:
            if node.matches(selector):
                return node
            node = node.parent
        return None

    def select(self, selector: str) -> list[KdlNode]:
        """Select descendant nodes matching a CSS3-like selector.

        Searches within this node's children subtree. The node itself
        is not included in the search.

        Args:
            selector: A CSS3-compatible selector string.

        Returns:
            List of matching descendant nodes in document order.

        Raises:
            SelectorError: If the selector syntax is invalid.
        """
        from .selector import SelectorMatcher, _SubtreeContext, _parse_selector

        ctx = _SubtreeContext(self)
        sel = _parse_selector(selector)
        return SelectorMatcher(ctx).match(sel)

    def select_one(self, selector: str) -> KdlNode | None:
        """Return the first descendant matching a selector, or None.

        Searches within this node's children subtree. The node itself
        is not included in the search.

        Args:
            selector: A CSS3-compatible selector string.

        Returns:
            The first matching descendant node in document order,
            or ``None``.

        Raises:
            SelectorError: If the selector syntax is invalid.
        """
        from .selector import SelectorMatcher, _SubtreeContext, _parse_selector

        ctx = _SubtreeContext(self)
        sel = _parse_selector(selector)
        return SelectorMatcher(ctx).match_one(sel)


# ---------------------------------------------------------------------------
# WalkContext
# ---------------------------------------------------------------------------


T_node = TypeVar("T_node")


@dataclass(slots=True)
class WalkContext(Generic[T_node]):
    """Context passed to Reader callbacks during tree walking.

    Provides the current node, its position in the tree, and methods
    for recursing into children and reporting diagnostics.

    Attributes:
        node: The KDL node currently being visited.
        parent: The parent node, or ``None`` for root-level nodes.
        index: Position of this node among its siblings.
        depth: Depth in the tree (``0`` for root-level nodes).
    """

    node: KdlNode
    parent: KdlNode | None
    index: int
    depth: int
    _walker: Walker[T_node]
    _collector: DiagnosticCollector = field(default_factory=DiagnosticCollector)

    def error(
        self,
        message: str,
        *,
        span: Span | None = None,
        hint: str = "",
        code: str = "",
        label: str | None = None,
        notes: list[str] | None = None,
    ) -> None:
        """Record an error-level diagnostic for the current node.

        Args:
            message: Human-readable error description.
            span: Source location. Defaults to the current node's span.
            hint: Optional suggestion for resolving the error.
            code: Optional machine-readable error code.
            label: Optional short label.
            notes: Optional additional context lines.
        """
        self._collector.error(
            message,
            span=span if span is not None else self.node.span,
            hint=hint,
            code=code,
            label=label,
            notes=notes,
        )

    def warning(
        self,
        message: str,
        *,
        span: Span | None = None,
        hint: str = "",
        code: str = "",
        label: str | None = None,
        notes: list[str] | None = None,
    ) -> None:
        """Record a warning-level diagnostic for the current node.

        Args:
            message: Human-readable warning description.
            span: Source location. Defaults to the current node's span.
            hint: Optional suggestion for resolving the warning.
            code: Optional machine-readable warning code.
            label: Optional short label.
            notes: Optional additional context lines.
        """
        self._collector.warning(
            message,
            span=span if span is not None else self.node.span,
            hint=hint,
            code=code,
            label=label,
            notes=notes,
        )

    def push(self, segment: str) -> None:
        """Push a path segment for diagnostic path tracking.

        Args:
            segment: Path segment to append (typically a node name).
        """
        self._collector.push(segment)

    def pop(self) -> None:
        """Pop the most recently pushed path segment."""
        self._collector.pop()

    def walk_children(self) -> list[T_node]:
        """Recursively walk all children of the current node.

        Returns:
            List of processed child results produced by the Reader.
        """
        return self._walker.walk_children(self.node, self)


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------


R = TypeVar("R")


class Reader(ABC, Generic[T_node, R]):
    """Abstract base class for processing a KDL document tree.

    Implementations receive each node during traversal via ``on_node``,
    produce an intermediate result of type ``T_node``, and finally
    aggregate all results via ``finalize`` into a return type ``R``.

    Type Parameters:
        T_node: The intermediate type produced for each visited node.
        R: The final result type returned by ``finalize``.
    """

    @abstractmethod
    def on_node(
        self,
        node: KdlNode,
        ctx: WalkContext[T_node],
    ) -> T_node:
        """Process a single KDL node during tree traversal.

        Args:
            node: The KDL node being visited.
            ctx: Walk context with parent, depth, index, and child
                recursion utilities.

        Returns:
            A processed result for this node.
        """
        ...

    @abstractmethod
    def error_node(
        self,
        node: KdlNode,
        message: str,
        ctx: WalkContext[T_node],
    ) -> T_node:
        """Handle a node whose processing raised an exception (strict mode).

        Called only when the Walker is in strict mode and ``on_node``
        raises. Implementations typically return a fallback value.

        Args:
            node: The KDL node that caused the error.
            message: String representation of the exception.
            ctx: Walk context for the errored node.

        Returns:
            A fallback result for this node.
        """
        ...

    @abstractmethod
    def finalize(
        self,
        nodes: list[T_node],
        diagnostics: list[ReadDiagnostic],
    ) -> R:
        """Aggregate all node results into the final output.

        Args:
            nodes: Results from all root-level nodes, in source order.
            diagnostics: All diagnostics collected during traversal.

        Returns:
            The final aggregated result.
        """
        ...


# ---------------------------------------------------------------------------
# Walker
# ---------------------------------------------------------------------------


class Walker(Generic[T_node]):
    """Depth-first tree traversal engine that drives a Reader.

    Converts CST nodes to KdlNode instances, walks the tree, and
    delegates processing to the Reader via WalkContext.

    Type Parameters:
        T_node: The intermediate type produced by the Reader for each node.

    Attributes:
        strict: When ``True``, exceptions in ``on_node`` are caught and
            delegated to ``error_node`` instead of propagating.
    """

    def __init__(
        self,
        reader: Reader[T_node, Any],
        *,
        strict: bool = False,
    ) -> None:
        """Initialize the Walker.

        Args:
            reader: The Reader implementation that processes each node.
            strict: If ``True``, catch exceptions in ``on_node`` and
                call ``error_node`` instead of raising.
        """
        self._reader = reader
        self._strict = strict

    @property
    def strict(self) -> bool:
        """bool: Whether strict error handling is enabled."""
        return self._strict

    def walk(
        self,
        node: KdlNode,
        parent: KdlNode | None = None,
        index: int = 0,
        depth: int = 0,
        processed: list[T_node] | None = None,
        collector: DiagnosticCollector | None = None,
    ) -> T_node:
        """Walk a single node through the Reader.

        Args:
            node: The KDL node to process.
            parent: The parent node, or ``None`` for root nodes.
            index: Position of this node among its siblings.
            depth: Depth in the tree (``0`` for root nodes).
            processed: Shared list to append results to. Created if
                not provided.
            collector: Shared diagnostic collector. Created if not
                provided.

        Returns:
            The processed result for this node.
        """
        _collector = collector if collector is not None else DiagnosticCollector()
        _processed = processed if processed is not None else []

        ctx = WalkContext[T_node](
            node=node,
            parent=parent,
            index=index,
            depth=depth,
            _walker=self,
            _collector=_collector,
        )

        _collector.push(node.name)
        try:
            result = self._reader.on_node(node, ctx)
        except Exception as exc:
            if self._strict:
                result = self._reader.error_node(node, str(exc), ctx)
            else:
                raise
        finally:
            _collector.pop()

        _processed.append(result)
        return result

    def walk_children(
        self,
        parent: KdlNode,
        parent_ctx: WalkContext[T_node] | None = None,
    ) -> list[T_node]:
        """Walk all children of a parent node.

        Args:
            parent: The node whose children to traverse.
            parent_ctx: Walk context of the parent, used to share
                diagnostics and compute child depth. If ``None``, a
                fresh collector and depth ``1`` are used.

        Returns:
            List of processed results for each child, in source order.
        """
        collector = (
            parent_ctx._collector if parent_ctx is not None else DiagnosticCollector()
        )
        child_depth = (parent_ctx.depth + 1) if parent_ctx is not None else 1
        results: list[T_node] = []

        for i, child in enumerate(parent.children):
            self.walk(
                node=child,
                parent=parent,
                index=i,
                depth=child_depth,
                processed=results,
                collector=collector,
            )

        return results

    def walk_document(
        self,
        document: CSTDocument | KdlDocument | str,
    ) -> tuple[list[T_node], list[ReadDiagnostic]]:
        """Walk an entire KDL document through the Reader.

        Accepts a raw KDL source string, a :class:`KdlDocument`, or a
        :class:`CSTDocument`, ensuring document back-references are
        wired on all nodes before traversal.

        Args:
            document (CSTDocument | KdlDocument | str): The KDL source
                string, KdlDocument, or CSTDocument to traverse.

        Returns:
            tuple[list[T_node], list[ReadDiagnostic]]: A tuple of
                ``(root_results, diagnostics)`` where ``root_results`` is
                a list of processed root-level nodes and ``diagnostics``
                is a list of collected diagnostics.
        """
        from .document import KdlDocument

        if isinstance(document, str):
            from . import parse

            kdl_doc = parse(document)
        elif isinstance(document, CSTDocument):
            kdl_doc = KdlDocument.from_cst(document)
        else:
            kdl_doc = document
            kdl_doc._wire_document_refs()

        collector = DiagnosticCollector()
        results: list[T_node] = []

        for i, child in enumerate(kdl_doc.nodes):
            self.walk(
                node=child,
                parent=None,
                index=i,
                depth=0,
                processed=results,
                collector=collector,
            )

        return results, collector.diagnostics


# ---------------------------------------------------------------------------
# parse_into
# ---------------------------------------------------------------------------


def parse_into(
    document: CSTDocument | KdlDocument | str,
    reader: Reader[T_node, R],
    *,
    strict: bool = False,
) -> tuple[R, list[ReadDiagnostic]]:
    """Parse a KDL document through a Reader in a single call.

    Convenience function that creates a Walker, walks the document,
    and finalizes the result.

    Args:
        document (CSTDocument | KdlDocument | str): A KDL 2.0 source
            string, a :class:`KdlDocument`, or a :class:`CSTDocument`.
        reader (Reader[T_node, R]): The Reader implementation to process
            the tree.
        strict (bool): If ``True``, catch exceptions in ``on_node`` and
            call ``error_node`` instead of raising.

    Returns:
        tuple[R, list[ReadDiagnostic]]: A tuple of ``(final_result, diagnostics)``
            where ``final_result`` is the value returned by ``reader.finalize``
            and ``diagnostics`` is the list of collected diagnostics.
    """
    walker = Walker(reader, strict=strict)
    nodes, diagnostics = walker.walk_document(document)
    result = reader.finalize(nodes, diagnostics)
    return result, diagnostics


__all__ = [
    "DiagnosticCollector",
    "KdlValue",
    "KdlNode",
    "ReadDiagnostic",
    "Reader",
    "Severity",
    "WalkContext",
    "Walker",
    "parse_into",
]
