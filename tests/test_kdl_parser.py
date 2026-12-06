from pathlib import Path

import pytest

from kdlquery import KdlDocument, parse
from kdlquery.types import (
    CSTArgEntry,
    CSTPropEntry,
    CSTValue,
    KDLParseError,
)
from kdlquery._syntax import _build_line_starts
from kdlquery.parser import (
    KDL2CSTParser,
    offset_to_position,
)


_ROOT = Path(__file__).parent
_ALL_KDL_FILES = list((_ROOT / "kdl_test_cases/input").glob("*.kdl"))
_VALID_KDL_FILES = [f for f in _ALL_KDL_FILES if not f.name.endswith("_fail.kdl")]
_INVALID_KDL_FILES = [f for f in _ALL_KDL_FILES if f.name.endswith("_fail.kdl")]
_CUSTOM_FAIL_KDL_FILES = sorted((_ROOT / "kdl_test_cases/fail_input").glob("*.kdl"))


def _values_equal(a: object, b: object) -> bool:
    if isinstance(a, float) and isinstance(b, float) and a != a and b != b:
        return True
    return type(a) is type(b) and a == b


def _assert_docs_equal(direct: KdlDocument, from_cst: KdlDocument) -> None:
    assert direct.span == from_cst.span
    assert len(direct.nodes) == len(from_cst.nodes)
    for n1, n2 in zip(direct.nodes, from_cst.nodes):
        _assert_nodes_equal(n1, n2)


def _assert_nodes_equal(n1: object, n2: object) -> None:
    from kdlquery import KdlNode

    assert isinstance(n1, KdlNode) and isinstance(n2, KdlNode)
    assert n1.name == n2.name
    assert n1.type_annotation == n2.type_annotation
    assert n1.span == n2.span
    assert len(n1.args) == len(n2.args)
    for a1, a2 in zip(n1.args, n2.args):
        assert a1.type_annotation == a2.type_annotation
        assert a1.span == a2.span
        assert _values_equal(a1.value, a2.value)
    assert list(n1.properties.keys()) == list(n2.properties.keys())
    for k in n1.properties:
        p1, p2 = n1.properties[k], n2.properties[k]
        assert p1.type_annotation == p2.type_annotation
        assert p1.span == p2.span
        assert _values_equal(p1.value, p2.value)
    assert len(n1.children) == len(n2.children)
    for c1, c2 in zip(n1.children, n2.children):
        _assert_nodes_equal(c1, c2)


@pytest.mark.parametrize("file", _VALID_KDL_FILES, ids=lambda p: p.name)
def test_orig_kdl2_valid_cases(file: Path) -> None:
    src = file.read_text(encoding="utf-8-sig")
    cst_doc = KDL2CSTParser().parse(src)
    assert cst_doc.span.end.offset >= cst_doc.span.start.offset
    direct_doc = parse(src)
    _assert_docs_equal(direct_doc, KdlDocument.from_cst(cst_doc))


@pytest.mark.parametrize("file", _INVALID_KDL_FILES, ids=lambda p: p.name)
def test_orig_kdl2_invalid_cases(file: Path) -> None:
    src = file.read_text(encoding="utf-8-sig")
    with pytest.raises(KDLParseError):
        KDL2CSTParser().parse(src)
    with pytest.raises(KDLParseError):
        parse(src)


@pytest.mark.parametrize("file", _CUSTOM_FAIL_KDL_FILES, ids=lambda p: p.name)
def test_custom_fail_kdl2_cases(file: Path) -> None:
    src = file.read_text(encoding="utf-8-sig")
    with pytest.raises(KDLParseError):
        KDL2CSTParser().parse(src)
    with pytest.raises(KDLParseError):
        parse(src)


def test_kdl_parser_keeps_spans_and_entries() -> None:
    src = """
struct Main {
    item type=list {
        css "a[href]"
        attr href
        fallback #null
    }
}
"""
    doc = KDL2CSTParser().parse(src)

    assert len(doc.nodes) == 1
    root = doc.nodes[0]
    assert root.name.value == "struct"
    assert isinstance(root.entries[0], CSTArgEntry)
    assert root.entries[0].value.value == "Main"

    item = root.children[0]
    assert item.name.value == "item"

    prop_entries = [e for e in item.entries if isinstance(e, CSTPropEntry)]
    assert len(prop_entries) == 1
    assert prop_entries[0].key.value == "type"
    assert prop_entries[0].value.value == "list"

    arg_entries = [e for e in item.children[0].entries if isinstance(e, CSTArgEntry)]
    assert arg_entries[0].value.value == "a[href]"

    assert item.span.start.line > 0
    assert item.span.end.offset > item.span.start.offset


