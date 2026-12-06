import pytest

from kdlquery import (
    DictReader,
    KdlDocument,
    KdlNode,
    KdlValue,
    WalkContext,
    parse,
    parse_into,
)
from kdlquery.dict_reader import Node
from kdlquery.parser import KDL2CSTParser


# ---------------------------------------------------------------------------
# KdlValue
# ---------------------------------------------------------------------------


class TestKdlValue:
    def test_frozen(self) -> None:
        from kdlquery.types import Position, Span

        span = Span(Position(0, 1, 1), Position(1, 1, 2))
        v = KdlValue(value="x", span=span)
        with pytest.raises(AttributeError):
            v.value = "y"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# KdlNode.from_cst
# ---------------------------------------------------------------------------


class TestKdlNodeFromCst:
    def test_simple_node(self) -> None:
        doc = KDL2CSTParser().parse('item "hello" count=5')
        node = KdlNode.from_cst(doc.nodes[0])
        assert node.name == "item"
        assert node.args[0].value == "hello"
        assert node.properties["count"].value == 5
        assert node.type_annotation is None
        assert node.children == []

    def test_node_with_type_annotation(self) -> None:
        doc = KDL2CSTParser().parse('(published)date "1970-01-01"')
        node = KdlNode.from_cst(doc.nodes[0])
        assert node.type_annotation == "(published)"
        assert node.args[0].value == "1970-01-01"

    def test_nested_children(self) -> None:
        doc = KDL2CSTParser().parse(
            """
package {
  name my-pkg
  version "1.0"
}
"""
        )
        node = KdlNode.from_cst(doc.nodes[0])
        assert node.name == "package"
        assert len(node.children) == 2
        assert node.children[0].name == "name"
        assert node.children[1].name == "version"

    def test_arg_type_annotation_preserved(self) -> None:
        doc = KDL2CSTParser().parse('node (array)"str"')
        node = KdlNode.from_cst(doc.nodes[0])
        assert node.args[0].type_annotation == "(array)"
        assert node.args[0].value == "str"


# ---------------------------------------------------------------------------
# KdlNode convenience methods
# ---------------------------------------------------------------------------


class TestKdlNodeMethods:
    @pytest.fixture()
    def node(self) -> KdlNode:
        doc = KDL2CSTParser().parse('item "hello" 42 count=5 active=#true')
        return KdlNode.from_cst(doc.nodes[0])

    def test_get_arg(self, node: KdlNode) -> None:
        assert node.get_arg(0) == "hello"
        assert node.get_arg(1) == 42
        assert node.get_arg(2) is None
        assert node.get_arg(2, "default") == "default"

    def test_get_prop(self, node: KdlNode) -> None:
        assert node.get_prop("count") == 5
        assert node.get_prop("active") is True
        assert node.get_prop("missing") is None
        assert node.get_prop("missing", 0) == 0

    def test_has_prop(self, node: KdlNode) -> None:
        assert node.has_prop("count") is True
        assert node.has_prop("active") is True
        assert node.has_prop("missing") is False

    def test_iter_args(self, node: KdlNode) -> None:
        assert list(node.iter_args()) == ["hello", 42]

    def test_iter_props(self, node: KdlNode) -> None:
        props = dict(node.iter_props())
        assert props == {"count": 5, "active": True}


# ---------------------------------------------------------------------------
# KdlDocument
# ---------------------------------------------------------------------------


class TestKdlDocument:
    @pytest.fixture()
    def document(self) -> KdlDocument:
        return parse(
            """
root {
    child-a {
        grandchild 1
    }
    child-b "val"
}
top-level 42
"""
        )

    def test_from_cst_nodes(self, document: KdlDocument) -> None:
        assert len(document.nodes) == 2
        assert document.nodes[0].name == "root"
        assert document.nodes[1].name == "top-level"

    def test_iter_nodes(self, document: KdlDocument) -> None:
        names = [n.name for n in document.iter_nodes()]
        assert names == ["root", "child-a", "grandchild", "child-b", "top-level"]

    def test_select_basic(self, document: KdlDocument) -> None:
        results = document.select("grandchild")
        assert all(n.name == "grandchild" for n in results)


