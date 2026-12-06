import pytest

from kdlquery import KdlDocument, KdlNode, parse
from kdlquery.parser import KDL2CSTParser


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def doc() -> KdlDocument:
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


NAVIGATION_DOC = """\
app "my-service" version="1.0.0" {
    (network)server "primary" port=8080 tls=#true {
        host "localhost"
        host "127.0.0.1"
        timeout idle=30 connect=5
    }

    (network)server "replica" port=8081 tls=#false {
        host "replica.local"
        timeout idle=60 connect=5
    }

    router {
        route "GET" "/api/users" handler="users.list" auth=#true
        route "POST" "/api/users" handler="users.create" auth=#true
    }

    plugins {
        plugin "auth" enabled=#true {
            (jwt)secret "hs256" key=(regex)"hs(256|512)"
            expires (i32)3600
        }
        plugin "debug" enabled=#false
    }
}
"""


@pytest.fixture()
def nav_doc() -> KdlDocument:
    return parse(NAVIGATION_DOC)


# ---------------------------------------------------------------------------
# KdlNode.parent
# ---------------------------------------------------------------------------


class TestNodeParent:
    def test_root_parent_is_none(self, doc: KdlDocument) -> None:
        assert doc.nodes[0].parent is None
        assert doc.nodes[1].parent is None

    def test_grandchild_parent(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        child_a = root.children[0]
        grandchild = child_a.children[0]
        assert grandchild.parent is child_a
        assert child_a.parent is root

    def test_standalone_from_cst_wires_parents(self) -> None:
        cst = KDL2CSTParser().parse('package {\n  name my-pkg\n  version "1.0"\n}')
        node = KdlNode.from_cst(cst.nodes[0])
        assert node.parent is None
        assert node.children[0].parent is node
        assert node.children[1].parent is node


# ---------------------------------------------------------------------------
# KdlNode.root
# ---------------------------------------------------------------------------


class TestNodeRoot:
    def test_root_of_root_is_self(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        assert root.root is root

    def test_root_of_deep_node(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        grandchild = root.children[0].children[0]
        assert grandchild.root is root

    def test_root_of_top_level(self, doc: KdlDocument) -> None:
        top = doc.nodes[1]
        assert top.root is top


# ---------------------------------------------------------------------------
# KdlNode.document
# ---------------------------------------------------------------------------


class TestNodeDocument:
    def test_document_owned(self, doc: KdlDocument) -> None:
        assert doc.nodes[0].document is doc
        assert doc.nodes[0].children[0].document is doc

    def test_standalone_has_no_document(self) -> None:
        cst = KDL2CSTParser().parse("item 42")
        node = KdlNode.from_cst(cst.nodes[0])
        assert node.document is None

    def test_remove_child_clears_document_recursively(
        self, nav_doc: KdlDocument
    ) -> None:
        app = nav_doc.nodes[0]
        plugins = app.children[3]
        assert plugins.name == "plugins"
        for desc in plugins.iter_descendants():
            assert desc.document is nav_doc

        removed = app.remove_child(3)
        assert removed is plugins
        assert removed.parent is None
        assert removed.document is None
        for desc in removed.iter_descendants():
            assert desc.document is None
        # Internal parent links inside the detached subtree remain intact
        auth_plugin = removed.children[0]
        assert auth_plugin.parent is removed
        assert auth_plugin.children[0].parent is auth_plugin
        assert auth_plugin.children[0].root is removed

        # Re-attaching wires document back across all descendants
        app.add_child(removed)
        assert removed.document is nav_doc
        for desc in removed.iter_descendants():
            assert desc.document is nav_doc


# ---------------------------------------------------------------------------
# KdlNode.depth()
# ---------------------------------------------------------------------------


class TestNodeDepth:
    def test_root_depth(self, doc: KdlDocument) -> None:
        assert doc.nodes[0].depth() == 0
        assert doc.nodes[1].depth() == 0

    def test_child_depth(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        assert root.children[0].depth() == 1
        assert root.children[1].depth() == 1

    def test_grandchild_depth(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        assert root.children[0].children[0].depth() == 2


# ---------------------------------------------------------------------------
# KdlNode.index()
# ---------------------------------------------------------------------------


class TestNodeIndex:
    def test_root_index(self, doc: KdlDocument) -> None:
        assert doc.nodes[0].index() == 0
        assert doc.nodes[1].index() == 1

    def test_child_index(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        assert root.children[0].index() == 0
        assert root.children[1].index() == 1

    def test_standalone_root_index(self) -> None:
        cst = KDL2CSTParser().parse("item 42")
        node = KdlNode.from_cst(cst.nodes[0])
        assert node.index() == 0


# ---------------------------------------------------------------------------
# KdlNode.siblings()
# ---------------------------------------------------------------------------


class TestNodeSiblings:
    def test_root_siblings(self, doc: KdlDocument) -> None:
        assert doc.nodes[0].siblings() == doc.nodes
        assert doc.nodes[1].siblings() == doc.nodes

    def test_child_siblings(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        child_a = root.children[0]
        child_b = root.children[1]
        assert child_a.siblings() == [child_a, child_b]
        assert child_b.siblings() == [child_a, child_b]


# ---------------------------------------------------------------------------
# KdlNode.iter_descendants()
# ---------------------------------------------------------------------------


class TestNodeIterDescendants:
    def test_iter_descendants_order(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        names = [n.name for n in root.iter_descendants()]
        assert names == ["child-a", "grandchild", "child-b"]

    def test_empty_children(self, doc: KdlDocument) -> None:
        grandchild = doc.nodes[0].children[0].children[0]
        assert list(grandchild.iter_descendants()) == []

    def test_agrees_with_document_iter_nodes_subtree(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        doc_nodes = [
            n
            for n in doc.iter_nodes()
            if n is not root and doc.parent_of(n) is not None
        ]
        # All descendants of root
        subtree = list(root.iter_descendants())
        assert set(id(n) for n in subtree) == set(id(n) for n in doc_nodes)


# ---------------------------------------------------------------------------
# KdlNode.parents()
# ---------------------------------------------------------------------------


class TestNodeParents:
    def test_root_parents_empty(self, doc: KdlDocument) -> None:
        assert doc.nodes[0].parents() == []

    def test_child_parents(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        child_a = root.children[0]
        assert child_a.parents() == [root]

    def test_grandchild_parents(self, doc: KdlDocument) -> None:
        root = doc.nodes[0]
        child_a = root.children[0]
        grandchild = child_a.children[0]
        assert grandchild.parents() == [child_a, root]


# ---------------------------------------------------------------------------
# KdlNode.matches()
# ---------------------------------------------------------------------------


class TestNodeMatches:
    def test_matches_by_name(self, nav_doc: KdlDocument) -> None:
        server = nav_doc.select_one("server")
        assert server is not None
        assert server.matches("server")
        assert not server.matches("host")

    def test_matches_by_type(self, nav_doc: KdlDocument) -> None:
        server = nav_doc.select_one("(network)server")
        assert server is not None
        assert server.matches("(network)server")
        # "server" without type annotation matches any node named "server"
        assert server.matches("server")
        # A non-matching type annotation does NOT match
        assert not server.matches("(i32)server")

    def test_matches_wildcard(self, nav_doc: KdlDocument) -> None:
        server = nav_doc.select_one("server")
        assert server is not None
        assert server.matches("*")

    def test_matches_filter(self, nav_doc: KdlDocument) -> None:
        server = nav_doc.select_one("server[tls=#true]")
        assert server is not None
        assert server.matches("server[tls=#true]")
        assert not server.matches("server[tls=#false]")

    def test_matches_pseudo(self, nav_doc: KdlDocument) -> None:
        app = nav_doc.select_one("app")
        assert app is not None
        assert app.matches("*:root")

    def test_matches_with_combinator(self, nav_doc: KdlDocument) -> None:
        server = nav_doc.select_one("server")
        assert server is not None
        assert server.matches("app > server")
        assert not server.matches("router > server")

    def test_matches_descendant_combinator(self, nav_doc: KdlDocument) -> None:
        host = nav_doc.select_one("host")
        assert host is not None
        assert host.matches("app host")

    def test_no_match(self, nav_doc: KdlDocument) -> None:
        debug = nav_doc.select_one('plugin[0="debug"]')
        assert debug is not None
        assert not debug.matches("plugin[enabled=#true]")
        assert not debug.matches("nonexistent")


# ---------------------------------------------------------------------------
# KdlNode.closest()
# ---------------------------------------------------------------------------


class TestNodeClosest:
    def test_closest_returns_self(self, nav_doc: KdlDocument) -> None:
        server = nav_doc.select_one("server")
        assert server is not None
        assert server.closest("server") is server

    def test_closest_walks_to_parent(self, nav_doc: KdlDocument) -> None:
        host = nav_doc.select_one("host")
        assert host is not None
        # host -> server -> app
        assert host.closest("server") is not None
        assert host.closest("server").name == "server"  # type: ignore[union-attr]

    def test_closest_walks_to_grandparent(self, nav_doc: KdlDocument) -> None:
        host = nav_doc.select_one("host")
        assert host is not None
        assert host.closest("app") is nav_doc.nodes[0]

    def test_closest_returns_none(self, nav_doc: KdlDocument) -> None:
        host = nav_doc.select_one("host")
        assert host is not None
        assert host.closest("nonexistent") is None

    def test_closest_with_filter(self, nav_doc: KdlDocument) -> None:
        host = nav_doc.select_one('host[0="localhost"]')
        assert host is not None
        result = host.closest("server[tls=#true]")
        assert result is not None
        assert result.get_arg(0) == "primary"

    def test_closest_with_type(self, nav_doc: KdlDocument) -> None:
        host = nav_doc.select_one('host[0="localhost"]')
        assert host is not None
        # host -> server (has type annotation) -> app
        result = host.closest("(network)server")
        assert result is not None
        assert result.name == "server"
        assert result.type_annotation == "(network)"

    def test_closest_root_node(self, nav_doc: KdlDocument) -> None:
        app = nav_doc.nodes[0]
        assert app.closest("app") is app
        assert app.closest("nonexistent") is None


# ---------------------------------------------------------------------------
# KdlDocument backward compat
# ---------------------------------------------------------------------------


class TestDocumentBackwardCompat:
    def test_parent_of_agrees_with_node_parent(self, doc: KdlDocument) -> None:
        for node in doc.iter_nodes():
            assert doc.parent_of(node) is node.parent

    def test_depth_of_agrees_with_node_depth(self, doc: KdlDocument) -> None:
        for node in doc.iter_nodes():
            assert doc.depth_of(node) == node.depth()

    def test_index_of_agrees_with_node_index(self, doc: KdlDocument) -> None:
        for node in doc.iter_nodes():
            assert doc.index_of(node) == node.index()

    def test_siblings_of_agrees_with_node_siblings(self, doc: KdlDocument) -> None:
        for node in doc.iter_nodes():
            assert doc.siblings_of(node) == node.siblings()


class TestDocumentEqualityAndSubtreeMutation:
    def test_document_equality_and_repr(self) -> None:
        d1 = parse("a 1\nb 2\n")
        d2 = parse("a 1\nb 2\n")
        d3 = parse("a 1\nb 3\n")
        assert d1 == d2
        assert d1 != d3
        assert (d1 == "not a document") is False
        assert "KdlDocument(" in repr(d1)

    def test_document_span_setter(self) -> None:
        from kdlquery.types import Position, Span

        doc = parse("a 1")
        custom = Span(Position(1, 1, 0), Position(1, 4, 3))
        doc.span = custom
        assert doc.span == custom

    def test_add_insert_remove_node_propagates_document_to_descendants(self) -> None:
        doc = KdlDocument(nodes=[])
        grandchild = KdlNode.create("gc")
        child = KdlNode.create("c", children=[grandchild])
        root = KdlNode.create("r", children=[child])

        doc.add_node(root)
        assert root.document is doc
        assert child.document is doc
        assert grandchild.document is doc

        grandchild2 = KdlNode.create("gc2")
        root2 = KdlNode.create("r2", children=[grandchild2])
        doc.insert_node(0, root2)
        assert root2.document is doc
        assert grandchild2.document is doc

        doc.remove_node(1)
        assert root.document is None
        assert child.document is None
        assert grandchild.document is None

    def test_empty_doc_span_and_foreign_node_index_of(self) -> None:
        empty = KdlDocument(nodes=[])
        assert empty.span.start.offset == 0
        assert empty.span.end.offset == 0

        doc = parse("a { b; }")
        orphan = KdlNode.create("orphan")
        assert doc.index_of(orphan) == -1
        orphan.parent = doc.nodes[0]
        assert doc.index_of(orphan) == -1
