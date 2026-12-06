# kdlquery

A pure Python [KDL 2.0](https://kdl.dev/spec) parser with a CSS3-like selector API.

`kdlquery` provides a mutable node tree with parent/sibling navigation, exact source spans (`Span` / `Position`) on every document, node, and value, and a low-level CST parser. It includes a CSS3-like selector engine for querying nodes, a Reader API for transforming documents into Python objects with source-span diagnostics, and a spec-compliant serializer for emitting KDL 2.0 text from any tree.

Designed as a foundation for building DSLs — KDL is a good fit for configuration, schemas, and structured data. The parser, source spans, and selector API together cover the common cases of parsing, validating, and linting KDL documents.

Type annotations (such as `(u16)`, `(date-time)`, `(regex)`) are preserved verbatim on nodes and values (`type_annotation`) and queryable via selectors, but KDL 2.0 [§3.8 reserved type annotations](https://kdl.dev/spec/#section-3.8) are not automatically coerced into specialized Python types (handle domain-specific conversion in a `Reader` if needed).

Parser test cases are borrowed from the [official KDL test suite](https://github.com/kdl-org/kdl/tree/main/tests/test_cases).

## Requirements

Python 3.10+, no external dependencies.

## Installation

```bash
pip install kdlquery
```

## Quick start

```python
from kdlquery import KdlNode, parse

doc = parse("""
app "my-service" version="1.0.0" {
    server "primary" port=8080 tls=#true
    server "replica" port=8081 tls=#false
}
""")

# 1. Query nodes with CSS3-like selectors
primary = doc.select_one("server[tls=#true]")
print(primary.get_arg(0), primary.get_prop("port"))  # "primary" 8080

# 2. Mutate the tree in place (back-references wired automatically)
primary.set_prop("port", 8443, type_annotation="(u16)")
doc.nodes[0].add_child(KdlNode.create("workers", args=[4]))

# 3. Serialize back to KDL 2.0 text
print(doc.to_kdl())
```

## Benchmarks

Synthetic KDL 2.0 benchmark (nested blocks, type annotations, properties, positional arguments, comments; warm median on Python 3.12.9, Windows 11 AMD64):

| Implementation | Kind | Parse ~5 KB | Parse ~100 KB | Parse ~500 KB | Serialize ~100 KB |
| :--- | :--- | ---: | ---: | ---: | ---: |
| **`kdlquery.parse`** | pure Python (KDL 2.0) | **0.54 ms** (`9.4 MB/s`) | **10.55 ms** (`9.1 MB/s`) | **52.18 ms** (`9.2 MB/s`) | **2.14 ms** (`44.9 MB/s`) |
| **`kdlquery.parser.KDL2CSTParser`** | pure Python (CST + spans) | 0.95 ms (`5.4 MB/s`) | 17.72 ms (`5.4 MB/s`) | 97.69 ms (`4.9 MB/s`) | — |
| [`kdl-py`](https://github.com/tabatkins/kdlpy) `1.5.1` (`version=2`) | pure Python (v2 + v1) | 0.72 ms (`7.0 MB/s`) | 13.66 ms (`7.0 MB/s`) | 71.02 ms (`6.7 MB/s`) | 2.34 ms (`40.9 MB/s`) |
| [`ckdl`](https://github.com/tjol/ckdl) `1.0` | C11 extension (v2 + v1) | 0.25 ms (`20.7 MB/s`) | 4.75 ms (`20.2 MB/s`) | 24.91 ms (`19.2 MB/s`) | 2.47 ms (`38.8 MB/s`) |

>[!NOTE]
> `parse()` wires `parent`/`document` back-references and lazy source spans; `KDL2CSTParser` eagerly builds spans for every raw entry. See [benchmarks/README.md](https://github.com/vypivshiy/kdlquery/blob/master/benchmarks/README.md) for full workloads (Unicode, multiline/raw strings, deep nesting, slashdash, fail syntax, cold start) or run `benchmarks/compare.py`.

## Choosing the right API

`kdlquery` exposes three layers depending on your task:

| Your goal                                           | Entry point & key types                                 | What it gives you                                                                                                            |
| :-------------------------------------------------- | :------------------------------------------------------ | :--------------------------------------------------------------------------------------------------------------------------- |
| **Query, lint, or edit a KDL tree in place**        | `parse(src)` → `KdlDocument`, `KdlNode`                 | Mutable node tree with CSS3 selectors (`select`), DOM-like navigation (`parent`, `closest`), and `to_kdl()` serialization.   |
| **Validate a DSL/config and build domain objects**  | `parse_into(src, Reader)` → `(T, list[ReadDiagnostic])` | Structured tree walk (`WalkContext`) that collects multiple source-span errors/warnings without aborting on the first issue. |
| **Inspect raw syntax entries and exact spans**      | `kdlquery.parser.KDL2CSTParser().parse(src)` → `CSTDocument` | Low-level CST preserving raw argument/property entries and exact source coordinates.                                         |

---

## Querying and reading nodes

### Sample document

The selector and navigation examples below use this document:


```python
from kdlquery import parse

doc = parse("""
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
""")
```

### Direct node access

`parse()` returns a `KdlDocument` — a tree of `KdlNode` objects with parent references wired automatically:

```python
app = doc.nodes[0]
app.name                          # "app"
app.get_arg(0)                    # "my-service"
app.get_prop("version")           # "1.0.0"

# Iterate direct children
for child in app.children:
    print(child.name, child.get_arg(0))

# Or query specific children directly
for server in app.select("server"):
    print(server.get_arg(0), server.get_prop("port"))
```

### Selector API

>[!NOTE]
> This selector implementation intentionally diverges from the [official KDL Query draft](https://github.com/kdl-org/kdl/blob/main/QUERY-SPEC.md) and closely mirrors CSS3 syntax.
> Should the official query language be finalized and stabilized, a compatibility port to this project may be considered.

CSS3-like selectors for querying the node tree.

```python
# By name or type annotation
doc.select("server")                        # → [server "primary", server "replica"]
doc.select("(network)")                     # → [server "primary", server "replica"]

# Property filters (strings, signed numbers, KDL 2.0 literals: #true, #false, #null, #inf, #-inf, #nan)
doc.select("server[tls=#true]")             # → [server "primary"]
doc.select('route[handler^="users"]')       # → [route "GET" "/api/users", route "POST" "/api/users"]
doc.select("node[offset=-5]")
doc.select("node[delta=-0.5]")
doc.select("node[val=#null]")
doc.select("node[val=#inf]")
doc.select("node[val=#-inf]")
doc.select("node[val=#nan]")

# Positional argument filters
doc.select('route[0="GET"]')                # → first argument equals "GET"
doc.select('route[*="POST"]')               # → any argument equals "POST"

# Type-annotated properties and arguments
doc.select("backend[(u16)port]")            # → [backend "redis"]
doc.select("expires[(i32)0]")               # → [expires (i32)3600]

# Combinators: child (>), descendant (space), adjacent sibling (+), general sibling (~)
doc.select("app > server")                  # → [server "primary", server "replica"]
doc.select("app route")                     # → all four routes
doc.select('route[0="GET"] + route')        # → [route "POST" ..., route "GET" ...]

# Structural pseudo-classes
doc.select("route:first-child")             # → [route "GET" "/api/users"]
doc.select("(i32):last-child")              # → [timeout 30]
doc.select("host:only-child")               # → [host "replica.local"]
doc.select("app:root")                      # → [app]
doc.select("route:nth-child(odd)")          # → [route "GET" "/api/users", route "GET" "/api/health"]
doc.select("route:nth-child(even)")         # → [route "POST" "/api/users", route "GET" "/static/*"]
doc.select("route:nth-child(-n+2)")         # → first two routes

# Negation :not()
doc.select("server:not([port=8080])")       # → [server "replica"]
doc.select("plugin:not(:empty)")            # → [plugin "auth", plugin "cache"]

# Relational :has() — descendant, child (>), adjacent sibling (+), general sibling (~), multi-step chains
doc.select("plugin:has(backend)")           # → [plugin "cache"]
doc.select("app:has(> router > route)")     # → [app]
doc.select("plugin:has(> secret[(regex)key])")  # → [plugin "auth"]
doc.select('route:has(+ route[0="POST"])')  # → [route "GET" "/api/users"]
doc.select("plugin:has(~ plugin[enabled=#false])")  # → [plugin "auth", plugin "cache"]

# Comma (union) — deduplicates by node identity in document order
doc.select("app, router")                   # → [app, router]
doc.select("server, server")                # → [server "primary", server "replica"]

# Lazy single match — returns first match or None
doc.select_one("server[tls=#true]")         # → server "primary"
```

### Subtree-scoped queries on `KdlNode`

`KdlNode` also provides `select()` and `select_one()` scoped strictly to the node's descendants (they cannot escape to parents or match `:root`):

```python
app = doc.nodes[0]

app.select("server > host")                 # → [host "localhost", host "127.0.0.1", host "replica.local"]
app.select_one("host")                      # → host "localhost"

primary = doc.select_one("server[tls=#true]")
primary.select("host")                      # → [host "localhost", host "127.0.0.1"]

# :root never matches on KdlNode — there is no root concept in a subtree
app.select("*:root")                        # → []
```

### Escaping special characters in selectors

KDL 2.0 identifiers allow characters that CSS3 treats as combinators or syntax tokens (`>`, `<`, `+`, `,`, `:`, `~`, `.`, whitespace). Use double quotes (`"..."`), single quotes (`'...'`), or backslash escaping (`\`) to disambiguate:

```python
# Quoted or backslash-escaped node names
doc.select('"a>b"')
doc.select('"service:web"')
doc.select(r"a\>b")
doc.select(r"hello\ world")

# Quoted or escaped type annotations
doc.select('("my/custom:type")service')
doc.select(r"(my\/custom\:type)service")
doc.select('service[("u:16")port=8080]')

# Quoted or escaped property keys (dots, colons, brackets, spaces)
doc.select('service["app.name"="api-gateway"]')
doc.select(r'service[app\.name="api-gateway"]')

# Positional arguments vs. numeric property keys
doc.select('route[0="GET"]')       # unquoted integer: positional argument at index 0
doc.select('route["0"="GET"]')     # quoted string: property with string key "0"
doc.select("worker[0]")            # positional argument at index 0 exists
doc.select('worker["0"]')          # property with string key "0" exists
```

## Navigating the tree (DOM-like API)

Traverse up, down, and sideways across `KdlNode` instances using methods modeled on browser DOM (`Element.closest()`, `Element.matches()`, `Node.parentElement`):

```python
app = doc.nodes[0]
server = app.children[0]
host = server.children[0]

# Parent, root, and owning document
host.parent is server                       # True
app.parent is None                          # True (root node)
host.root is app                            # True
host.document is doc                        # True

# Depth and sibling position
app.depth()                                 # 0
host.depth()                                # 2
server.index()                              # 0
host.siblings()                             # [host, host, timeout]

# Ancestor and descendant traversal
list(app.iter_descendants())                # all nodes under app (pre-order)
host.parents()                              # [server, app] (bottom-up)

# Selector matching and nearest-ancestor lookup (closest checks self first)
host.matches("server > host")               # True
host.closest("(network)server[tls=#true]")  # server "primary"
host.closest("nonexistent")                 # None

# Backward-compatible helpers on KdlDocument
doc.parent_of(server) is app                # True
doc.depth_of(app)                           # 0
doc.index_of(app.children[1])               # 1
doc.siblings_of(server)                     # app.children
```

---

## Validating and transforming configs (Reader API)

Use `Reader` and `parse_into()` when transforming a KDL document into domain objects while collecting structured source-span diagnostics (`ReadDiagnostic`) without aborting on the first validation error.

`parse_into()` and `Walker.walk_document()` accept a raw KDL `str`, a `KdlDocument`, or a `CSTDocument`, automatically wiring `node.document` across the tree before traversal.

```python
from kdlquery import KdlNode, Reader, WalkContext, parse_into

class ServerConfigReader(Reader[dict, dict]):
    def on_node(self, node: KdlNode, ctx: WalkContext[dict]) -> dict | None:
        if node.name == "server":
            port = node.get_prop("port")
            if not isinstance(port, int) or not (1 <= port <= 65535):
                ctx.error(
                    f"Invalid port: {port!r}",
                    span=node.span,
                    code="config/invalid-port",
                    hint="Expected an integer between 1 and 65535.",
                )
                return None

            children = ctx.walk_children()
            return {
                "id": node.get_arg(0),
                "port": port,
                "tls": node.get_prop("tls", False),
                "hosts": [c["host"] for c in children if c and "host" in c],
            }
        if node.name == "host":
            return {"host": node.get_arg(0)}
        return ctx.walk_children()  # recurse by default

    def finalize(self, nodes, diagnostics):
        return {n["id"]: n for n in nodes if n and "id" in n}

config, diagnostics = parse_into(
    'server "primary" port=99999 { host "localhost" }',
    ServerConfigReader(),
)
# diagnostics[0].code == "config/invalid-port"
# diagnostics[0].path == "server"
# diagnostics[0].span -> exact line/column span of the invalid node
```

---

## Building, mutating, and serializing KDL trees

`KdlNode`, `KdlValue`, and `KdlDocument` are mutable. Node containers (`args`, `properties`, `children`, `nodes`) are plain Python `list`/`dict` — you can construct, edit, and re-emit any KDL tree directly.

### Building nodes from scratch

`KdlNode.create()`, `node.add_arg()`, and `node.set_prop()` accept raw Python primitives (`bool`, `None`, `int`, `float`, `str`) and wrap them into `KdlValue` automatically. For verbatim passthrough of raw KDL keywords (`#true`, `#null`, `#inf`, or custom keywords), use `KdlValue.keyword("#custom")`.

```python
from kdlquery import KdlNode, KdlValue

node = KdlNode.create(
    "check",
    args=["exists"],
    properties={"timeout": 30},
    children=[
        KdlNode.create("css", args=[".foo"]),
        KdlNode.create("to-bool"),
        KdlNode.create("fallback", args=[False]),
    ],
)
```

### Mutating an existing tree

Each mutator (`KdlNode.add_child` / `insert_child` / `remove_child` / `add_arg` / `set_prop` / `remove_prop` and `KdlDocument.add_node` / `insert_node` / `remove_node`) automatically maintains `parent` and `document` back-references across the affected subtree:

```python
doc = parse('struct "old" {}')
struct = doc.select_one("struct")

# Insert and append children
struct.insert_child(0, KdlNode.create("request", args=["GET /"]))
struct.add_child(KdlNode.create("note", args=["added"]))

# Properties and arguments (with optional type_annotation)
struct.set_prop("migrated", True)
struct.set_prop("port", 8080, type_annotation="(u16)")
struct.add_arg(42, type_annotation="(i32)")
struct.remove_prop("legacy")

# Top-level document nodes
doc.add_node(KdlNode.create("footer"))
doc.remove_node(0)
```

### Serializing back to KDL 2.0

```python
node.to_kdl()                           # single node → str
doc.to_kdl()                            # whole document → str (with trailing newline)

# Formatting options
node.to_kdl(indent_str="\t")            # custom indent (default: 4 spaces)
node.to_kdl(force_children_block=True)  # emit `name {}` even when node has no children
```

Serializer guarantees (KDL 2.0 spec-compliant):
- Booleans / null → `#true` / `#false` / `#null`; floats handle `#inf` / `#-inf` / `#nan`.
- Bare identifier detection per 3.10 (reserved keywords, digit-leading, sign rules).
- Quoted strings escape `\\ \" \n \r \t \b \f` and `\u{XXXX}` for disallowed code points; lone surrogates raise `ValueError`.
- Multi-line strings (`"""..."""`) for any value containing `\n`, with depth-aware reindentation.
- Type annotations on nodes and values (`(u8) 123`, `(published)date`).
- Round-trip safe: `parse(doc.to_kdl())` produces a semantically equivalent tree (comments, raw-string variants, and hex/octal/binary number formats are normalized).

---

## Handling parse errors and working with raw CST

### Structured parse errors

`KDLParseError` carries 1-based source coordinates (`line`, `col`), a human-readable message, a stable machine-readable `code`, and an actionable `hint`, so downstream tools can display precise diagnostics and branch on error category instead of regex-matching messages:

```python
from kdlquery import KDLParseError, PARSE_ERROR_CODES, parse

try:
    parse(r'foo re #"(\d+)"')          # missing trailing #
except KDLParseError as e:
    str(e)   # "Unterminated raw string: line 1 column 8"
    e.line   # 1
    e.col    # 8
    e.code   # "raw-string/unterminated"
    e.hint   # 'KDL raw strings need a matching trailing # for each leading #. ...'

try:
    parse("server tls=true")           # KDL 2.0 keywords require # prefix
except KDLParseError as e:
    str(e)   # "Reserved identifier 'true' is not valid as a bare identifier in KDL2: line 1 column 12"
    e.code   # "reserved-bare-identifier"
    e.hint   # 'This identifier is reserved by KDL2 ... Prefix with # for keywords (#true, ...)'
```

`PARSE_ERROR_CODES` (`frozenset[str]`) enumerates all 27 error categories (see `llm.txt` for the full `code → hint` table).

### Low-level CST parser

When you need raw entries with exact source spans for every argument and property:

```python
from kdlquery.parser import KDL2CSTParser
from kdlquery.types import CSTArgEntry, CSTPropEntry

cst = KDL2CSTParser().parse('node "value" key=42')
for entry in cst.nodes[0].entries:
    if isinstance(entry, CSTArgEntry):
        print("arg:", entry.value.value, entry.span)
    elif isinstance(entry, CSTPropEntry):
        print("prop:", entry.key.value, entry.value.value, entry.span)
```

Low-level CST data types (`CSTDocument`, `CSTNode`, `CSTArgEntry`, `CSTPropEntry`, etc.) live in `kdlquery.types`, while `KDL2CSTParser` lives in `kdlquery.parser`.

---

## Selector reference

```text
# Node
name                    # by bare identifier
"name" or 'name'        # quoted node name (handles >, +, ~, ,, :, spaces)
\>name or a\>b          # backslash-escaped identifier (CSS-style)
*                       # any node
(type)                  # by type annotation on node
("type") or (t\:ype)    # quoted or escaped type annotation
(type)name              # type annotation + name

# Properties
[key]                   # property exists
["key"] or ['key']      # quoted property key (handles ., :, >, spaces)
[key\.name]             # backslash-escaped property key
["0"]                   # property with string key "0" (distinguished from arg 0)
[key=val]               # equals (strings, signed int/float like -5/-0.5, #true, #false, #null, #inf, #-inf, #nan)
[key^=val]              # starts with
[key$=val]              # ends with
[key~=val]              # contains
[(type)key]             # property with type-annotated value
[("type")key=val]       # type-annotated (quoted/escaped type) + value match

# Arguments
[N]                     # positional argument at index N exists (unquoted integer)
[N=val]                 # positional argument at index N equals val (supports negative numbers & KDL 2.0 literals)
[N^=val]                # starts with
[N$=val]                # ends with
[N~=val]                # contains
[(type)N]               # positional argument with type annotation
[("type")N=val]         # positional argument with quoted/escaped type annotation
[*=val]                 # any positional argument equals val

# Combinators
A B                     # descendant
A > B                   # direct child
A + B                   # adjacent sibling
A ~ B                   # general sibling
A, B                    # union (deduplicated)

# Pseudo-classes
:root
:first-child
:last-child
:nth-child(n)
:nth-child(odd)
:nth-child(even)
:nth-child(2n)
:nth-child(2n+1)
:nth-child(-n+3)
:only-child
:empty
:not(selector)
:has(selector)          # descendant (supports multi-step chains like a > b)
:has(> selector)        # direct child (supports multi-step chains like > a > b)
:has(+ selector)        # adjacent following sibling
:has(~ selector)        # general following sibling
```

## License

MIT
