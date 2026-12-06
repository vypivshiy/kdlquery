"""Property-based and differential fuzzing tests powered by Hypothesis.

Run fast CI profile (default, 100 examples per test):
    uv run pytest tests/test_fuzz.py

Run deep fuzzing profile (2000 examples per test) with statistics:
    uv run pytest tests/test_fuzz.py --hypothesis-profile=fuzz --hypothesis-show-statistics
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from hypothesis import event, given, strategies as st

from kdlquery import KDLParseError, KdlDocument, KdlNode, KdlValue, SelectorError, parse
from kdlquery._syntax import _NEWLINES, _RESERVED_BARE_IDS, _UNICODE_SPACES
from kdlquery.parser import KDL2CSTParser
from kdlquery.types import CSTDocument, CSTNode

# ---------------------------------------------------------------------------
# Corpus & lexical building blocks
# ---------------------------------------------------------------------------

_CORPUS_DIR = Path(__file__).parent / "kdl_test_cases" / "input"
_CORPUS: list[str] = [
    p.read_text(encoding="utf-8-sig")
    for p in sorted(_CORPUS_DIR.glob("*.kdl"))
]

_UNICODE_SPACE_LIST = sorted(_UNICODE_SPACES)
_NEWLINE_LIST = sorted(_NEWLINES) + ["\r\n"]

_KDL_MUTATION_TOKENS: list[str] = [
    "/-",
    "/*",
    "*/",
    "//",
    "\\",
    '"""',
    '#"""',
    '"""#',
    '#"',
    '"#',
    "{",
    "}",
    ";",
    "=",
    "(",
    ")",
    "#true",
    "#false",
    "#null",
    "#inf",
    "#-inf",
    "#nan",
    "\ufeff",
    "\r\n",
    "\n",
    "\r",
    "\u0085",
    "\u2028",
    "\u2029",
    "\u00a0",
    "\u3000",
    "\x00",
    "\u200e",
]

_SELECTOR_TOKENS: list[str] = [
    " ",
    ">",
    "+",
    "~",
    ",",
    "*",
    "[",
    "]",
    "(",
    ")",
    ":",
    "=",
    "^=",
    "$=",
    "~=",
    '"',
    "'",
    "\\",
    ":not(",
    ":has(",
    ":nth-child(",
    ":first-child",
    ":last-child",
    ":empty",
    ":root",
    "odd",
    "even",
    "2n+1",
    "-n+3",
    "0",
    "1",
    "#true",
    "#false",
    "#null",
    "node",
    "a",
    "b",
    "type",
]


# ---------------------------------------------------------------------------
# Comparison & CST invariant helpers
# ---------------------------------------------------------------------------


def _values_equal(a: object, b: object) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return a == b
    return type(a) is type(b) and a == b


def _assert_nodes_equal(
    n1: KdlNode,
    n2: KdlNode,
    *,
    check_spans: bool = True,
) -> None:
    assert n1.name == n2.name
    assert n1.type_annotation == n2.type_annotation
    if check_spans:
        assert n1.span == n2.span
    assert len(n1.args) == len(n2.args)
    for a1, a2 in zip(n1.args, n2.args):
        assert a1.type_annotation == a2.type_annotation
        if check_spans:
            assert a1.span == a2.span
        assert _values_equal(a1.value, a2.value)
    assert list(n1.properties.keys()) == list(n2.properties.keys())
    for k in n1.properties:
        p1, p2 = n1.properties[k], n2.properties[k]
        assert p1.type_annotation == p2.type_annotation
        if check_spans:
            assert p1.span == p2.span
        assert _values_equal(p1.value, p2.value)
    assert len(n1.children) == len(n2.children)
    for c1, c2 in zip(n1.children, n2.children):
        _assert_nodes_equal(c1, c2, check_spans=check_spans)


def _assert_docs_equal(
    d1: KdlDocument,
    d2: KdlDocument,
    *,
    check_spans: bool = True,
) -> None:
    if check_spans:
        assert d1.span == d2.span
    assert len(d1.nodes) == len(d2.nodes)
    for n1, n2 in zip(d1.nodes, d2.nodes):
        _assert_nodes_equal(n1, n2, check_spans=check_spans)


