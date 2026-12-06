# Benchmarks

Synthetic KDL 2.0 comparison of `kdlquery` against [`kdl-py`](https://github.com/tabatkins/kdlpy) (pure Python) and [`ckdl`](https://github.com/tjol/ckdl) (C11 extension).

## Environment

- **Runtime:** Python 3.12.9, Windows 11 (AMD64)
- **Libraries:** `kdlquery` (pure Python, KDL 2.0 only), `kdl-py 1.5.1` (pure Python, `ParseConfig(version=2)`), `ckdl 1.0` (C11 extension)
- **Reproduce:**
  ```bash
  uv run --no-project --python 3.12 --with-editable . --with kdl-py --with ckdl python benchmarks/compare.py
  uv run --no-project --python 3.12 --with-editable . --with kdl-py --with ckdl python benchmarks/compare.py --cold
  ```

## Parse throughput (warm median)

| Workload | `kdlquery.parse` (pure-py) | `kdlquery.KDL2CSTParser` (CST) | `kdl-py` `1.5.1` (`version=2`) | `ckdl` `1.0` (C11) |
| :--- | ---: | ---: | ---: | ---: |
| **ASCII small (~5 KB)** | 0.54 ms (`9.4 MB/s`) | 0.93 ms (`5.5 MB/s`) | 0.70 ms (`7.3 MB/s`) | 0.24 ms (`21.2 MB/s`) |
| **ASCII medium (~100 KB)** | 10.27 ms (`9.3 MB/s`) | 17.89 ms (`5.4 MB/s`) | 14.44 ms (`6.6 MB/s`) | 4.90 ms (`19.5 MB/s`) |
| **ASCII large (~500 KB)** | 51.98 ms (`9.2 MB/s`) | 95.07 ms (`5.0 MB/s`) | 68.87 ms (`6.9 MB/s`) | 24.31 ms (`19.6 MB/s`) |
| **Unicode-heavy (~100 KB)** | 8.34 ms (`11.5 MB/s`) | 13.69 ms (`7.0 MB/s`) | 8.53 ms (`11.2 MB/s`) | 3.87 ms (`24.7 MB/s`) |
| **Flat wide list (~100 KB)** | 11.12 ms (`8.6 MB/s`) | 18.04 ms (`5.3 MB/s`) | 11.78 ms (`8.1 MB/s`) | 5.81 ms (`16.4 MB/s`) |
| **Multiline + raw strings (~100 KB)** | 9.96 ms (`9.6 MB/s`) | 15.82 ms (`6.0 MB/s`) | 11.72 ms (`8.2 MB/s`) | 3.16 ms (`30.2 MB/s`) |
| **Slashdash + `/* */` (~100 KB)** | 17.67 ms (`5.4 MB/s`) | 25.23 ms (`3.8 MB/s`) | 16.28 ms (`5.9 MB/s`) | 3.63 ms (`26.4 MB/s`) |
| **Deeply nested (`depth=400`)** | 1.32 ms (`6.8 MB/s`) | 2.45 ms (`3.7 MB/s`) | 2.19 ms (`4.1 MB/s`) | 0.50 ms (`17.9 MB/s`) |
| **Fail syntax (error at end of ~100 KB)** | 11.96 ms (`8.0 MB/s`) | 19.13 ms (`5.0 MB/s`) | 13.34 ms (`7.2 MB/s`) | 4.59 ms (`20.9 MB/s`) |

## Serialize throughput (medium ~100 KB, warm median)

| Implementation | Kind | Median (ms) | Throughput |
| :--- | :--- | ---: | ---: |
| **`kdlquery` (`to_kdl()`)** | pure Python | **2.21 ms** | **43.3 MB/s** |
| **`kdl-py` (`doc.print()`)** | pure Python | 2.29 ms | 41.8 MB/s |
| **`ckdl` (`str(doc)`)** | C11 extension | 2.55 ms | 37.6 MB/s |

## Cold start (fresh subprocess, median of 5 trials)

| Workload | Implementation | Import (ms) | 1st Parse (ms) | Total (ms) |
| :--- | :--- | ---: | ---: | ---: |
| **small (~5 KB)** | `kdlquery.parse` | 39.21 | 0.63 | 39.84 |
| **small (~5 KB)** | `kdlquery.KDL2CSTParser` | 42.45 | 3.40 | 45.85 |
| **small (~5 KB)** | `kdl-py` (`version=2`) | 55.52 | 0.91 | 56.43 |
| **small (~5 KB)** | `ckdl.parse` (C11) | 7.99 | 0.41 | 8.40 |
| **medium (~100 KB)** | `kdlquery.parse` | 39.81 | 11.27 | 51.08 |
| **medium (~100 KB)** | `kdlquery.KDL2CSTParser` | 39.34 | 25.20 | 64.54 |
| **medium (~100 KB)** | `kdl-py` (`version=2`) | 55.46 | 14.90 | 70.39 |
| **medium (~100 KB)** | `ckdl.parse` (C11) | 8.05 | 5.77 | 13.82 |

>[!NOTE]
> `kdlquery.parse()` wires `parent`/`document` back-references and lazy source spans (`Span` / `Position`); `KDL2CSTParser` eagerly builds exact source spans for every raw entry. KDL 2.0 §3.8 reserved type annotations are preserved verbatim rather than coerced into specialized Python types.