def test_kdl_parser_multiline_and_raw_strings() -> None:
    src = '''
@doc """
line1
line2
"""
define PAT=#"""
(?xs)
abc
"""#
'''
    doc = KDL2CSTParser().parse(src)

    assert len(doc.nodes) == 2
    doc_node = doc.nodes[0]
    define_node = doc.nodes[1]

    assert doc_node.name.value == "@doc"
    assert isinstance(doc_node.entries[0], CSTArgEntry)
    assert "line1" in doc_node.entries[0].value.value

    assert define_node.name.value == "define"
    assert isinstance(define_node.entries[0], CSTPropEntry)
    assert "(?xs)" in define_node.entries[0].value.value


def test_kdl_parser_accepts_dotted_bare_identifier_values() -> None:
    src = """
struct X {
    f { css-all .col-auto }
}
"""
    doc = KDL2CSTParser().parse(src)
    field = doc.nodes[0].children[0]
    css_all = field.children[0]
    assert css_all.name.value == "css-all"
    assert isinstance(css_all.entries[0], CSTArgEntry)
    assert css_all.entries[0].value.value == ".col-auto"


def test_kdl_parser_allows_string_identifier_node_name() -> None:
    src = """
repl {
    "from" "to"
}
"""
    doc = KDL2CSTParser().parse(src)
    repl_node = doc.nodes[0]
    child = repl_node.children[0]
    assert child.name.value == "from"
    assert isinstance(child.entries[0], CSTArgEntry)
    assert child.entries[0].value.value == "to"


def test_kdl_parser_parses_radix_and_keyword_numbers() -> None:
    src = """
node 0x10 0o10 0b10 #inf #-inf #nan
"""
    doc = KDL2CSTParser().parse(src)
    vals = [
        entry.value.value
        for entry in doc.nodes[0].entries
        if isinstance(entry, CSTArgEntry)
    ]
    assert vals[0] == 16
    assert vals[1] == 8
    assert vals[2] == 2
    assert isinstance(vals[3], (int, float))
    assert isinstance(vals[4], (int, float))
    assert isinstance(vals[5], (int, float))
    assert vals[3] > 0
    assert vals[4] < 0
    assert vals[5] != vals[5]


def test_kdl_parser_supports_slashdash_omission() -> None:
    src = """
/- dropped 1
kept 2
"""
    doc = KDL2CSTParser().parse(src)
    assert len(doc.nodes) == 1
    assert doc.nodes[0].name.value == "kept"
    assert doc.nodes[0].entries[0].value.value == 2


def test_kdl_parser_supports_nested_block_comments() -> None:
    src = """
/* outer
   /* inner */
*/
node 1
"""
    doc = KDL2CSTParser().parse(src)
    assert len(doc.nodes) == 1
    assert doc.nodes[0].name.value == "node"


def test_kdl_parser_raises_on_unterminated_block_comment() -> None:
    with pytest.raises(KDLParseError, match="Unterminated block comment"):
        KDL2CSTParser().parse("/* x")


def test_kdl_parser_raises_on_newline_in_quoted_string() -> None:
    bad = 'node "a\nb"'
    with pytest.raises(KDLParseError, match="Newline in quoted string"):
        KDL2CSTParser().parse(bad)


def test_kdl_parser_supports_escline_line_continuation() -> None:
    src = 'node "a" \\\n "b"'
    doc = KDL2CSTParser().parse(src)
    vals = [
        entry.value.value
        for entry in doc.nodes[0].entries
        if isinstance(entry, CSTArgEntry)
    ]
    assert vals == ["a", "b"]


def test_kdl_parser_handles_spec_like_package_example() -> None:
    src = '''
package {
  name my-pkg
  version "1.2.3"

  dependencies {
    lodash "^3.2.1" optional=#true alias=underscore
  }

  scripts {
    message """
      hello
      world
      """
    build #"""
      echo "foo"
      node -c "console.log('hello, world!');"
      echo "foo" > some-file.txt
      """#
  }

  the-matrix 1 2 3 \\
             4 5 6 \\
             7 8 9

  /-this-is-commented {
    this entire node {
      is gone
    }
  }
}
'''
    doc = KDL2CSTParser().parse(src)

    assert len(doc.nodes) == 1
    pkg = doc.nodes[0]
    assert pkg.name.value == "package"

    children = {n.name.value: n for n in pkg.children}
    assert "name" in children
    assert "version" in children
    assert "dependencies" in children
    assert "scripts" in children
    assert "the-matrix" in children
    assert "this-is-commented" not in children

    deps = children["dependencies"].children[0]
    assert deps.name.value == "lodash"
    dep_args = [e.value.value for e in deps.entries if isinstance(e, CSTArgEntry)]
    dep_props = {
        e.key.value: e.value.value for e in deps.entries if isinstance(e, CSTPropEntry)
    }
    assert dep_args == ["^3.2.1"]
    assert dep_props["optional"] is True
    assert dep_props["alias"] == "underscore"

    scripts = children["scripts"].children
    message = next(n for n in scripts if n.name.value == "message")
    build = next(n for n in scripts if n.name.value == "build")
    assert "hello" in message.entries[0].value.value
    assert "world" in message.entries[0].value.value
    assert "console.log('hello, world!');" in build.entries[0].value.value

    matrix = children["the-matrix"]
    matrix_vals = [e.value.value for e in matrix.entries if isinstance(e, CSTArgEntry)]
    assert matrix_vals == [1, 2, 3, 4, 5, 6, 7, 8, 9]