# ---------------------------------------------------------------------------
# Walker + Reader with new API
# ---------------------------------------------------------------------------


class TestReaderNewApi:
    def test_on_node_receives_kdlnode(self) -> None:
        received: list[KdlNode] = []

        class Collector(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                received.append(node)
                return super().on_node(node, ctx)

        src = 'a "x"\nb "y"'
        cst = KDL2CSTParser().parse(src)
        parse_into(cst, Collector())
        assert len(received) == 2
        assert received[0].name == "a"
        assert received[1].name == "b"

    def test_walk_context_depth(self) -> None:
        depths: list[int] = []

        class DepthReader(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                depths.append(ctx.depth)
                return super().on_node(node, ctx)

        src = "root { child { grand } }"
        cst = KDL2CSTParser().parse(src)
        parse_into(cst, DepthReader())
        assert depths == [0, 1, 2]

    def test_walk_context_parent(self) -> None:
        parents: list[str | None] = []

        class ParentReader(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                parents.append(ctx.parent.name if ctx.parent else None)
                return super().on_node(node, ctx)

        src = "root { child }"
        cst = KDL2CSTParser().parse(src)
        parse_into(cst, ParentReader())
        assert parents == [None, "root"]

    def test_walk_context_index(self) -> None:
        indices: list[int] = []

        class IndexReader(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                indices.append(ctx.index)
                return super().on_node(node, ctx)

        src = "root { a; b; c }"
        cst = KDL2CSTParser().parse(src)
        parse_into(cst, IndexReader())
        assert indices == [0, 0, 1, 2]


# ---------------------------------------------------------------------------
# parse() convenience function
# ---------------------------------------------------------------------------


class TestParse:
    def test_simple(self) -> None:
        doc = parse('item "hello" count=5')
        assert isinstance(doc, KdlDocument)
        assert len(doc.nodes) == 1
        assert doc.nodes[0].name == "item"
        assert doc.nodes[0].get_arg(0) == "hello"
        assert doc.nodes[0].get_prop("count") == 5

    def test_nested(self) -> None:
        doc = parse(
            """
package {
    name my-pkg
    version "1.2.3"
}
"""
        )
        pkg = doc.nodes[0]
        assert pkg.name == "package"
        assert len(pkg.children) == 2
        assert doc.parent_of(pkg.children[0]) is pkg


# ---------------------------------------------------------------------------
# DictReader with new API
# ---------------------------------------------------------------------------


class TestDictReader:
    def test_produces_dict_tree(self) -> None:
        src = """
root {
    child "arg" key="val"
}
"""
        cst = KDL2CSTParser().parse(src)
        result, diags = parse_into(cst, DictReader())
        assert len(result) == 1
        root = result[0]
        assert root["name"] == "root"
        assert len(root["children"]) == 1
        child = root["children"][0]
        assert child["name"] == "child"
        assert child["args"] == ("arg",)
        assert child["props"] == {"key": "val"}
        assert child["children"] == []


# ---------------------------------------------------------------------------
# Unified parse_into / Walker.walk_document & Reader slots
# ---------------------------------------------------------------------------


class TestUnifiedParseIntoAndWalker:
    SAMPLE_KDL = """\
app "service" {
    server "primary" port=8080
    server "secondary" port=8081
}
meta version="1.0"
"""

    def test_parse_into_str_kdldoc_cstdoc_produce_identical_output(self) -> None:
        kdl_doc = parse(self.SAMPLE_KDL)
        cst_doc = KDL2CSTParser().parse(self.SAMPLE_KDL)

        res_str, diag_str = parse_into(self.SAMPLE_KDL, DictReader())
        res_kdl, diag_kdl = parse_into(kdl_doc, DictReader())
        res_cst, diag_cst = parse_into(cst_doc, DictReader())

        assert res_str == res_kdl == res_cst
        assert diag_str == diag_kdl == diag_cst == []

    def test_node_document_and_navigation_populated_in_reader(self) -> None:
        from kdlquery.types import CSTDocument

        sources: list[str | KdlDocument | CSTDocument] = [
            self.SAMPLE_KDL,
            parse(self.SAMPLE_KDL),
            KDL2CSTParser().parse(self.SAMPLE_KDL),
            KdlDocument(
                nodes=[
                    KdlNode.create(
                        "app",
                        args=["service"],
                        children=[
                            KdlNode.create(
                                "server", args=["primary"], properties={"port": 8080}
                            ),
                            KdlNode.create(
                                "server", args=["secondary"], properties={"port": 8081}
                            ),
                        ],
                    ),
                    KdlNode.create("meta", properties={"version": "1.0"}),
                ]
            ),
        ]

        for source in sources:
            visited: list[tuple[str, bool, int, int]] = []

            class NavCheckReader(DictReader):
                def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                    visited.append(
                        (
                            node.name,
                            isinstance(node.document, KdlDocument),
                            node.index(),
                            len(node.siblings()),
                        )
                    )
                    return super().on_node(node, ctx)

            parse_into(source, NavCheckReader())
            assert visited == [
                ("app", True, 0, 2),
                ("server", True, 0, 2),
                ("server", True, 1, 2),
                ("meta", True, 1, 2),
            ]

    def test_walker_walk_document_accepts_all_three_types(self) -> None:
        from kdlquery import Walker

        for src in (
            "a 1\nb 2",
            parse("a 1\nb 2"),
            KDL2CSTParser().parse("a 1\nb 2"),
        ):
            walker = Walker(DictReader())
            nodes, diags = walker.walk_document(src)
            assert len(nodes) == 2
            assert nodes[0]["name"] == "a"
            assert nodes[1]["name"] == "b"
            assert diags == []


class TestWalkerStrictAndErrorRecovery:
    def test_strict_mode_recovers_via_error_node_and_preserves_path_stack(self) -> None:
        from kdlquery import Walker

        class FailingReader(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                ctx.warning(f"seen {node.name}")
                if node.name == "bad":
                    raise RuntimeError("boom")
                return super().on_node(node, ctx)

        walker = Walker(FailingReader(), strict=True)
        assert walker.strict is True

        nodes, diags = walker.walk_document("ok 1\n(err)bad 2\nafter 3\n")
        assert len(nodes) == 3
        assert nodes[0]["name"] == "ok"
        assert nodes[1] == {
            "name": "bad",
            "args": (),
            "props": {},
            "children": [],
        }
        assert nodes[2]["name"] == "after"
        assert [d.path for d in diags] == ["ok", "bad", "after"]

    def test_non_strict_mode_propagates_exception(self) -> None:
        class FailingReader(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                if node.name == "bad":
                    raise RuntimeError("boom")
                return super().on_node(node, ctx)

        with pytest.raises(RuntimeError, match="boom"):
            parse_into("ok 1\nbad 2\n", FailingReader(), strict=False)

    def test_value_node_and_context_edge_cases(self) -> None:
        from dataclasses import FrozenInstanceError
        from kdlquery.types import Position, Span

        v = KdlValue.create(123, type_annotation="(u8)")
        assert v.span.start.offset == 0
        assert hash(v) == hash(KdlValue.create(123, type_annotation="(u8)"))
        assert (v == 123) is False
        with pytest.raises(FrozenInstanceError):
            del v.value  # type: ignore[misc]

        n = KdlNode.create("leaf")
        assert n.span.start.offset == 0
        custom_span = Span(Position(1, 1, 0), Position(1, 5, 4))
        n.span = custom_span
        assert n.span == custom_span
        assert (n == "leaf") is False

        pushed_paths: list[str] = []

        class PushPopReader(DictReader):
            def on_node(self, node: KdlNode, ctx: WalkContext[Node]) -> Node:
                ctx.push("extra")
                ctx.warning("w")
                pushed_paths.append(ctx._collector.diagnostics[-1].path)
                ctx.pop()
                assert ctx.walk_children() == []
                return super().on_node(node, ctx)

        _, diags = parse_into("leaf 1\n", PushPopReader())
        assert pushed_paths == ["leaf/extra"]
        assert len(diags) == 1