def _assert_cst_spans_valid(cst_doc: CSTDocument, src_len: int) -> None:
    assert 0 <= cst_doc.span.start.offset <= cst_doc.span.end.offset <= src_len

    def _check_node(node: CSTNode, parent_start: int, parent_end: int) -> None:
        s, e = node.span.start.offset, node.span.end.offset
        assert parent_start <= s <= e <= parent_end
        assert node.span.start.line >= 1 and node.span.start.column >= 1
        assert node.span.end.line >= 1 and node.span.end.column >= 1
        for child in node.children:
            _check_node(child, s, e)

    for node in cst_doc.nodes:
        _check_node(node, 0, src_len)


def _check_differential_parse(src: str) -> None:
    cst_err: KDLParseError | None = None
    fast_err: KDLParseError | None = None
    cst_doc: CSTDocument | None = None
    fast_doc: KdlDocument | None = None

    try:
        cst_doc = KDL2CSTParser().parse(src)
    except KDLParseError as exc:
        cst_err = exc

    try:
        fast_doc = parse(src)
    except KDLParseError as exc:
        fast_err = exc

    if cst_err is not None or fast_err is not None:
        assert cst_err is not None and fast_err is not None, (
            f"Parser disagreement on {src!r}:\n"
            f"  CST:  {cst_err!r}\n"
            f"  Fast: {fast_err!r}"
        )
        event(f"parse_error:{fast_err.code or 'generic'}")
        return

    assert cst_doc is not None and fast_doc is not None
    event("parsed_ok")
    _assert_cst_spans_valid(cst_doc, len(src))
    _assert_docs_equal(fast_doc, KdlDocument.from_cst(cst_doc), check_spans=True)


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------


@st.composite
def _mutated_kdl_source(draw: st.DrawFn) -> str:
    """Mutate real KDL 2.0 test-suite documents to reach deep parser states."""
    s = draw(st.sampled_from(_CORPUS))
    num_ops = draw(st.integers(1, 5))
    for _ in range(num_ops):
        op = draw(st.sampled_from(["insert", "delete", "replace", "splice", "dup"]))
        idx = draw(st.integers(0, len(s)))
        if op == "insert":
            tok = draw(
                st.sampled_from(_KDL_MUTATION_TOKENS)
                | st.text(max_size=4)
            )
            s = s[:idx] + tok + s[idx:]
        elif op == "delete" and s:
            end = draw(st.integers(idx, min(len(s), idx + 16)))
            s = s[:idx] + s[end:]
        elif op == "replace" and s:
            end = draw(st.integers(idx, min(len(s), idx + 8)))
            tok = draw(st.sampled_from(_KDL_MUTATION_TOKENS))
            s = s[:idx] + tok + s[end:]
        elif op == "splice":
            other = draw(st.sampled_from(_CORPUS))
            j = draw(st.integers(0, len(other)))
            s = s[:idx] + other[j:]
        elif op == "dup" and s:
            end = draw(st.integers(idx, min(len(s), idx + 16)))
            s = s[:idx] + s[idx:end] + s[idx:]
    return s


@st.composite
def _ws(draw: st.DrawFn) -> str:
    return "".join(
        draw(st.lists(st.sampled_from(_UNICODE_SPACE_LIST), min_size=1, max_size=3))
    )


@st.composite
def _node_space(draw: st.DrawFn) -> str:
    kind = draw(st.sampled_from(["ws", "block_comment", "nested_comment", "escline"]))
    if kind == "ws":
        return draw(_ws())
    if kind == "block_comment":
        return "/* comment */"
    if kind == "nested_comment":
        return "/* outer /* inner */ outer */"
    nl = draw(st.sampled_from(_NEWLINE_LIST))
    return "\\" + draw(_ws()) + nl + draw(_ws())