# -- Type annotation propagation --


class TestTypeAnnotationPropagation:
    def test_type_annotation_on_arg_value(self) -> None:
        doc = KDL2CSTParser().parse('node (array)"str"')
        arg = doc.nodes[0].entries[0]
        assert isinstance(arg, CSTArgEntry)
        assert isinstance(arg.value, CSTValue)
        assert arg.value.type_annotation is not None
        assert arg.value.type_annotation.raw == "(array)"

    def test_type_annotation_on_property_value(self) -> None:
        doc = KDL2CSTParser().parse("node prop=(u8)123")
        prop = doc.nodes[0].entries[0]
        assert isinstance(prop, CSTPropEntry)
        assert isinstance(prop.value, CSTValue)
        assert prop.value.type_annotation is not None
        assert prop.value.type_annotation.raw == "(u8)"

    def test_type_annotation_on_node(self) -> None:
        doc = KDL2CSTParser().parse('(published)date "1970-01-01"')
        assert doc.nodes[0].type_annotation is not None
        assert doc.nodes[0].type_annotation.raw == "(published)"

    def test_no_type_annotation(self) -> None:
        doc = KDL2CSTParser().parse('node "plain"')
        assert doc.nodes[0].type_annotation is None
        arg = doc.nodes[0].entries[0]
        assert isinstance(arg, CSTArgEntry)
        assert isinstance(arg.value, CSTValue)
        assert arg.value.type_annotation is None

    def test_typed_bare_identifier_value(self) -> None:
        doc = KDL2CSTParser().parse("node (array)str")
        arg = doc.nodes[0].entries[0]
        assert isinstance(arg, CSTArgEntry)
        assert isinstance(arg.value, CSTValue)
        assert arg.value.type_annotation is not None
        assert arg.value.type_annotation.raw == "(array)"
        assert arg.value.value == "str"


# -- Structured error codes --


