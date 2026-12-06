import pytest

from kdlquery import KdlDocument, KdlNode, SelectorError, parse

KDL_TEST_DOC = """\
/- kdl-version 2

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
        route "GET" "/api/health" handler="health.check" auth=#false
        route "GET" "/static/*" handler="static.serve" auth=#false
    }

    plugins {
        plugin "auth" enabled=#true {
            (jwt)secret "hs256" key=(regex)"hs(256|512)"
            expires (i32)3600
        }
        plugin "cache" enabled=#true {
            backend "redis" host="cache.local" port=(u16)6379
        }
        plugin "debug" enabled=#false
    }

    (i32)workers 4
    (i32)timeout 30
    limits max-conn=(u32)1000 max-req=(u32)500
}
"""


@pytest.fixture()
def doc() -> KdlDocument:
    return parse(KDL_TEST_DOC)


def _names(results: list[KdlNode]) -> list[str]:
    return [n.name for n in results]


def _first_args(results: list[KdlNode]) -> list[object]:
    return [n.get_arg(0) for n in results]


# ---------------------------------------------------------------------------
# Node by name and wildcard
# ---------------------------------------------------------------------------


class TestNodeSelector:
    def test_app(self, doc: KdlDocument) -> None:
        r = doc.select("app")
        assert _names(r) == ["app"]

    def test_server(self, doc: KdlDocument) -> None:
        r = doc.select("server")
        assert _first_args(r) == ["primary", "replica"]

    def test_wildcard_root(self, doc: KdlDocument) -> None:
        r = doc.select("*:root")
        assert _names(r) == ["app"]


# ---------------------------------------------------------------------------
# Type annotation on node
# ---------------------------------------------------------------------------