@st.composite
def _grammar_kdl_atom(draw: st.DrawFn) -> str:
    kind = draw(
        st.sampled_from(
            [
                "bare",
                "quoted",
                "multiline",
                "raw",
                "int_dec",
                "int_hex",
                "int_oct",
                "int_bin",
                "float",
                "keyword",
            ]
        )
    )
    if kind == "bare":
        return draw(st.sampled_from(["foo", "bar-baz", ".dot", "-dash", "+plus", "a1_2"]))
    if kind == "quoted":
        inner = draw(
            st.sampled_from(
                [
                    "",
                    "hello",
                    r"a\nb\tc",
                    r"quote\"slash\\",
                    r"\u{1F600}",
                    r"ws\   \n  escape",
                ]
            )
        )
        return f'"{inner}"'
    if kind == "multiline":
        return '"""\n  line1\n  line2\n  """'
    if kind == "raw":
        hashes = "#" * draw(st.integers(1, 3))
        return f'{hashes}"raw\\n\\"text"{hashes}'
    if kind == "int_dec":
        return draw(st.sampled_from(["0", "42", "-1_000", "+7_8_9"]))
    if kind == "int_hex":
        return draw(st.sampled_from(["0x1a_2B", "-0xFF", "+0x0"]))
    if kind == "int_oct":
        return draw(st.sampled_from(["0o755", "-0o1_0"]))
    if kind == "int_bin":
        return draw(st.sampled_from(["0b1010_0101", "+0b1"]))
    if kind == "float":
        return draw(st.sampled_from(["0.0", "-3.14", "1e10", "2.5E-3", "1_0.0_5"]))
    return draw(st.sampled_from(["#true", "#false", "#null", "#inf", "#-inf", "#nan"]))


@st.composite
def _grammar_kdl_doc(draw: st.DrawFn, depth: int = 0) -> str:
    """Generate structured KDL 2.0 documents exercising rich grammar combinations."""
    parts: list[str] = []
    if depth == 0 and draw(st.booleans()):
        parts.append("\ufeff")
    if depth == 0 and draw(st.booleans()):
        parts.append("/- kdl-version 2\n")

    num_nodes = draw(st.integers(0, 4))
    for _ in range(num_nodes):
        if draw(st.booleans()):
            parts.append("// line comment" + draw(st.sampled_from(_NEWLINE_LIST)))
        if draw(st.integers(0, 4)) == 0:
            parts.append("/-")
            if draw(st.booleans()):
                parts.append(draw(_node_space()))
        if draw(st.integers(0, 3)) == 0:
            type_tok = draw(st.sampled_from(["u8", "str", '"my type"']))
            parts.append(f"({type_tok})")
        parts.append(draw(st.sampled_from(["node", "item", '"quoted node"', ".cls", "-n"])))

        # Args & props
        for _ in range(draw(st.integers(0, 3))):
            parts.append(draw(_node_space()))
            if draw(st.integers(0, 5)) == 0:
                parts.append("/-")
            if draw(st.booleans()):
                key = draw(st.sampled_from(["k", "a-b", '"k=v"', ".p"]))
                val = draw(_grammar_kdl_atom())
                if draw(st.integers(0, 3)) == 0:
                    val = f"(t){val}"
                parts.append(f"{key}={val}")
            else:
                val = draw(_grammar_kdl_atom())
                if draw(st.integers(0, 3)) == 0:
                    val = f"(t){val}"
                parts.append(val)

        # Optional children block
        if depth < 2 and draw(st.integers(0, 2)) == 0:
            parts.append(draw(_node_space()))
            if draw(st.integers(0, 5)) == 0:
                parts.append("/-")
            inner = draw(_grammar_kdl_doc(depth=depth + 1))
            parts.append("{" + inner + "}")

        sep = draw(st.sampled_from(_NEWLINE_LIST + [";"]))
        parts.append(sep)

    return "".join(parts)


# Safe Unicode Scalar Values (no surrogates; KDL strings must be USVs)
_USV_CHAR = st.characters(codec="utf-8")

_NASTY_STRINGS = st.sampled_from(
    [
        "",
        " ",
        "   ",
        "\t",
        "\u00a0",
        "\u3000",
        "\n",
        "\r",
        "\r\n",
        "\n\n",
        " \n \n ",
        "\u00a0\n\u3000\n",
        '"""',
        'a\n"""\nb',
        '"""\n"""',
        'line1\n  """  \nline2',
        "\\",
        '\\"',
        'foo"bar',
        "a\u0085b",
        "a\u2028b",
        "a\u2029b",
        "\ufeff",
        "\x00",
        "\x1f",
        "\x7f",
        "\u200e",
        ".5",
        "-.5",
        "+.5",
        "+0",
        "-0",
        "123",
        "#true",
        "#nan",
        "node>child",
        "a+b~c,d",
        "[k=v]",
        *sorted(_RESERVED_BARE_IDS),
    ]
)