class TestParseErrorCodes:
    """Every parse failure must carry a stable `code` and a non-empty `hint`."""

    def test_code_defaults_empty_for_backward_compat(self) -> None:
        # Old call form `KDLParseError(msg, line, col)` must still work.
        err = KDLParseError("legacy", line=2, col=3)
        assert err.msg == "legacy"
        assert err.line == 2
        assert err.col == 3
        assert err.code == ""
        assert err.hint == ""
        assert str(err) == "legacy: line 2 column 3"

    # One fixture per category. Each fixture is chosen to reliably land on the
    # targeted raise site.
    @pytest.mark.parametrize(
        "src,expected_code",
        [
            # --- raw strings (the motivating user case) ---
            # single-quote raw string hits a literal newline before closing #
            ('re foo #"(\\d+)"\nbar', "raw-string/newline"),
            # single-quote raw string runs to EOF without closing #
            ('re foo #"(\\d+)"', "raw-string/unterminated"),
            # multiline raw string: content not preceded by a newline
            ('x #"""body"""#', "multiline-raw-string/no-leading-newline"),
            # --- quoted strings ---
            ('x "open\n"', "quoted-string/newline"),
            ('x "open', "quoted-string/unterminated"),
            ('x "\\xZZ"', "quoted-string/decode"),
            # --- multiline (non-raw) strings ---
            ('x """body"""', "multiline-string/no-leading-newline"),
            ('x """\nbody', "multiline-string/unterminated"),
            # --- comments ---
            ("/* never closed", "block-comment/unterminated"),
            # --- disallowed code points ---
            ("x \u0001", "control-codepoint"),
            ("a\ufeff", "bom-outside-start"),
            ("x \u202a", "direction-control-codepoint"),
            # --- numbers ---
            ("x 123abc", "number/invalid-trailing"),
            ("x 0x1G", "number/invalid-trailing"),
            # --- children blocks ---
            ("x {", "children-block/unterminated"),
            ("x {} {}", "node/multiple-children-blocks"),
            # --- structural ---
            ('foo"bar"', "expected-whitespace"),
            ("true", "reserved-bare-identifier"),
            ("#$", "unexpected-character"),
            # expected-eol: two nodes on the same line, the second appears
            # right after a closing children block (no newline between).
            ("x {\n} y", "expected-eol"),
            # --- escline comment continuation ---
            ("node \\\n// comment\narg", "escline-comment-continuation"),
        ],
    )
    def test_raises_expected_code(self, src: str, expected_code: str) -> None:
        with pytest.raises(KDLParseError) as exc:
            KDL2CSTParser().parse(src)
        assert exc.value.code == expected_code, (
            f"expected code {expected_code!r}, got {exc.value.code!r} "
            f"(msg={exc.value.msg!r})"
        )
        assert exc.value.hint, f"hint empty for code {expected_code!r}"
        if expected_code == "raw-string/unterminated":
            assert "trailing #" in exc.value.hint

    def test_escline_comment_continuation_detailed(self) -> None:
        snippet = """
endpoint name="service" \\
        target="replica" \\
        // first explanatory comment
        // second explanatory comment
        "https://example.com/api"
"""
        with pytest.raises(KDLParseError) as exc:
            KDL2CSTParser().parse(snippet)
        assert exc.value.code == "escline-comment-continuation"
        assert exc.value.line == 4
        assert "/* ... */" in exc.value.hint

        # Empty lines between escline and comment should also raise
        with pytest.raises(KDLParseError) as exc2:
            KDL2CSTParser().parse("node \\\n\n    // comment\n    arg\n")
        assert exc2.value.code == "escline-comment-continuation"

        # Block comments across continuation are allowed and work as node-space
        doc_block = KDL2CSTParser().parse("node \\\n    /* comment */ \\\n    arg\n")
        assert len(doc_block.nodes) == 1
        assert doc_block.nodes[0].name.value == "node"
        assert len(doc_block.nodes[0].entries) == 1

        doc_block2 = KDL2CSTParser().parse("node \\\n    /* comment */ arg\n")
        assert len(doc_block2.nodes) == 1
        assert doc_block2.nodes[0].name.value == "node"
        assert len(doc_block2.nodes[0].entries) == 1

        # Same-line single-line comments remain valid KDL 2.0
        doc_sameline = KDL2CSTParser().parse("node \\ // same-line comment\n    arg\n")
        assert len(doc_sameline.nodes) == 1
        assert doc_sameline.nodes[0].name.value == "node"
        assert len(doc_sameline.nodes[0].entries) == 1


class TestPhase1Optimizations:
    def test_unannotated_value_raw(self) -> None:
        doc = KDL2CSTParser().parse('node 123 "hello" #true #null')
        entries = doc.nodes[0].entries
        assert [e.value.raw for e in entries] == ["123", '"hello"', "#true", "#null"]

    def test_radix_and_number_matching(self) -> None:
        doc = KDL2CSTParser().parse("node 0x1F 0o77 0b101 42 3.14 -10")
        values = [e.value.value for e in doc.nodes[0].entries]
        assert values == [0x1F, 0o77, 0b101, 42, 3.14, -10]


def test_build_line_starts() -> None:
    assert _build_line_starts("") == [0]
    assert _build_line_starts("node 1") == [0]
    assert _build_line_starts("a\nb\r\nc\rd") == [0, 2, 5, 7]
    assert _build_line_starts(
        "line1\u0085line2\u000bline3\u000cline4\u2028line5\u2029line6"
    ) == [0, 6, 12, 18, 24, 30]


def test_offset_to_position_mapping() -> None:
    source = "node {\n    sub 1\r\n    sub 2\n}"
    line_starts = _build_line_starts(source)
    # line 1: "node {\n" (0..6)
    # line 2: "    sub 1\r\n" (7..17)
    # line 3: "    sub 2\n" (18..27)
    # line 4: "}" (28..28)
    pos0 = offset_to_position(line_starts, 0)
    assert pos0.line == 1
    assert pos0.column == 1

    pos_nl1 = offset_to_position(line_starts, 6)
    assert pos_nl1.line == 1
    assert pos_nl1.column == 7

    pos_line2 = offset_to_position(line_starts, 7)
    assert pos_line2.line == 2
    assert pos_line2.column == 1

    pos_line2_sub = offset_to_position(line_starts, 11)
    assert pos_line2_sub.line == 2
    assert pos_line2_sub.column == 5

    pos_line3 = offset_to_position(line_starts, 18)
    assert pos_line3.line == 3
    assert pos_line3.column == 1

    pos_line4 = offset_to_position(line_starts, 28)
    assert pos_line4.line == 4
    assert pos_line4.column == 1