class TestTypeAnnotation:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("(network)", ["server", "server"]),
            ("(i32)", ["workers", "timeout"]),
            ("(i32)workers", ["workers"]),
            ("(jwt)", ["secret"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("(network)server", ["primary", "replica"]),
            ("(jwt)secret", ["hs256"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Properties — basic
# ---------------------------------------------------------------------------


class TestPropertyBasic:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("server[tls]", ["primary", "replica"]),
            ("server[tls=#true]", ["primary"]),
            ("server[tls=#false]", ["replica"]),
            ("server[port=8080]", ["primary"]),
            ("route[auth=#true]", ["GET", "POST"]),
            ('route[handler^="users"]', ["GET", "POST"]),
            ('route[handler$="check"]', ["GET"]),
            ('route[handler~="serve"]', ["GET"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("app[version]", ["app"]),
            ('app[version="1.0.0"]', ["app"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Properties — type annotation on value
# ---------------------------------------------------------------------------


class TestPropertyTypeAnnotation:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("[(u16)port]", ["backend"]),
            ("backend[(u16)port]", ["backend"]),
            ("backend[(u16)port=6379]", ["backend"]),
            ("[(u32)max-conn]", ["limits"]),
            ("limits[(u32)max-conn]", ["limits"]),
            ("limits[(u32)max-conn=1000]", ["limits"]),
            ("[(regex)key]", ["secret"]),
            ("secret[(regex)key]", ["secret"]),
            ('secret[(regex)key~="hs"]', ["secret"]),
            ("backend[(u32)port]", []),
            ("secret[(jwt)key]", []),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Arguments — basic
# ---------------------------------------------------------------------------


class TestArgumentBasic:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("server[0]", ["primary", "replica"]),
            ('server[0="primary"]', ["primary"]),
            ('server[0="replica"]', ["replica"]),
            ('route[0="GET"]', ["GET", "GET", "GET"]),
            ('route[1="/api/users"]', ["GET", "POST"]),
            ('route[1^="/api"]', ["GET", "POST", "GET"]),
            ('route[1^="/static"]', ["GET"]),
            ('route[1$="/users"]', ["GET", "POST"]),
            ('route[1~="health"]', ["GET"]),
            ('route[*="POST"]', ["POST"]),
            ("plugin[0]", ["auth", "cache", "debug"]),
            ("plugin[1]", []),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Arguments — type annotation
# ---------------------------------------------------------------------------


class TestArgumentTypeAnnotation:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("expires[(i32)0]", ["expires"]),
            ("expires[(i32)0=3600]", ["expires"]),
            ("expires[(u32)0]", []),
            ("(i32)workers[(i32)0]", []),
            ("*[(i32)0]", ["expires"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Combinators
# ---------------------------------------------------------------------------


class TestCombinators:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("app > server", ["primary", "replica"]),
            ("app > router > route", ["GET", "POST", "GET", "GET"]),
            ("app > route", []),
            ("plugins > plugin", ["auth", "cache", "debug"]),
            ("(network)server[tls=#true] > host", ["localhost", "127.0.0.1"]),
            ("(network)server[tls=#false] > host", ["replica.local"]),
            ("app server", ["primary", "replica"]),
            ("app route", ["GET", "POST", "GET", "GET"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("plugin > backend", ["backend"]),
            ("plugins plugin[enabled=#true] > backend", ["backend"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Siblings
# ---------------------------------------------------------------------------


class TestSiblings:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ('route[0="GET"] + route', ["POST", "GET"]),
            ('route[0="POST"] + route', ["GET"]),
            ('route[0="GET"][1$="/users"] ~ route', ["POST", "GET", "GET"]),
            ('plugin[0="auth"] + plugin', ["cache"]),
            ('plugin[0="auth"] ~ plugin', ["cache", "debug"]),
            ('plugin[0="debug"] + plugin', []),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Pseudo-classes
# ---------------------------------------------------------------------------


class TestPseudoClasses:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("route:first-child", ["GET"]),
            ("route:last-child", ["GET"]),
            ("route:nth-child(2)", ["POST"]),
            ("route:nth-child(2n)", ["POST", "GET"]),
            ("route:nth-child(2n+1)", ["GET", "GET"]),
            ("plugin:only-child", []),
            ("host:only-child", ["replica.local"]),
            ('plugin[0="debug"]:last-child', ["debug"]),
            ('plugin[0="debug"]:empty', ["debug"]),
            ("server:first-child", ["primary"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("backend:empty", ["backend"]),
            ("expires:empty", ["expires"]),
            ("(i32):last-child", ["timeout"]),
            ("app:root", ["app"]),
            ("server:root", []),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Combined — regressions
# ---------------------------------------------------------------------------


class TestCombined:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("(network)server[tls=#true] host", ["localhost", "127.0.0.1"]),
            ('route[auth=#false][0="GET"]', ["GET", "GET"]),
            ("(jwt)secret[(regex)key]", ["hs256"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("app > *[(u32)max-conn]", ["limits"]),
            ("*[(i32)0]:empty", ["expires"]),
            ("plugins plugin[(u16)port]", []),
            ("app backend[(u16)port]", ["backend"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# :not()
# ---------------------------------------------------------------------------


class TestNot:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("server:not([tls])", []),
            ("server:not([port=8080])", ["replica"]),
            ("route:not([auth=#true])", ["GET", "GET"]),
            ("plugin:not(:empty)", ["auth", "cache"]),
            ("*:not(app):root", []),
            ('route:not([0="GET"])', ["POST"]),
            ("plugin:not(:empty, [enabled=#false])", ["auth", "cache"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected

    def test_node_not_type_annotation(self, doc: KdlDocument) -> None:
        r = doc.select("*:not((i32))")
        names = _names(r)
        assert "workers" not in names
        # The (i32)timeout at app level is excluded, but timeout nodes under servers are included
        assert names.count("timeout") == 2  # the two non-typed timeouts under servers

    def test_not_comma_two_names(self, doc: KdlDocument) -> None:
        r = doc.select("app > *:not(server, router)")
        names = _names(r)
        assert "server" not in names
        assert "router" not in names


# ---------------------------------------------------------------------------
# :has()
# ---------------------------------------------------------------------------


class TestHas:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("plugin:has(backend)", ["cache"]),
            ("server:has(host)", ["primary", "replica"]),
            ("plugin:has(> secret)", ["auth"]),
            ("plugin:has(> secret[(regex)key])", ["auth"]),
            ("server:not(:has(host))", []),
            ("server:has(host, timeout)", ["primary", "replica"]),
            ("plugin:has(> secret, backend)", ["auth", "cache"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("app:has(> router)", ["app"]),
            ("app:has(backend)", ["app"]),
            ("router:has(> route[auth=#true])", ["router"]),
            ("app:has(> server, > router)", ["app"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# Comma (union)
# ---------------------------------------------------------------------------


class TestComma:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("app, router", ["app", "router"]),
            ("host, backend, expires", ["host", "host", "host", "expires", "backend"]),
            ('app, route[0="POST"]', ["app", "route"]),
            ("app > server, app > router", ["server", "server", "router"]),
            ("*:root, backend:empty", ["app", "backend"]),
        ],
    )
    def test_select_names(
        self, doc: KdlDocument, selector: str, expected: list[str]
    ) -> None:
        assert _names(doc.select(selector)) == expected

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("server, server", ["primary", "replica"]),
            ("server, (network)server", ["primary", "replica"]),
            ("plugin:not(:empty), plugin:has(> secret)", ["auth", "cache"]),
        ],
    )
    def test_select_first_args(
        self, doc: KdlDocument, selector: str, expected: list[object]
    ) -> None:
        assert _first_args(doc.select(selector)) == expected


# ---------------------------------------------------------------------------
# select_one
# ---------------------------------------------------------------------------


class TestSelectOne:
    @pytest.mark.parametrize(
        ("selector", "expected_arg"),
        [
            ("server", "primary"),
            ("server[tls=#true]", "primary"),
            ("app > server > host", "localhost"),
        ],
    )
    def test_select_one_first_arg(
        self, doc: KdlDocument, selector: str, expected_arg: object
    ) -> None:
        node = doc.select_one(selector)
        assert node is not None
        assert node.get_arg(0) == expected_arg

    @pytest.mark.parametrize(
        ("selector", "expected_name"),
        [
            ("*:root", "app"),
            # host "localhost" comes before backend "redis" in document order
            ("backend, host", "host"),
        ],
    )
    def test_select_one_name(
        self, doc: KdlDocument, selector: str, expected_name: str
    ) -> None:
        node = doc.select_one(selector)
        assert node is not None
        assert node.name == expected_name

    @pytest.mark.parametrize("selector", ["nonexistent", "nonexist1, nonexist2"])
    def test_returns_none(self, doc: KdlDocument, selector: str) -> None:
        assert doc.select_one(selector) is None


# ---------------------------------------------------------------------------
# KdlNode.select / KdlNode.select_one
# ---------------------------------------------------------------------------


class TestKdlNodeSelect:
    @pytest.mark.parametrize(
        ("scope_selector", "selector", "expected"),
        [
            ("app", "server", ["primary", "replica"]),
            ("app", "host", ["localhost", "127.0.0.1", "replica.local"]),
            ("app", "server > host", ["localhost", "127.0.0.1", "replica.local"]),
            ("app", "router > route", ["GET", "POST", "GET", "GET"]),
            ("app", "(network)server", ["primary", "replica"]),
            ("app", "server[tls=#true]", ["primary"]),
            ("app", 'route[0="POST"]', ["POST"]),
            ("router", "route:first-child", ["GET"]),
            ("router", "route:last-child", ["GET"]),
            ("router", "route:nth-child(2)", ["POST"]),
            ('plugin[0="debug"]', "*:empty", []),
            ('server[0="replica"]', "host:only-child", ["replica.local"]),
            ("plugins", "plugin:has(> backend)", ["cache"]),
            ("router", "route:not([auth=#true])", ["GET", "GET"]),
            ("router", 'route[0="GET"] + route', ["POST", "GET"]),
            ("router", 'route[0="POST"] ~ route', ["GET", "GET"]),
            ("app", "*:root", []),
            ('plugin[0="debug"]', "*", []),
        ],
    )
    def test_select_first_args(
        self,
        doc: KdlDocument,
        scope_selector: str,
        selector: str,
        expected: list[object],
    ) -> None:
        scope = doc.select_one(scope_selector)
        assert scope is not None
        assert _first_args(scope.select(selector)) == expected

    def test_wildcard_all_descendants(self, doc: KdlDocument) -> None:
        app = doc.select_one("app")
        assert app is not None
        r = app.select("*")
        assert app not in r
        assert len(r) > 0

    def test_comma(self, doc: KdlDocument) -> None:
        app = doc.select_one("app")
        assert app is not None
        r = app.select("host, backend")
        assert _names(r) == ["host", "host", "host", "backend"]

    def test_select_one(self, doc: KdlDocument) -> None:
        app = doc.select_one("app")
        assert app is not None
        node = app.select_one("server")
        assert node is not None
        assert node.get_arg(0) == "primary"

    def test_select_one_none(self, doc: KdlDocument) -> None:
        debug = doc.select_one('plugin[0="debug"]')
        assert debug is not None
        assert debug.select_one("anything") is None

    def test_scoped_to_subtree(self, doc: KdlDocument) -> None:
        server = doc.select_one('server[0="primary"]')
        assert server is not None
        r = server.select("host")
        assert _first_args(r) == ["localhost", "127.0.0.1"]
        # Should not find hosts from other server
        assert "replica.local" not in _first_args(r)


# ---------------------------------------------------------------------------
# Quoted node selectors and descendant combinators (Ticket 01)
# ---------------------------------------------------------------------------

KDL_QUOTED_SELECTORS_DOC = """\
/- kdl-version 2

"service:web" "frontend" {
    "a>b" "ok" status="ok" {
        "child>item" "v1" {
            "deep+node" "leaf1"
        }
        "child_plain" "v2"
    }
    "c+d" "pending" status="pending" {
        "sub" "v3"
    }
    "x~y" "ok" status="ok"
    "a,b" "special" status="special"
    "a<b" "angle" status="angle"
    "spaced name" "val"
    "has'single" "single_quote"
    "has\\"double" "double_quote"
}

"service:api" "backend" {
    "c+d" "api_cd" status="api_cd"
    "isolated" "none"
}

"top>a" "sibling1"
"top+b" "sibling2"
"top~c" "sibling3"
"""


@pytest.fixture()
def qdoc() -> KdlDocument:
    return parse(KDL_QUOTED_SELECTORS_DOC)


class TestQuotedNodeSelectors:
    def test_double_and_single_quotes_exact_match(self, qdoc: KdlDocument) -> None:
        # Both "name" and 'name' match nodes with exact name
        r_double = qdoc.select('"service:web"')
        r_single = qdoc.select("'service:web'")
        assert _first_args(r_double) == ["frontend"]
        assert _first_args(r_single) == ["frontend"]

        r_double_api = qdoc.select('"service:api"')
        r_single_api = qdoc.select("'service:api'")
        assert _first_args(r_double_api) == ["backend"]
        assert _first_args(r_single_api) == ["backend"]

    def test_quoted_simple_node_name(self, doc: KdlDocument) -> None:
        # Standard unquoted identifiers also match when quoted
        assert _names(doc.select('"app"')) == ["app"]
        assert _names(doc.select("'app'")) == ["app"]
        assert _first_args(doc.select('"server"')) == ["primary", "replica"]
        assert _first_args(doc.select("'server'")) == ["primary", "replica"]

    def test_special_characters_in_node_names(self, qdoc: KdlDocument) -> None:
        # Combinator and list characters in node names don't trigger combinators
        assert _first_args(qdoc.select('"a>b"')) == ["ok"]
        assert _first_args(qdoc.select("'a>b'")) == ["ok"]
        assert _first_args(qdoc.select('"c+d"')) == ["pending", "api_cd"]
        assert _first_args(qdoc.select("'c+d'")) == ["pending", "api_cd"]
        assert _first_args(qdoc.select('"x~y"')) == ["ok"]
        assert _first_args(qdoc.select("'x~y'")) == ["ok"]
        assert _first_args(qdoc.select('"a,b"')) == ["special"]
        assert _first_args(qdoc.select("'a,b'")) == ["special"]
        assert _first_args(qdoc.select('"a<b"')) == ["angle"]
        assert _first_args(qdoc.select("'a<b'")) == ["angle"]
        assert _first_args(qdoc.select('"spaced name"')) == ["val"]
        assert _first_args(qdoc.select("'spaced name'")) == ["val"]

    def test_nested_quotes_in_node_names(self, qdoc: KdlDocument) -> None:
        assert _first_args(qdoc.select('"has\'single"')) == ["single_quote"]
        assert _first_args(qdoc.select("'has\"double'")) == ["double_quote"]

    def test_combinator_and_selector_list_with_quotes(self, qdoc: KdlDocument) -> None:
        # Direct child > with quotes, with and without whitespace
        assert _first_args(qdoc.select('"service:web" > "a>b"')) == ["ok"]
        assert _first_args(qdoc.select('"service:web">"a>b"')) == ["ok"]
        assert _first_args(qdoc.select('"a>b" + "c+d"')) == ["pending"]
        assert _first_args(qdoc.select('"a>b" ~ "x~y"')) == ["ok"]
        # Comma list with string-wrapped node selectors
        r1 = qdoc.select('"a>b", "x~y"')
        assert _first_args(r1) == ["ok", "ok"]
        # Comma INSIDE quoted node name matches exact node, not list
        r2 = qdoc.select('"a,b"')
        assert _names(r2) == ["a,b"]
        assert _first_args(r2) == ["special"]

    def test_pseudo_classes_with_quotes(self, qdoc: KdlDocument) -> None:
        assert _first_args(qdoc.select('"service:web":not("service:api")')) == [
            "frontend"
        ]
        assert qdoc.select('"service:api":not("service:api")') == []
        assert _first_args(qdoc.select('"service:web":has("child>item")')) == [
            "frontend"
        ]
        assert _first_args(qdoc.select('"service:web":has(> "a>b")')) == ["frontend"]
        assert qdoc.select('"service:web":has(> "child>item")') == []

    def test_public_api_with_quotes(self, qdoc: KdlDocument) -> None:
        node = qdoc.select_one('"service:web"')
        assert node is not None
        assert node.name == "service:web"
        assert qdoc.select_one('"nonexistent"') is None

        assert node.matches('"service:web"') is True
        assert node.matches("'service:web'") is True
        assert node.matches('"service:api"') is False
        assert _first_args(node.select('"a>b"')) == ["ok"]
        assert node.select_one('"child>item"') is not None

    @pytest.mark.parametrize(
        "pattern",
        ['"unterminated', "'unterminated", '"escaped\\"', "'escaped\\'"],
    )
    def test_unterminated_quotes_raise_selector_error(
        self, qdoc: KdlDocument, pattern: str
    ) -> None:
        with pytest.raises(SelectorError, match="Unterminated string"):
            qdoc.select(pattern)


# ---------------------------------------------------------------------------
# Backslash-escaped identifiers (Ticket 02)
# ---------------------------------------------------------------------------
# Backslash-escaped identifiers (Ticket 02)
# ---------------------------------------------------------------------------

KDL_ESCAPED_DOC = r"""/- kdl-version 2

"a>b" 10 key="val1" {
    "c+d" 20 {
        "nested:item" 21
    }
    "e~f" 30
    "g,h" 40
}

">foo" 50
"+bar" 60
"~baz" 70
",qux" 80
"ns:service" 90 active=#true {
    "leaf" 91
}
"complex>a+b~c,d:e" 100
"has\\backslash" 110
"has\"quote" 120
"end>" 130
"hello world" 140
"""


@pytest.fixture()
def escaped_doc() -> KdlDocument:
    return parse(KDL_ESCAPED_DOC)


class TestEscapedIdentifiers:
    @pytest.mark.parametrize(
        "pattern,expected_name,expected_first_arg",
        [
            (r"a\>b", "a>b", 10),
            (r"\>foo", ">foo", 50),
            (r"end\>", "end>", 130),
            (r"c\+d", "c+d", 20),
            (r"\+bar", "+bar", 60),
            (r"e\~f", "e~f", 30),
            (r"\~baz", "~baz", 70),
            (r"g\,h", "g,h", 40),
            (r"\,qux", ",qux", 80),
            (r"ns\:service", "ns:service", 90),
            (r"complex\>a\+b\~c\,d\:e", "complex>a+b~c,d:e", 100),
            (r"has\\backslash", r"has\backslash", 110),
            (r"has\"quote", 'has"quote', 120),
            (r"hello\ world", "hello world", 140),
        ],
    )
    def test_escaped_identifiers(
        self,
        escaped_doc: KdlDocument,
        pattern: str,
        expected_name: str,
        expected_first_arg: object,
    ) -> None:
        r = escaped_doc.select(pattern)
        assert _names(r) == [expected_name]
        assert _first_args(r) == [expected_first_arg]

    def test_escaped_with_attribute_filter(self, escaped_doc: KdlDocument) -> None:
        r = escaped_doc.select(r'a\>b[key="val1"]')
        assert _names(r) == ["a>b"]
        r2 = escaped_doc.select(r"a\>b[0=10]")
        assert _names(r2) == ["a>b"]

    def test_escaped_in_combinators_and_pseudos(self, escaped_doc: KdlDocument) -> None:
        # Child with and without whitespace
        assert _first_args(escaped_doc.select(r"a\>b > c\+d")) == [20]
        assert _first_args(escaped_doc.select(r"a\>b>c\+d")) == [20]
        # Siblings with and without whitespace
        assert _first_args(escaped_doc.select(r"c\+d + e\~f")) == [30]
        assert _first_args(escaped_doc.select(r"c\+d+e\~f")) == [30]
        assert _first_args(escaped_doc.select(r"c\+d ~ g\,h")) == [40]
        # Pseudo classes
        assert _names(escaped_doc.select(r"a\>b > *:not(c\+d)")) == ["e~f", "g,h"]
        assert _names(escaped_doc.select(r"a\>b:has(> c\+d)")) == ["a>b"]
        # Comma union
        assert _names(escaped_doc.select(r"a\>b, \>foo")) == ["a>b", ">foo"]
        assert _names(escaped_doc.select(r"g\,h, a\>b")) == ["a>b", "g,h"]

    def test_public_api_with_escapes(self, escaped_doc: KdlDocument) -> None:
        node = escaped_doc.select_one(r"a\>b")
        assert node is not None
        assert node.name == "a>b"
        assert node.matches(r"a\>b") is True
        assert node.matches(r"\>foo") is False
        assert _names(node.select(r"c\+d")) == ["c+d"]
        assert node.select_one(r"nested\:item") is not None

    @pytest.mark.parametrize("pattern", ["foo\\", "\\"])
    def test_unterminated_escape(self, escaped_doc: KdlDocument, pattern: str) -> None:
        with pytest.raises(SelectorError, match="Unterminated escape sequence"):
            escaped_doc.select(pattern)


# ---------------------------------------------------------------------------
# Disambiguated type annotations (Ticket 03)
# ---------------------------------------------------------------------------

KDL_TYPED_DOC = r"""/- kdl-version 2

("my/custom:type")service "srv_quoted" port=("u:16")8080 active=#true {
    ("child/nested:type")worker "w1"
    (nested:type2)worker "w2"
}

(custom:v1)service "srv_unquoted" port=(u:16)8081 active=#false {
    ("child/nested:type")worker "w3"
}

("ns:type")app "app1" ("u:16")100 (custom:v1)200 {
    (custom:v1)setting "s1"
}

("a>b")node_gt "gt_node"
("a+b")node_plus "plus_node"
("a~b")node_tilde "tilde_node"
("a,b")node_comma "comma_node"
("spaced type")node_space "space_node"

untyped_node "no_type" port=8082
"""


@pytest.fixture()
def typed_doc() -> KdlDocument:
    return parse(KDL_TYPED_DOC)


class TestDisambiguatedTypeAnnotations:
    def test_quoted_type_on_node(self, typed_doc: KdlDocument) -> None:
        assert _first_args(typed_doc.select('("my/custom:type")service')) == [
            "srv_quoted"
        ]
        assert _first_args(typed_doc.select("('my/custom:type')service")) == [
            "srv_quoted"
        ]
        assert _first_args(typed_doc.select('("my/custom:type")')) == ["srv_quoted"]
        assert _first_args(typed_doc.select('("my/custom:type")*')) == ["srv_quoted"]
        assert _first_args(typed_doc.select('("custom:v1")service')) == ["srv_unquoted"]
        assert _first_args(typed_doc.select("('custom:v1')service")) == ["srv_unquoted"]

    def test_escaped_type_on_node(self, typed_doc: KdlDocument) -> None:
        assert _first_args(typed_doc.select(r"(my\/custom\:type)service")) == [
            "srv_quoted"
        ]
        assert _first_args(typed_doc.select(r"(my\/custom\:type)")) == ["srv_quoted"]
        assert _first_args(typed_doc.select(r"(my\/custom\:type)*")) == ["srv_quoted"]
        assert _first_args(typed_doc.select(r"(custom\:v1)service")) == ["srv_unquoted"]

    def test_special_characters_in_type(self, typed_doc: KdlDocument) -> None:
        assert _first_args(typed_doc.select('("a>b")node_gt')) == ["gt_node"]
        assert _first_args(typed_doc.select('("a+b")node_plus')) == ["plus_node"]
        assert _first_args(typed_doc.select('("a~b")node_tilde')) == ["tilde_node"]
        assert _first_args(typed_doc.select('("a,b")node_comma')) == ["comma_node"]
        assert _first_args(typed_doc.select('("spaced type")node_space')) == [
            "space_node"
        ]
        assert _first_args(typed_doc.select(r"(a\>b)node_gt")) == ["gt_node"]
        assert _first_args(typed_doc.select(r"(spaced\ type)node_space")) == [
            "space_node"
        ]

    def test_property_type_filters(self, typed_doc: KdlDocument) -> None:
        # Double quoted, single quoted, and escaped in property filter
        assert _first_args(typed_doc.select('service[("u:16")port=8080]')) == [
            "srv_quoted"
        ]
        assert _first_args(typed_doc.select("service[('u:16')port=8080]")) == [
            "srv_quoted"
        ]
        assert _first_args(typed_doc.select(r"service[(u\:16)port=8080]")) == [
            "srv_quoted"
        ]
        assert _first_args(typed_doc.select('service[("u:16")port]')) == [
            "srv_quoted",
            "srv_unquoted",
        ]
        assert typed_doc.select('service[("i32")port]') == []
        assert typed_doc.select('untyped_node[("u:16")port]') == []

    def test_argument_type_filters(self, typed_doc: KdlDocument) -> None:
        assert _first_args(typed_doc.select('app[("u:16")1=100]')) == ["app1"]
        assert _first_args(typed_doc.select("app[('u:16')1=100]")) == ["app1"]
        assert _first_args(typed_doc.select(r"app[(u\:16)1=100]")) == ["app1"]
        assert _first_args(typed_doc.select('app[("custom:v1")2=200]')) == ["app1"]
        assert _first_args(typed_doc.select('app[("u:16")1]')) == ["app1"]
        assert typed_doc.select('app[("i32")1=100]') == []

    def test_combinator_and_pseudos_with_types(self, typed_doc: KdlDocument) -> None:
        assert _first_args(
            typed_doc.select('("my/custom:type")service > ("child/nested:type")worker')
        ) == ["w1"]
        assert _first_args(
            typed_doc.select(
                '("my/custom:type")service:has(("child/nested:type")worker)'
            )
        ) == ["srv_quoted"]
        assert _first_args(
            typed_doc.select('("my/custom:type")service:not(("custom:v1")service)')
        ) == ["srv_quoted"]

    def test_synthetic_node_matching(self) -> None:
        # Node created with unparenthesized type annotation
        n1 = KdlNode.create("item", type_annotation="my/type")
        assert n1.matches('("my/type")item') is True
        assert n1.matches(r"(my\/type)item") is True
        assert n1.matches("('my/type')item") is True
        assert n1.matches('("other/type")item') is False

        # Node created with parenthesized type annotation
        n2 = KdlNode.create("item", type_annotation="(my/type)")
        assert n2.matches('("my/type")item') is True
        assert n2.matches(r"(my\/type)item") is True
        assert n2.matches("('my/type')item") is True

        # Node created with quoted parenthesized type annotation
        n3 = KdlNode.create("item", type_annotation='("my/type")')
        assert n3.matches('("my/type")item') is True
        assert n3.matches(r"(my\/type)item") is True


class TestDisambiguatedTypeAnnotationsErrors:
    @pytest.mark.parametrize(
        "pattern",
        [
            '("unterminated)node',
            "('unterminated)node",
            'node[("unterminated)port=8080]',
        ],
    )
    def test_unterminated_string_in_type_annotation(
        self, typed_doc: KdlDocument, pattern: str
    ) -> None:
        with pytest.raises(SelectorError, match="Unterminated string"):
            typed_doc.select(pattern)

    @pytest.mark.parametrize("pattern", ["(foo\\", "node[(foo\\"])
    def test_unterminated_escape_in_type_annotation(
        self, typed_doc: KdlDocument, pattern: str
    ) -> None:
        with pytest.raises(SelectorError, match="Unterminated escape sequence"):
            typed_doc.select(pattern)

    def test_escaped_closing_paren_in_type_annotation_missing_rparen(
        self, typed_doc: KdlDocument
    ) -> None:
        with pytest.raises(SelectorError, match="Expected RPAREN"):
            typed_doc.select(r"(unterminated\)node")

    @pytest.mark.parametrize(
        "pattern", ["()node", "node[()port=8080]", "(=)node", "(>)node"]
    )
    def test_invalid_type_annotation_raises_selector_error(
        self, typed_doc: KdlDocument, pattern: str
    ) -> None:
        with pytest.raises(
            SelectorError, match="Expected type annotation identifier or string"
        ):
            typed_doc.select(pattern)

    def test_missing_rparen_raises_selector_error(self, typed_doc: KdlDocument) -> None:
        with pytest.raises(SelectorError, match="Expected RPAREN"):
            typed_doc.select('("my/type"node')


# ---------------------------------------------------------------------------
# Disambiguated property filter keys and positional argument differentiation (Ticket 04)
# ---------------------------------------------------------------------------

KDL_ATTR_KEYS_DOC = r"""/- kdl-version 2

service "my-app" "backend" "0"="prop_zero" "1"="prop_one" "app.name"="api-gateway" "foo:bar"="baz" "a>b"="gt_val" "c+d"="plus_val" "x~y"="tilde_val" "a,b"="comma_val" "nested[key]"="bracket_val" "spaced key"="space_val" "has'single"="single_quote_val" "has\"double"="double_quote_val" port=(u16)8080 {
    route "/users" "GET" "api.version"="v1" auth=#true "0"="route_zero"
    route "/items" "POST" "api.version"="v2" auth=#false "0"="item_zero"
    config "db.host"="localhost" "foo.bar"="cfg_val"
}

service "secondary" "frontend" "0"="sec_zero" "app.name"="web-client" "foo:bar"="qux" {
    route "/dashboard" "GET" "api.version"="v1" auth=#true
}

worker "worker-1" "active" 100 "0"="w0" "1"="w1" "2"="w2"
"""


@pytest.fixture()
def attr_doc() -> KdlDocument:
    return parse(KDL_ATTR_KEYS_DOC)


class TestDisambiguatedAttributeKeys:
    def test_quoted_property_keys(self, attr_doc: KdlDocument) -> None:
        assert _first_args(attr_doc.select('service["app.name"="api-gateway"]')) == [
            "my-app"
        ]
        assert _first_args(attr_doc.select("service['app.name'='api-gateway']")) == [
            "my-app"
        ]
        assert _first_args(attr_doc.select("service['app.name'=\"api-gateway\"]")) == [
            "my-app"
        ]
        assert _first_args(attr_doc.select("service[\"app.name\"='api-gateway']")) == [
            "my-app"
        ]
        # Special characters in quoted keys
        assert _first_args(attr_doc.select('service["foo:bar"="baz"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["a>b"="gt_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["c+d"="plus_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["x~y"="tilde_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["a,b"="comma_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["nested[key]"="bracket_val"]')) == [
            "my-app"
        ]
        assert _first_args(attr_doc.select('service["spaced key"="space_val"]')) == [
            "my-app"
        ]
        assert _first_args(
            attr_doc.select('service["has\'single"="single_quote_val"]')
        ) == ["my-app"]
        assert _first_args(
            attr_doc.select("service['has\"double'='double_quote_val']")
        ) == ["my-app"]
        # Operators and existence
        assert _first_args(attr_doc.select('service["app.name"^="api"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["app.name"$="client"]')) == [
            "secondary"
        ]
        assert _first_args(attr_doc.select('service["app.name"~="gate"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service["app.name"]')) == [
            "my-app",
            "secondary",
        ]
        assert _first_args(attr_doc.select('service["nonexistent"]')) == []

    def test_escaped_property_keys(self, attr_doc: KdlDocument) -> None:
        assert _first_args(attr_doc.select(r'service[app\.name="api-gateway"]')) == [
            "my-app"
        ]
        assert _first_args(attr_doc.select(r'service[foo\:bar="baz"]')) == ["my-app"]
        assert _first_args(attr_doc.select(r'service[a\>b="gt_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select(r'service[c\+d="plus_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select(r'service[x\~y="tilde_val"]')) == ["my-app"]
        assert _first_args(attr_doc.select(r'service[a\,b="comma_val"]')) == ["my-app"]
        assert _first_args(
            attr_doc.select(r'service[nested\[key\]="bracket_val"]')
        ) == ["my-app"]
        assert _first_args(attr_doc.select(r'service[spaced\ key="space_val"]')) == [
            "my-app"
        ]
        assert _first_args(attr_doc.select(r'service[\0="prop_zero"]')) == ["my-app"]
        # Operators and existence
        assert _first_args(attr_doc.select(r'service[app\.name^="api"]')) == ["my-app"]
        assert _first_args(attr_doc.select(r"service[app\.name]")) == [
            "my-app",
            "secondary",
        ]

    def test_combinator_and_pseudos_with_disambiguated_keys(
        self, attr_doc: KdlDocument
    ) -> None:
        r1 = attr_doc.select(
            'service["app.name"="api-gateway"] > route["api.version"="v1"]'
        )
        assert [n.get_arg(0) for n in r1] == ["/users"]
        r2 = attr_doc.select(r'service:not([foo\:bar="qux"])')
        assert _first_args(r2) == ["my-app"]
        r3 = attr_doc.select('service:has(> route["api.version"="v2"])')
        assert _first_args(r3) == ["my-app"]

    def test_kdl_node_matches_with_disambiguated_keys(
        self, attr_doc: KdlDocument
    ) -> None:
        srv = attr_doc.select_one('service[0="my-app"]')
        assert srv is not None
        assert srv.matches('service[0="my-app"]') is True
        assert srv.matches('service[0="prop_zero"]') is False
        assert srv.matches('service["0"="prop_zero"]') is True
        assert srv.matches('service["0"="my-app"]') is False
        assert srv.matches('service["app.name"="api-gateway"]') is True
        assert srv.matches(r'service[app\.name="api-gateway"]') is True


class TestPositionalArgumentVsNumericPropertyKey:
    def test_unquoted_number_matches_positional_arg_0(
        self, attr_doc: KdlDocument
    ) -> None:
        assert _first_args(attr_doc.select('service[0="my-app"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service[0="secondary"]')) == ["secondary"]
        assert _first_args(attr_doc.select('service[0="prop_zero"]')) == []

    def test_quoted_number_matches_property_with_string_key(
        self, attr_doc: KdlDocument
    ) -> None:
        assert _first_args(attr_doc.select('service["0"="prop_zero"]')) == ["my-app"]
        assert _first_args(attr_doc.select("service['0'='prop_zero']")) == ["my-app"]
        assert _first_args(attr_doc.select('service["0"="sec_zero"]')) == ["secondary"]
        assert _first_args(attr_doc.select('service["0"="my-app"]')) == []
        assert _first_args(attr_doc.select("service['0'='my-app']")) == []

    def test_unquoted_vs_quoted_number_at_index_1(self, attr_doc: KdlDocument) -> None:
        assert _first_args(attr_doc.select('service[1="backend"]')) == ["my-app"]
        assert _first_args(attr_doc.select('service[1="frontend"]')) == ["secondary"]
        assert _first_args(attr_doc.select('service["1"="prop_one"]')) == ["my-app"]
        assert _first_args(attr_doc.select("service['1'='prop_one']")) == ["my-app"]
        assert _first_args(attr_doc.select('service[1="prop_one"]')) == []
        assert _first_args(attr_doc.select('service["1"="backend"]')) == []

    def test_existence_unquoted_vs_quoted_number(self, attr_doc: KdlDocument) -> None:
        # worker has args: "worker-1" (0), "active" (1), 100 (2)
        # worker has props: "0"="w0", "1"="w1", "2"="w2"
        assert len(attr_doc.select("worker[0]")) == 1
        assert len(attr_doc.select("worker[1]")) == 1
        assert len(attr_doc.select("worker[2]")) == 1
        assert len(attr_doc.select("worker[3]")) == 0

        assert len(attr_doc.select('worker["0"]')) == 1
        assert len(attr_doc.select("worker['0']")) == 1
        assert len(attr_doc.select('worker["1"]')) == 1
        assert len(attr_doc.select('worker["2"]')) == 1
        assert len(attr_doc.select('worker["3"]')) == 0

    def test_operators_on_numeric_keys(self, attr_doc: KdlDocument) -> None:
        assert len(attr_doc.select('worker["0"^="w"]')) == 1
        assert len(attr_doc.select('worker["0"$="0"]')) == 1
        assert len(attr_doc.select('worker["0"~="w"]')) == 1
        assert len(attr_doc.select('worker[1^="act"]')) == 1
        assert len(attr_doc.select('worker[1$="ive"]')) == 1
        assert len(attr_doc.select('worker[1~="cti"]')) == 1


class TestDisambiguatedAttributeKeysErrors:
    @pytest.mark.parametrize(
        "pattern", ['service["unterminated]', "service['unterminated]"]
    )
    def test_unterminated_quote_key(self, attr_doc: KdlDocument, pattern: str) -> None:
        with pytest.raises(SelectorError, match="Unterminated string"):
            attr_doc.select(pattern)

    def test_unterminated_escape_in_key(self, attr_doc: KdlDocument) -> None:
        with pytest.raises(SelectorError, match="Unterminated escape sequence"):
            attr_doc.select("service[app\\")

    def test_float_positional_index(self, attr_doc: KdlDocument) -> None:
        with pytest.raises(SelectorError, match="Expected integer index"):
            attr_doc.select('service[1.5="val"]')

    def test_invalid_token_as_key(self, attr_doc: KdlDocument) -> None:
        with pytest.raises(SelectorError, match="Expected key name or index"):
            attr_doc.select('service[#true="val"]')


# ---------------------------------------------------------------------------
# :has() complex selectors, boundary enforcement & leading sibling combinators
# ---------------------------------------------------------------------------


class TestHasComplexAndSiblings:
    def test_has_leading_child_chain(self, doc: KdlDocument) -> None:
        assert _names(doc.select("app:has(> router > route)")) == ["app"]
        assert _names(doc.select('app:has(> router > route[0="POST"])')) == ["app"]
        assert doc.select("app:has(> router > nonexistent)") == []
        assert doc.select("app:has(> server > route)") == []

    def test_has_descendant_complex_chain(self, doc: KdlDocument) -> None:
        assert _names(doc.select("app:has(server > host)")) == ["app"]
        assert _names(doc.select("app:has(plugin > backend)")) == ["app"]
        assert _names(doc.select('plugins:has(plugin[0="cache"] > backend)')) == [
            "plugins"
        ]
        assert doc.select('plugins:has(plugin[0="auth"] > backend)') == []

    def test_has_subtree_boundary_excludes_self_and_ancestors(
        self, doc: KdlDocument
    ) -> None:
        # server itself is the candidate node, so 'server' in 'server > host'
        # must NOT match the candidate node itself.
        assert doc.select("server:has(server > host)") == []
        # app is an ancestor of server, so 'app > server > host' must NOT match on server.
        assert doc.select("server:has(app > server > host)") == []
        assert doc.select("router:has(app > router > route)") == []

    def test_has_nested_same_name_boundary(self) -> None:
        nested_doc = parse(
            """\
            box "outer" {
                box "inner" {
                    item "leaf"
                }
            }
            """
        )
        # Only "outer" has a descendant `box` with a child `item`.
        assert _first_args(nested_doc.select("box:has(box > item)")) == ["outer"]
        assert _first_args(nested_doc.select("box:has(> box > item)")) == ["outer"]
        # Both "outer" and "inner" have a descendant `item`.
        assert _first_args(nested_doc.select("box:has(item)")) == ["outer", "inner"]

    def test_has_internal_sibling_combinators(self, doc: KdlDocument) -> None:
        assert _names(doc.select('router:has(route[0="GET"] + route[0="POST"])')) == [
            "router"
        ]
        assert _names(doc.select('router:has(> route[0="GET"] + route[0="POST"])')) == [
            "router"
        ]
        assert doc.select('router:has(route[0="POST"] + route[0="POST"])') == []
        assert _names(
            doc.select('plugins:has(> plugin[0="auth"] ~ plugin[enabled=#false])')
        ) == ["plugins"]
        # Only primary server has two adjacent `host` children
        assert _first_args(doc.select("server:has(host + host)")) == ["primary"]
        assert _first_args(doc.select("server:has(> host + host)")) == ["primary"]
        assert _first_args(doc.select("server:has(host + timeout)")) == [
            "primary",
            "replica",
        ]

    def test_has_leading_adjacent_sibling(self, doc: KdlDocument) -> None:
        r = doc.select('route:has(+ route[0="POST"])')
        assert [(n.get_arg(0), n.get_arg(1)) for n in r] == [("GET", "/api/users")]

        r2 = doc.select("plugin:has(+ plugin[enabled=#false])")
        assert _first_args(r2) == ["cache"]

        r3 = doc.select("server:has(+ router)")
        assert _first_args(r3) == ["replica"]

    def test_has_leading_general_sibling(self, doc: KdlDocument) -> None:
        r = doc.select("plugin:has(~ plugin[enabled=#false])")
        assert _first_args(r) == ["auth", "cache"]

        r2 = doc.select('route:has(~ route[1="/static/*"])')
        assert [n.get_arg(1) for n in r2] == [
            "/api/users",
            "/api/users",
            "/api/health",
        ]

    def test_has_leading_sibling_with_complex_subselector(
        self, doc: KdlDocument
    ) -> None:
        r = doc.select('server:has(+ server[0="replica"] > host[0="replica.local"])')
        assert _first_args(r) == ["primary"]

        r2 = doc.select('server:has(~ plugins > plugin[0="cache"] > backend)')
        assert _first_args(r2) == ["primary", "replica"]

        r3 = doc.select('plugin:has(+ plugin + plugin[0="debug"])')
        assert _first_args(r3) == ["auth"]

    def test_has_on_root_siblings_and_node_matches(self, qdoc: KdlDocument) -> None:
        r_adj = qdoc.select('"top>a":has(+ "top+b")')
        assert _first_args(r_adj) == ["sibling1"]

        r_gen = qdoc.select('"top>a":has(~ "top~c")')
        assert _first_args(r_gen) == ["sibling1"]

        top_a = qdoc.select_one('"top>a"')
        assert top_a is not None
        assert top_a.matches('"top>a":has(+ "top+b")') is True
        assert top_a.matches('"top>a":has(+ "top~c")') is False
        assert top_a.matches('"top>a":has(~ "top~c")') is True


# ---------------------------------------------------------------------------
# Negative numbers & KDL 2.0 keyword literals (#null, #inf, #-inf, #nan)
# ---------------------------------------------------------------------------

KDL_LITERALS_DOC = """\
/- kdl-version 2

node "neg_int" -5 offset=-5 step=-10
node "neg_float" -0.5 delta=-0.5 ratio=-3.14
node "pos_num" 5 offset=5 delta=0.5
node "typed_neg" (f64)-0.5 offset=(i32)-5
node "null_val" #null val=#null
node "inf_val" #inf val=#inf
node "ninf_val" #-inf val=#-inf
node "nan_val" #nan val=#nan
"""


@pytest.fixture()
def lit_doc() -> KdlDocument:
    return parse(KDL_LITERALS_DOC)


class TestLiteralsAndSignedNumbers:
    def test_negative_int_property_and_arg(self, lit_doc: KdlDocument) -> None:
        assert _first_args(lit_doc.select("node[offset=-5]")) == [
            "neg_int",
            "typed_neg",
        ]
        assert _first_args(lit_doc.select("node[step=-10]")) == ["neg_int"]
        assert _first_args(lit_doc.select("node[1=-5]")) == ["neg_int"]
        assert _first_args(lit_doc.select("node[*=-5]")) == ["neg_int"]
        assert _first_args(lit_doc.select("node[(i32)offset=-5]")) == ["typed_neg"]

    def test_negative_float_property_and_arg(self, lit_doc: KdlDocument) -> None:
        assert _first_args(lit_doc.select("node[delta=-0.5]")) == ["neg_float"]
        assert _first_args(lit_doc.select("node[ratio=-3.14]")) == ["neg_float"]
        assert _first_args(lit_doc.select("node[1=-0.5]")) == ["neg_float", "typed_neg"]
        assert _first_args(lit_doc.select("node[*=-0.5]")) == ["neg_float", "typed_neg"]
        assert _first_args(lit_doc.select("node[(f64)1=-0.5]")) == ["typed_neg"]

    def test_Explicit_plus_number_property(self, lit_doc: KdlDocument) -> None:
        assert _first_args(lit_doc.select("node[offset=+5]")) == ["pos_num"]
        assert _first_args(lit_doc.select("node[delta=+0.5]")) == ["pos_num"]

    def test_null_literal(self, lit_doc: KdlDocument) -> None:
        assert _first_args(lit_doc.select("node[val=#null]")) == ["null_val"]
        assert _first_args(lit_doc.select("node[1=#null]")) == ["null_val"]
        assert _first_args(lit_doc.select("node[*=#null]")) == ["null_val"]

    def test_inf_and_neg_inf_literals(self, lit_doc: KdlDocument) -> None:
        assert _first_args(lit_doc.select("node[val=#inf]")) == ["inf_val"]
        assert _first_args(lit_doc.select("node[1=#inf]")) == ["inf_val"]
        assert _first_args(lit_doc.select("node[*=#inf]")) == ["inf_val"]

        assert _first_args(lit_doc.select("node[val=#-inf]")) == ["ninf_val"]
        assert _first_args(lit_doc.select("node[1=#-inf]")) == ["ninf_val"]
        assert _first_args(lit_doc.select("node[*=#-inf]")) == ["ninf_val"]

    def test_nan_literal(self, lit_doc: KdlDocument) -> None:
        assert _first_args(lit_doc.select("node[val=#nan]")) == ["nan_val"]
        assert _first_args(lit_doc.select("node[1=#nan]")) == ["nan_val"]
        assert _first_args(lit_doc.select("node[*=#nan]")) == ["nan_val"]

    @pytest.mark.parametrize(
        "pattern", ["node[val=#invalid]", "node[val=#nullish]", "node[val=#infinity]"]
    )
    def test_invalid_hash_keyword_raises(
        self, lit_doc: KdlDocument, pattern: str
    ) -> None:
        with pytest.raises(SelectorError):
            lit_doc.select(pattern)


# ---------------------------------------------------------------------------
# Extended :nth-child() expressions (odd, even, negative step)
# ---------------------------------------------------------------------------


class TestNthChildExtended:
    def test_nth_child_odd(self, doc: KdlDocument) -> None:
        r = doc.select("route:nth-child(odd)")
        assert [n.get_arg(1) for n in r] == ["/api/users", "/api/health"]

    def test_nth_child_even(self, doc: KdlDocument) -> None:
        r = doc.select("route:nth-child(even)")
        assert [n.get_arg(1) for n in r] == ["/api/users", "/static/*"]
        assert _first_args(r) == ["POST", "GET"]

    def test_nth_child_negative_n_plus_b(self, doc: KdlDocument) -> None:
        r3 = doc.select("route:nth-child(-n+3)")
        assert [(n.get_arg(0), n.get_arg(1)) for n in r3] == [
            ("GET", "/api/users"),
            ("POST", "/api/users"),
            ("GET", "/api/health"),
        ]

        r2 = doc.select("route:nth-child(-n+2)")
        assert [(n.get_arg(0), n.get_arg(1)) for n in r2] == [
            ("GET", "/api/users"),
            ("POST", "/api/users"),
        ]

        r1 = doc.select("route:nth-child(-n+1)")
        assert [(n.get_arg(0), n.get_arg(1)) for n in r1] == [
            ("GET", "/api/users"),
        ]

    def test_nth_child_negative_2n_plus_b(self, doc: KdlDocument) -> None:
        r_even_first4 = doc.select("route:nth-child(-2n+4)")
        assert [(n.get_arg(0), n.get_arg(1)) for n in r_even_first4] == [
            ("POST", "/api/users"),
            ("GET", "/static/*"),
        ]

        r_odd_first3 = doc.select("route:nth-child(-2n+3)")
        assert [(n.get_arg(0), n.get_arg(1)) for n in r_odd_first3] == [
            ("GET", "/api/users"),
            ("GET", "/api/health"),
        ]

    def test_nth_child_spaced_and_negative_offsets(self, doc: KdlDocument) -> None:
        assert doc.select("route:nth-child(-n + 3)") == doc.select(
            "route:nth-child(-n+3)"
        )
        assert doc.select("route:nth-child(2n-1)") == doc.select("route:nth-child(odd)")
        assert doc.select("route:nth-child(2n - 1)") == doc.select(
            "route:nth-child(odd)"
        )
        assert doc.select("route:nth-child(-n)") == []
        assert doc.select("route:nth-child(-n-1)") == []

    @pytest.mark.parametrize(
        "pattern",
        [
            "route:nth-child(foo)",
            "route:nth-child(2.5)",
            "route:nth-child(2n 1)",
        ],
    )
    def test_invalid_nth_child_raises(self, doc: KdlDocument, pattern: str) -> None:
        with pytest.raises(SelectorError):
            doc.select(pattern)


class TestSelectorErrorsAndDetachedContext:
    @pytest.mark.parametrize(
        "bad_selector",
        [
            "",
            "   ",
            "server >",
            "server > > host",
            "server +",
            "server ~",
            "server,",
            ", server",
            "server:not()",
            "server:is()",
            "server:has()",
            "server:not(host",
            "server[tls",
            "server[tls^true]",
            "server[tls$true]",
            "server[=1]",
            "server:nth-child()",
            "server:nth-child(2n+",
            "server[port=1.2.3]",
            "server[port=+abc]",
            "server[port=]",
            "server host)",
            "server:nth-child(+-1)",
            "server:nth-child(+-n)",
            "server:nth-child(n+-1)",
            "server:nth-child(n - -1)",
            "server:nth-child(n -1.5)",
        ],
    )
    def test_malformed_selectors_raise(
        self, doc: KdlDocument, bad_selector: str
    ) -> None:
        with pytest.raises(SelectorError):
            doc.select(bad_selector)

    def test_unknown_pseudo_and_nth_and_ident_value_edge_cases(
        self, doc: KdlDocument
    ) -> None:
        assert doc.select("server:unknown-pseudo") == []
        assert doc.select("server[0=primary]") == doc.select('server[0="primary"]')
        assert doc.select("route:nth-child(+2n+1)") == doc.select(
            "route:nth-child(odd)"
        )
        assert doc.select("route:nth-child(n)") == doc.select("route")
        assert doc.select("route:nth-child(n-1)") == doc.select("route")
        assert doc.select("route:nth-child(n -1)") == doc.select("route")
        assert doc.select("server:has(server + host)") == []
        assert doc.select("server:has(server ~ host)") == []

        synthetic = KdlNode.create("x", type_annotation=r'("\a")')
        assert synthetic.matches("(a)x") is True

    def test_detached_node_matches_positional_and_filter_selectors(self) -> None:
        detached = KdlNode.create(
            "item",
            type_annotation="(cfg)",
            args=["v1"],
            properties={"enabled": True},
        )
        assert detached.document is None
        assert detached.matches("item") is True
        assert detached.matches("(cfg)item[enabled=#true][0='v1']") is True
        assert detached.matches(":root") is True
        assert detached.matches(":first-child") is True
        assert detached.matches(":last-child") is True
        assert detached.matches(":only-child") is True
        assert detached.matches(":empty") is True
        assert detached.matches("other") is False