_KDL_STR = st.one_of(
    _NASTY_STRINGS,
    st.text(_USV_CHAR, max_size=24),
)

_KDL_TYPE_ANN = st.one_of(
    st.none(),
    st.sampled_from(["(u8)", "(f64)", "(str)", '("true")', '("a>b")']),
)

_KDL_PRIMITIVE = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**20), max_value=10**20),
    st.floats(allow_nan=True, allow_infinity=True),
    _KDL_STR,
)

_KDL_VALUE = st.builds(
    KdlValue,
    value=_KDL_PRIMITIVE,
    type_annotation=_KDL_TYPE_ANN,
)


def _kdl_node_strategy() -> st.SearchStrategy[KdlNode]:
    return st.recursive(
        st.builds(
            KdlNode,
            name=_KDL_STR,
            type_annotation=_KDL_TYPE_ANN,
            args=st.lists(_KDL_VALUE, max_size=3),
            properties=st.dictionaries(_KDL_STR, _KDL_VALUE, max_size=3),
        ),
        lambda children_st: st.builds(
            KdlNode,
            name=_KDL_STR,
            type_annotation=_KDL_TYPE_ANN,
            args=st.lists(_KDL_VALUE, max_size=2),
            properties=st.dictionaries(_KDL_STR, _KDL_VALUE, max_size=2),
            children=st.lists(children_st, max_size=2),
        ),
        max_leaves=6,
    )


def _wire_tree(doc: KdlDocument) -> KdlDocument:
    """Wire parent and document back-references for synthetically built trees."""

    def _wire_node(node: KdlNode, parent: KdlNode | None) -> None:
        node.parent = parent
        node._document = doc
        for child in node.children:
            _wire_node(child, node)

    for root in doc.nodes:
        _wire_node(root, None)
    return doc


_KDL_DOCUMENT = st.builds(
    lambda nodes: _wire_tree(KdlDocument(nodes=nodes)),
    st.lists(_kdl_node_strategy(), max_size=5),
)


# ---------------------------------------------------------------------------
# 1. Differential parser fuzzing (fast AST parser vs CST parser)
# ---------------------------------------------------------------------------


@given(src=st.text(max_size=120))
def test_fuzz_differential_random_text(src: str) -> None:
    _check_differential_parse(src)


@given(src=_mutated_kdl_source())
def test_fuzz_differential_mutated_corpus(src: str) -> None:
    _check_differential_parse(src)


@given(src=_grammar_kdl_doc())
def test_fuzz_differential_grammar_kdl(src: str) -> None:
    _check_differential_parse(src)


# ---------------------------------------------------------------------------
# 2. Serializer <-> Parser round-trip fuzzing
# ---------------------------------------------------------------------------


@given(
    doc=_KDL_DOCUMENT,
    indent_str=st.sampled_from(["  ", "    ", "\t"]),
)
def test_fuzz_serializer_roundtrip_and_idempotence(
    doc: KdlDocument,
    indent_str: str,
) -> None:
    rendered = doc.to_kdl(indent_str=indent_str)
    reparsed = parse(rendered)
    _assert_docs_equal(doc, reparsed, check_spans=False)

    # Idempotence: second serialization must be byte-identical
    assert reparsed.to_kdl(indent_str=indent_str) == rendered


@given(
    cp=st.integers(0xD800, 0xDFFF),
    prefix=st.text(_USV_CHAR, max_size=6),
    suffix=st.text(_USV_CHAR, max_size=6),
)
def test_fuzz_serializer_rejects_surrogates(cp: int, prefix: str, suffix: str) -> None:
    bad = prefix + chr(cp) + suffix
    doc = _wire_tree(KdlDocument(nodes=[KdlNode(name="n", args=[KdlValue(bad)])]))
    with pytest.raises(ValueError, match="surrogate"):
        doc.to_kdl()


# ---------------------------------------------------------------------------
# 3. CSS3 Selector fuzzing (crash-safety, algebraic laws, disambiguation)
# ---------------------------------------------------------------------------