def test_bulk_codepoint_validation_bom() -> None:
    # BOM at offset 0 is allowed
    doc = KDL2CSTParser().parse("\ufeffnode 1")
    assert len(doc.nodes) == 1

    # BOM after offset 0 is disallowed
    with pytest.raises(KDLParseError) as exc:
        KDL2CSTParser().parse("node \ufeff1")
    assert exc.value.code == "bom-outside-start"
    assert exc.value.line == 1
    assert exc.value.col == 6


def test_bulk_codepoint_validation_disallowed() -> None:
    # Control code point
    with pytest.raises(KDLParseError) as exc:
        KDL2CSTParser().parse("first\nsecond \x08 third")
    assert exc.value.code == "control-codepoint"
    assert exc.value.line == 2
    assert exc.value.col == 8

    # Surrogate code point
    with pytest.raises(KDLParseError) as exc:
        KDL2CSTParser().parse("node \ud800")
    assert exc.value.code == "surrogate-codepoint"
    assert exc.value.line == 1
    assert exc.value.col == 6

    # Direction-control code point
    with pytest.raises(KDLParseError) as exc:
        KDL2CSTParser().parse("node\n  \u202e 1")
    assert exc.value.code == "direction-control-codepoint"
    assert exc.value.line == 2
    assert exc.value.col == 3


def test_multihash_raw_and_multiline_strings() -> None:
    # Multi-hash raw strings
    doc1 = KDL2CSTParser().parse(
        'node #"single raw"# ##"double raw"## ###"triple raw"###'
    )
    values1 = [e.value.value for e in doc1.nodes[0].entries]
    assert values1 == ["single raw", "double raw", "triple raw"]

    # Multiline raw strings
    doc2 = KDL2CSTParser().parse(
        'node #"""\n  multiline raw\n  """# ##"""\n  double ml\n  """##'
    )
    values2 = [e.value.value for e in doc2.nodes[0].entries]
    assert values2 == ["multiline raw", "double ml"]

    # Multiline raw string missing leading newline raises error
    with pytest.raises(KDLParseError) as exc:
        KDL2CSTParser().parse('node #"""no newline"""#')
    assert exc.value.code == "multiline-raw-string/no-leading-newline"

    # Unterminated raw string
    with pytest.raises(KDLParseError) as exc2:
        KDL2CSTParser().parse('node ##"unterminated"#')
    assert exc2.value.code == "raw-string/unterminated"


def test_nested_block_comments_depth_tracking() -> None:
    # Deeply nested block comments
    doc = KDL2CSTParser().parse("node /* outer /* mid /* inner */ mid2 */ outer2 */ 42")
    assert len(doc.nodes) == 1
    assert len(doc.nodes[0].entries) == 1
    assert doc.nodes[0].entries[0].value.value == 42

    # Unterminated nested block comment
    with pytest.raises(KDLParseError) as exc:
        KDL2CSTParser().parse("node /* outer /* inner */ missing_close 42")
    assert exc.value.code == "block-comment/unterminated"


def test_vectorized_escape_decoding() -> None:
    from kdlquery._syntax import _decode_escape_body

    # Plain fast path
    assert _decode_escape_body("plain text") == "plain text"

    # All standard escapes
    assert (
        _decode_escape_body(r"line\nbreak\r\ttab\b\f\\\"space\s")
        == 'line\nbreak\r\ttab\b\f\\"space '
    )

    # Unicode scalar escapes
    assert _decode_escape_body(r"\u{41}\u{1F600}") == "A\U0001f600"

    # Whitespace escapes
    assert _decode_escape_body("hello\\\n    world") == "helloworld"

    # Invalid escapes
    with pytest.raises(ValueError, match="Surrogate code point"):
        _decode_escape_body(r"\u{D800}")
    with pytest.raises(ValueError, match="exceeds maximum"):
        _decode_escape_body(r"\u{110000}")
    with pytest.raises(ValueError, match="Unterminated"):
        _decode_escape_body(r"\u{123")
    with pytest.raises(ValueError, match="Invalid escape sequence"):
        _decode_escape_body(r"\x")


def _assert_ast_trees_equal(actual: object, expected: object) -> None:
    import math
    from kdlquery import KdlNode

    assert isinstance(actual, KdlNode)
    assert isinstance(expected, KdlNode)
    assert actual.name == expected.name
    assert actual.type_annotation == expected.type_annotation
    assert actual.span == expected.span

    # Args
    assert len(actual.args) == len(expected.args)
    for a_act, a_exp in zip(actual.args, expected.args):
        if isinstance(a_act.value, float) and math.isnan(a_act.value):
            assert isinstance(a_exp.value, float) and math.isnan(a_exp.value)
        else:
            assert a_act.value == a_exp.value
        assert a_act.type_annotation == a_exp.type_annotation
        assert a_act.span == a_exp.span

    # Properties
    assert set(actual.properties.keys()) == set(expected.properties.keys())
    for k in actual.properties:
        p_act = actual.properties[k]
        p_exp = expected.properties[k]
        if isinstance(p_act.value, float) and math.isnan(p_act.value):
            assert isinstance(p_exp.value, float) and math.isnan(p_exp.value)
        else:
            assert p_act.value == p_exp.value
        assert p_act.type_annotation == p_exp.type_annotation
        assert p_act.span == p_exp.span

    # Children
    assert len(actual.children) == len(expected.children)
    for c_act, c_exp in zip(actual.children, expected.children):
        assert c_act.parent is actual
        assert c_exp.parent is expected
        _assert_ast_trees_equal(c_act, c_exp)


class TestDirectAstConstruction:
    def test_direct_ast_construction(self) -> None:
        from kdlquery import KdlDocument, parse

        src = """\
(service)database "postgres" port=5432 active=#true {
    (cluster)node "db-1" primary=#true
    (cluster)node "db-2" primary=#false
}
"""
        doc = parse(src)
        assert isinstance(doc, KdlDocument)
        assert len(doc.nodes) == 1

        db = doc.nodes[0]
        assert db.name == "database"
        assert db.type_annotation == "(service)"
        assert len(db.args) == 1
        assert db.args[0].value == "postgres"
        assert db.properties["port"].value == 5432
        assert db.properties["active"].value is True
        assert db.parent is None
        assert db.document is doc

        assert len(db.children) == 2
        child1, child2 = db.children
        assert child1.name == "node"
        assert child1.type_annotation == "(cluster)"
        assert child1.args[0].value == "db-1"
        assert child1.properties["primary"].value is True
        assert child1.parent is db
        assert child1.document is doc
        assert child1.depth() == 1

        assert child2.name == "node"
        assert child2.args[0].value == "db-2"
        assert child2.properties["primary"].value is False
        assert child2.parent is db
        assert child2.document is doc
        assert child2.depth() == 1

        assert doc.siblings_of(child1) == [child1, child2]

    def test_slashdash_discarding(self) -> None:
        from kdlquery import parse

        src = """\
/- discarded_node 1
real_node 10 /- "dropped_arg" 20 /- dropped_prop="foo" kept_prop="bar" {
    /- discarded_child
    real_child 30
}
"""
        doc = parse(src)
        assert len(doc.nodes) == 1
        node = doc.nodes[0]
        assert node.name == "real_node"
        assert [a.value for a in node.args] == [10, 20]
        assert list(node.properties.keys()) == ["kept_prop"]
        assert node.properties["kept_prop"].value == "bar"
        assert len(node.children) == 1
        assert node.children[0].name == "real_child"
        assert node.children[0].args[0].value == 30
        assert node.children[0].parent is node
        assert node.children[0].document is doc

    def test_empty_document(self) -> None:
        from kdlquery import KdlDocument, parse

        doc = parse("")
        assert isinstance(doc, KdlDocument)
        assert len(doc.nodes) == 0
        assert doc.span.start.offset == 0
        assert doc.span.end.offset == 0


class TestCstStructureFidelity:
    def test_cst_structure_fidelity(self) -> None:
        from kdlquery.types import (
            CSTDocument,
            CSTIdentifier,
            CSTNode,
            CSTTypeAnnotation,
        )

        src = '(app)web-server "primary" port=(u16)8080 {\n    endpoint "/health"\n}'
        cst = KDL2CSTParser().parse(src)

        assert isinstance(cst, CSTDocument)
        assert len(cst.nodes) == 1
        node = cst.nodes[0]
        assert isinstance(node, CSTNode)
        assert node.has_children_block is True
        assert node.children_block_span is not None

        assert isinstance(node.name, CSTIdentifier)
        assert node.name.value == "web-server"
        assert node.name.raw == "web-server"

        assert isinstance(node.type_annotation, CSTTypeAnnotation)
        assert node.type_annotation.raw == "(app)"

        assert len(node.entries) == 2
        arg_entry = node.entries[0]
        assert isinstance(arg_entry, CSTArgEntry)
        assert isinstance(arg_entry.value, CSTValue)
        assert arg_entry.value.value == "primary"
        assert arg_entry.value.raw == '"primary"'

        prop_entry = node.entries[1]
        assert isinstance(prop_entry, CSTPropEntry)
        assert isinstance(prop_entry.key, CSTIdentifier)
        assert prop_entry.key.value == "port"
        assert isinstance(prop_entry.value, CSTValue)
        assert prop_entry.value.value == 8080
        assert prop_entry.value.type_annotation is not None
        assert prop_entry.value.type_annotation.raw == "(u16)"

        assert len(node.children) == 1
        child = node.children[0]
        assert child.name.value == "endpoint"
        assert child.has_children_block is False
        assert child.children_block_span is None