_SAMPLE_DOC = parse(
    """
    (cfg)server "main" port=8080 tls=#true {
        route "/api" method="GET" {
            handler "v1"
            handler "v2"
        }
        route "/health" method="GET"
    }
    worker count=4
    """
)


@given(sel=st.text(max_size=80))
def test_fuzz_selector_random_text_no_crash(sel: str) -> None:
    try:
        res = _SAMPLE_DOC.select(sel)
    except SelectorError:
        event("selector_error")
        return
    event("selector_ok")
    assert isinstance(res, list)


@given(
    tokens=st.lists(st.sampled_from(_SELECTOR_TOKENS), min_size=1, max_size=14),
)
def test_fuzz_selector_token_soup_no_crash(tokens: list[str]) -> None:
    sel = "".join(tokens)
    try:
        res = _SAMPLE_DOC.select(sel)
    except SelectorError:
        event("selector_error")
        return
    event("selector_ok")
    assert isinstance(res, list)


# Small vocabulary tree + selectors for algebraic/metamorphic checks
_SIMPLE_NAME = st.sampled_from(["a", "b", "c"])
_SIMPLE_TYPE = st.sampled_from([None, "(t1)", "(t2)"])


def _simple_node_strategy() -> st.SearchStrategy[KdlNode]:
    return st.recursive(
        st.builds(
            KdlNode,
            name=_SIMPLE_NAME,
            type_annotation=_SIMPLE_TYPE,
            properties=st.dictionaries(
                st.sampled_from(["k", "m"]),
                st.builds(KdlValue, value=st.sampled_from(["x", "y", 1, True])),
                max_size=2,
            ),
        ),
        lambda ch: st.builds(
            KdlNode,
            name=_SIMPLE_NAME,
            type_annotation=_SIMPLE_TYPE,
            children=st.lists(ch, max_size=3),
        ),
        max_leaves=8,
    )


_SIMPLE_DOC = st.builds(
    lambda nodes: _wire_tree(KdlDocument(nodes=nodes)),
    st.lists(_simple_node_strategy(), min_size=1, max_size=4),
)

_SIMPLE_SELECTOR = st.sampled_from(
    [
        "a",
        "b",
        "c",
        "*",
        "(t1)a",
        "(t2)*",
        "[k]",
        '[k="x"]',
        "[m=1]",
        ":empty",
        ":first-child",
        ":last-child",
        ":nth-child(odd)",
        ":nth-child(2n)",
    ]
)


@given(doc=_SIMPLE_DOC, sel_a=_SIMPLE_SELECTOR, sel_b=_SIMPLE_SELECTOR)
def test_fuzz_selector_algebraic_properties(
    doc: KdlDocument,
    sel_a: str,
    sel_b: str,
) -> None:
    all_nodes = list(doc.iter_nodes())
    assert doc.select("*") == all_nodes

    res_a = doc.select(sel_a)
    res_b = doc.select(sel_b)

    # select_one agrees with select[0]
    first = doc.select_one(sel_a)
    assert first is (res_a[0] if res_a else None)

    # Union law: "A, B" == union(A, B) in document order, deduplicated
    union_res = doc.select(f"{sel_a}, {sel_b}")
    expected_union_ids = {id(n) for n in res_a} | {id(n) for n in res_b}
    assert union_res == [n for n in all_nodes if id(n) in expected_union_ids]

    # Complement law: ":not(A)" == all_nodes \ A
    not_a = doc.select(f":not({sel_a})")
    a_ids = {id(n) for n in res_a}
    assert not_a == [n for n in all_nodes if id(n) not in a_ids]

    # Double negation: ":not(:not(A))" == A
    assert doc.select(f":not(:not({sel_a}))") == res_a

    # Single-node matches() agrees with document select()
    for node in all_nodes:
        assert node.matches(sel_a) == (id(node) in a_ids)


@given(
    name=st.text(
        st.sampled_from(list('abc><+~,[]:()"\'\\ \t-_0123')),
        min_size=1,
        max_size=12,
    ),
)
def test_fuzz_selector_quoted_identifier_disambiguation(name: str) -> None:
    doc = _wire_tree(KdlDocument(nodes=[KdlNode(name=name)]))
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    matched = doc.select(f'"{escaped}"')
    assert len(matched) == 1
    assert matched[0].name == name