class TestDirectAstAndCstEquivalence:
    def test_various_documents_equivalence(self) -> None:
        from kdlquery import KdlDocument, parse

        snippets = [
            'node "arg" prop=123',
            '(pub)item "str" (u8)42 key=(bool)#true',
            "empty_node",
            'parent {\n    child-a 1\n    child-b key="val" {\n        grandchild\n    }\n}',
            "node 0x1F 0b101 #-inf #null #nan",
            '/- discarded\nnode /- "arg" 123 /- prop="bad" good="yes" {\n    /- skipped { sub }\n    child\n}',
        ]
        for src in snippets:
            direct_doc = parse(src)
            cst_doc = KDL2CSTParser().parse(src)
            adapted_doc = KdlDocument.from_cst(cst_doc)

            assert len(direct_doc.nodes) == len(adapted_doc.nodes)
            assert direct_doc.span == adapted_doc.span

            for n_dir, n_adp in zip(direct_doc.nodes, adapted_doc.nodes):
                assert n_dir.parent is None
                assert n_adp.parent is None
                assert n_dir.document is direct_doc
                assert n_adp.document is adapted_doc
                _assert_ast_trees_equal(n_dir, n_adp)


class TestPublicExportsAndLazySpans:
    def test_exports(self) -> None:
        import kdlquery
        from kdlquery.types import CSTDocument

        # Public API surface stays focused; low-level internals are omitted from __all__ and dir()
        assert len(kdlquery.__all__) == 17
        assert set(dir(kdlquery)) == set(kdlquery.__all__)
        assert "KDL2CSTParser" not in kdlquery.__all__
        assert "CSTDocument" not in kdlquery.__all__
        assert "offset_to_position" not in kdlquery.__all__

        # Low-level CST symbols remain lazily resolvable at runtime for backward compatibility
        assert callable(kdlquery.offset_to_position)  # type: ignore[attr-defined]
        assert kdlquery.KDL2CSTParser is KDL2CSTParser  # type: ignore[attr-defined]
        assert kdlquery.CSTDocument is CSTDocument  # type: ignore[attr-defined]
        with pytest.raises(AttributeError):
            getattr(kdlquery, "_nonexistent_symbol_xyz")


class TestSyntaxEdgeCases:
    def test_offset_to_position_clamps_negative_offset(self) -> None:
        pos = offset_to_position([0, 5], -1)
        assert pos.line == 1

    def test_signed_radix_integers_and_multiline_edge_cases(self) -> None:
        doc = parse("n +0x10 -0x10 +0o10 -0b101\n")
        assert [a.value for a in doc.nodes[0].args] == [16, -16, 8, -5]

        # Chained esclines inside multiline string + \s on closing line
        src = 'n """\n  a\\\n  b\\\n  c\n  \\s"""\n'
        assert parse(src).nodes[0].get_arg(0) == "a  b  c"

        # Invalid escapes & closing-line errors
        from kdlquery._syntax import (
            _decode_escape_body,
            _extract_prefix_from_closing_raw,
        )

        with pytest.raises(ValueError, match="Unterminated escape"):
            _decode_escape_body("abc\\")
        with pytest.raises(ValueError, match="Unterminated escape"):
            _extract_prefix_from_closing_raw("  \\")
        with pytest.raises(ValueError, match="Non-whitespace escape"):
            _extract_prefix_from_closing_raw("  \\n")
        with pytest.raises(KDLParseError):
            parse('n #"""\n  hi\n  x"""#\n')


class TestFastAndCstParserSlowPaths:
    @pytest.mark.parametrize(
        "src",
        [
            # Slashdashed nodes with type annotations, args, props, nested & slashdashed children
            '/- (t)"name" (a)1 #"raw"# k=(v)"val" /- "skip" /- sk=1 /- { inner 1; } { child 2 { leaf 3; }; }\nreal 1\n',
            "/- node /* c */ \\\n    1 \\\n    k=2 \\\n    { a; b; }\nkept\n",
            'parent {\n    /- (t)child 1 k=2 { sub 3; }\n    /- "q" #"r"# #true #false #null #inf #-inf #nan\n    ok 42\n}\n',
            # Slashdashed children blocks before and after real children block (root + nested)
            "a /- { x 1; } { y 2; } /- { z 3; }\n",
            "p {\n    a /- { x 1; } { y 2; } /- { z 3; }\n    b /- { only_skipped; }\n}\n",
            # Inline block comments and esclines around every syntactic position
            '(/* c */ t /* c */) /* c */ "node" /* c */ (/* c */ u8 /* c */) /* c */ 1 /* c */ "k"=(/* c */ s /* c */) /* c */ "v" /* c */ {\n    /* c */ child /* c */ 2 /* c */;\n}\n',
            'node \\\n    (t)1 \\\n    k=(t)"v" \\\n    {\n        sub \\\n            a=1 \\\n            2\n    }\n',
            # Multiline & raw strings as node name, prop key, prop value, arg, and type annotation
            '("""\n  ty\n  """)"""\n  nm\n  """ #"""\n  arg\n  """# """\n  pk\n  """=#"""\n  pv\n  """#\n',
            # Quoted string with CRLF whitespace escape
            'n "hello\\\r\n   world"\n',
            # Non-ASCII identifiers, keys, values, and type annotations (root + nested)
            '(тип)узел (арг)значение ключ=(св)данные {\n    потомок "а" б=1.5 в=#true г=#false д=#null е=#inf ж=#-inf з=#nan\n}\n',
            # Signed/dotted non-numeric bare identifiers
            "+foo -bar .baz +.qux -.quux --flag\n",
            # Semicolon-separated single-line children & trailing comments
            "a { b 1; c 2; d 3 } // trailing\n",
            # Slashdash before args and props with comments/newlines
            "n /- /* c */ (t)1 /- /* c */ k=(t)2 3 k2=4\n",
        ],
    )
    def test_valid_slow_paths_parity(self, src: str) -> None:
        cst_doc = KDL2CSTParser().parse(src)
        direct_doc = parse(src)
        _assert_docs_equal(direct_doc, KdlDocument.from_cst(cst_doc))

    @pytest.mark.parametrize(
        "bad",
        [
            # Invalid hash keywords & trailing ident chars
            "n #truex\n",
            "n #false1\n",
            "n #null_\n",
            "n #inf2\n",
            "n #-infx\n",
            "n #nanx\n",
            "n #bogus\n",
            "n k=#bogus\n",
            # Reserved bare identifiers in node, key, type, value positions
            "true 1\n",
            "n true\n",
            "n false=1\n",
            "(null)n 1\n",
            "n (inf)1\n",
            "n k=nan\n",
            "n -inf\n",
            # Invalid number-like bare identifiers
            ".5 1\n",
            "+.5 1\n",
            "-.5 1\n",
            "n .5\n",
            "n +1abc\n",
            "n -1abc\n",
            "n 1e\n",
            "n 0x\n",
            "n 0o8\n",
            "n 0b2\n",
            # Unterminated strings, raw strings, comments, children blocks
            'n "unterminated\n',
            'n #"unterminated\n',
            "n /* unterminated\n",
            "n {\n    a 1\n",
            "n { a { b 1 }\n",
            "}\n",
            # Multiple children blocks & entries after children block
            "n { a; } { b; }\n",
            "n { a; } extra\n",
            "p { n { a; } { b; }; }\n",
            "n /- { a; } 1\n",
            # Invalid slashdash positions (root and nested)
            "/-\n",
            "/- ;\n",
            "p { /- }\n",
            "n /-\n",
            "n /- ;\n",
            "n k=/- 1\n",
            "n { a; } /- 1\n",
            "/- n { unterminated\n",
            # Escline errors (non-ws after backslash, comment continuation, nested)
            "n \\ x\n",
            "n \\\n// comment\n1\n",
            "p { n \\\n// comment\n1; }\n",
            # Bad type annotations
            "() n\n",
            "(a n\n",
            "n () 1\n",
            "n (a 1\n",
            "n k=() 1\n",
            # Missing value after '=' or unexpected tokens
            "n k=\n",
            "n k=;\n",
            "n k={ a; }\n",
            "p { n k= }\n",
        ],
    )
    def test_invalid_slow_paths_raise_in_both_parsers(self, bad: str) -> None:
        with pytest.raises(KDLParseError):
            KDL2CSTParser().parse(bad)
        with pytest.raises(KDLParseError):
            parse(bad)
