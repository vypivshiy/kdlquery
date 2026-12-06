"""Compare KDL 2.0 parsing and serialization throughput across Python libraries.

Compares:
  - kdlquery.parse()                  (pure Python, mutable KdlDocument + lazy spans + parent/doc refs)
  - kdlquery.parser.KDL2CSTParser()   (pure Python, low-level CSTDocument with eager exact spans)
  - kdl-py (tabatkins/kdlpy)          (pure Python, KDL 2.0 + v1 fallback; tested with version=2 & default)
  - ckdl (tjol/ckdl)                  (C11 extension reference ceiling)

Usage (zero impact on project dependencies or .venv):
    uv run --no-project --python 3.12 --with-editable . --with kdl-py --with ckdl python benchmarks/compare.py
    uv run --no-project --python 3.12 --with-editable . --with kdl-py --with ckdl python benchmarks/compare.py --cold
"""

from __future__ import annotations

import argparse
import gc
import importlib.metadata
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import kdlquery
from kdlquery.parser import KDL2CSTParser

_SYNTHETIC_TEMPLATE = """\
(service)node name="worker-{i}" enabled=#true priority=10 timeout=45.5 {{
    // Worker configuration block
    config id="cfg-{i}" host="worker-{i}.internal.net" port=8080 active=#true
    metrics interval=15.0 retries=3 format="prometheus"
    tasks max_concurrency=8 queue_size=1024 {{
        handler (task_handler)"job-runner" async=#true retry_limit=5
        fallback "log-error" level="warn"
    }}
    resources memory_mb=4096 cpu_cores=2.5 {{
        limit type="soft" memory_mb=3072
        limit type="hard" memory_mb=4096
    }}
}}
"""

_UNICODE_TEMPLATE = """\
(сервис)узел имя="воркер-{i}" активен=#true приоритет=10 таймаут=45.5 {{
    // Конфигурация узла 🚀
    настройка ид="кфг-{i}" хост="сервер-{i}.пример.рф" порт=8080
    ノード 名前="ワーカー-{i}" 状態="稼働中" タグ="本番環境"
    задачи лимит=8 очередь=1024 {{
        обработчик (тип)"запуск-задач" описание="Обработка данных 🎯"
        резерв "лог-ошибок" уровень="предупреждение"
    }}
}}
"""

_FLAT_TEMPLATE = (
    'route "GET" "/api/v1/items/{i}" handler="items.get" auth=#true timeout=30\n'
)

_MULTILINE_RAW_TEMPLATE = '''\
query "report-{i}" regex=#"^[a-z0-9_-]+\\d{{2,4}}$"# {{
    sql """
        SELECT id, name, status
        FROM events
        WHERE worker_id = {i} AND note != "ignored\\nline"
        ORDER BY created_at DESC
    """
    template #"""
        <div class="card" data-id="{i}">
            <span>\\raw\\path\\{i}</span>
        </div>
    """#
}}
'''

_SLASHDASH_TEMPLATE = """\
/* Outer block comment /* nested comment {i} */ still comment */
/- deprecated_service name="old-{i}" enabled=#false {{
    /- child_a 1 2 3 key="val"
    child_b "dropped" {{
        nested "also dropped"
    }}
}}
active_node id={i} /- skipped_arg=999 flag=#true /- {{
    discarded_child "nope"
}} {{
    item "kept-{i}" count=42
}}
"""


def _repeat_to_bytes(template: str, target_bytes: int) -> str:
    parts: list[str] = []
    curr = 0
    i = 0
    while curr < target_bytes:
        block = template.format(i=i)
        parts.append(block)
        curr += len(block.encode("utf-8"))
        i += 1
    return "".join(parts)


def generate_kdl2(target_bytes: int) -> str:
    return _repeat_to_bytes(_SYNTHETIC_TEMPLATE, target_bytes)


def generate_unicode_kdl2(target_bytes: int) -> str:
    return _repeat_to_bytes(_UNICODE_TEMPLATE, target_bytes)


def generate_flat_kdl2(target_bytes: int) -> str:
    return _repeat_to_bytes(_FLAT_TEMPLATE, target_bytes)


def generate_multiline_raw_kdl2(target_bytes: int) -> str:
    return _repeat_to_bytes(_MULTILINE_RAW_TEMPLATE, target_bytes)


def generate_slashdash_kdl2(target_bytes: int) -> str:
    return _repeat_to_bytes(_SLASHDASH_TEMPLATE, target_bytes)


def generate_deep_nested_kdl2(depth: int) -> str:
    lines: list[str] = []
    for d in range(depth):
        lines.append(f"level_{d} depth={d} {{")
    lines.append('leaf "bottom" ok=#true')
    for _ in range(depth):
        lines.append("}")
    return "\n".join(lines) + "\n"


def generate_fail_end_kdl2(target_bytes: int) -> str:
    return generate_kdl2(target_bytes) + '\nbroken_node "unterminated string\n'


@dataclass(frozen=True)
class Target:
    label: str
    kind: str
    version: str
    parse_fn: Callable[[str], Any]
    dump_fn: Callable[[Any], str] | None


def _pkg_version(dist_name: str) -> str:
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return "local"


def build_targets() -> list[Target]:
    cst_parser = KDL2CSTParser()
    targets: list[Target] = [
        Target(
            label="kdlquery.parse",
            kind="pure-py",
            version=_pkg_version("kdlquery"),
            parse_fn=kdlquery.parse,
            dump_fn=lambda doc: doc.to_kdl(),
        ),
        Target(
            label="kdlquery.KDL2CSTParser",
            kind="pure-py (CST)",
            version=_pkg_version("kdlquery"),
            parse_fn=cst_parser.parse,
            dump_fn=None,
        ),
    ]

    try:
        import kdl  # type: ignore[import-not-found]

        kdl_ver = _pkg_version("kdl-py")
        v2_cfg = kdl.ParseConfig(version=2)
        targets.append(
            Target(
                label="kdl-py (version=2)",
                kind="pure-py",
                version=kdl_ver,
                parse_fn=lambda src: kdl.parse(src, v2_cfg),
                dump_fn=lambda doc: doc.print(),
            )
        )
    except ImportError:
        print("[skip] kdl-py not installed (pass --with kdl-py)", file=sys.stderr)

    try:
        import ckdl  # type: ignore[import-not-found]

        ckdl_ver = _pkg_version("ckdl")
        targets.append(
            Target(
                label="ckdl.parse",
                kind="C11 ext",
                version=ckdl_ver,
                parse_fn=ckdl.parse,
                dump_fn=lambda doc: str(doc),
            )
        )
    except ImportError:
        print("[skip] ckdl not installed (pass --with ckdl)", file=sys.stderr)

    return targets


def measure(fn: Callable[[], Any], *, warmup: int, runs: int) -> float:
    for _ in range(warmup):
        fn()
    gc.collect()
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    return statistics.median(samples)


def run_parse_table(
    title: str,
    src: str,
    targets: list[Target],
    *,
    warmup: int,
    runs: int,
    expect_error: bool = False,
) -> None:
    size_bytes = len(src.encode("utf-8"))
    size_mb = size_bytes / (1024 * 1024)
    print(f"\nWorkload: {title} ({size_bytes:,} bytes, {runs} runs)")
    print(
        f"{'Implementation':<26} {'Kind':<14} {'Median (ms)':>12} {'Throughput':>12} {'vs kdlquery':>12}"
    )
    print("-" * 80)

    baseline_s: float | None = None
    for t in targets:
        if expect_error:

            def _call(s: str = src, f: Callable[[str], Any] = t.parse_fn) -> None:
                try:
                    f(s)
                except Exception:
                    return
                raise AssertionError(f"{t.label} did not raise on invalid KDL")

            call_fn: Callable[[], Any] = _call
        else:
            call_fn = lambda s=src, f=t.parse_fn: f(s)  # noqa: E731

        try:
            median_s = measure(call_fn, warmup=warmup, runs=runs)
        except RecursionError:
            print(
                f"{t.label:<26} {t.kind:<14} {'RecursionErr':>12} {'—':>12} {'—':>12}"
            )
            continue

        if baseline_s is None:
            baseline_s = median_s
        mb_s = size_mb / median_s
        ratio = baseline_s / median_s
        ratio_str = "1.00x" if t is targets[0] else f"{ratio:.2f}x"
        print(
            f"{t.label:<26} {t.kind:<14} {median_s * 1000:>11.2f} "
            f"{mb_s:>9.2f} MB/s {ratio_str:>12}"
        )


def run_cold_benchmarks(trials: int = 5) -> None:
    print(f"\n=== Cold start (fresh subprocess, median of {trials} trials) ===")
    cold_targets = [
        ("kdlquery.parse", "import kdlquery", "kdlquery.parse(src)"),
        (
            "kdlquery.KDL2CSTParser",
            "from kdlquery.parser import KDL2CSTParser",
            "KDL2CSTParser().parse(src)",
        ),
        (
            "kdl-py (version=2)",
            "import kdl; cfg = kdl.ParseConfig(version=2)",
            "kdl.parse(src, cfg)",
        ),
        ("ckdl.parse (C11)", "import ckdl", "ckdl.parse(src)"),
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        for label, target_bytes in [
            ("small (~5 KB)", 5_000),
            ("medium (~100 KB)", 100_000),
        ]:
            fp = tmp / f"bench_{target_bytes}.kdl"
            fp.write_text(generate_kdl2(target_bytes), encoding="utf-8")
            print(f"\nWorkload: {label}")
            print(
                f"{'Implementation':<26} {'Import (ms)':>12} {'1st Parse (ms)':>15} {'Total (ms)':>12}"
            )
            print("-" * 69)
            for name, imp_code, parse_code in cold_targets:
                script = (
                    "import time\n"
                    f"with open({str(fp)!r}, encoding='utf-8') as f:\n"
                    "    src = f.read()\n"
                    "t0 = time.perf_counter()\n"
                    f"{imp_code}\n"
                    "t1 = time.perf_counter()\n"
                    f"{parse_code}\n"
                    "t2 = time.perf_counter()\n"
                    'print(f"{(t1-t0)*1000:.4f} {(t2-t1)*1000:.4f} {(t2-t0)*1000:.4f}")\n'
                )
                probe = subprocess.run(
                    [sys.executable, "-c", script],
                    capture_output=True,
                    text=True,
                )
                if probe.returncode != 0:
                    continue
                imp_s, parse_s, tot_s = [], [], []
                for _ in range(trials):
                    proc = subprocess.run(
                        [sys.executable, "-c", script],
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    a, b, c = (float(x) for x in proc.stdout.strip().split())
                    imp_s.append(a)
                    parse_s.append(b)
                    tot_s.append(c)
                print(
                    f"{name:<26} {statistics.median(imp_s):>12.2f} "
                    f"{statistics.median(parse_s):>15.2f} {statistics.median(tot_s):>12.2f}"
                )


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark KDL 2.0 Python parsers")
    parser.add_argument(
        "--cold",
        action="store_true",
        help="Also run fresh-subprocess cold-start benchmarks",
    )
    args = parser.parse_args()

    targets = build_targets()

    print(
        f"Python {platform.python_version()} | "
        f"{platform.system()} {platform.release()} ({platform.machine()})"
    )
    print("Libraries:")
    seen: set[tuple[str, str]] = set()
    for t in targets:
        key = (t.label.split()[0].split(".")[0], t.version)
        if key not in seen:
            seen.add(key)
            print(f"  - {key[0]} {key[1]} ({t.kind})")

    print("\n=== Parse throughput (warm median) ===")
    workloads: list[tuple[str, str, int, int, bool]] = [
        ("ASCII small (~5 KB)", generate_kdl2(5_000), 5, 40, False),
        ("ASCII medium (~100 KB)", generate_kdl2(100_000), 3, 15, False),
        ("ASCII large (~500 KB)", generate_kdl2(500_000), 2, 5, False),
        ("Unicode-heavy (~100 KB)", generate_unicode_kdl2(100_000), 3, 15, False),
        ("Flat wide list (~100 KB)", generate_flat_kdl2(100_000), 3, 15, False),
        (
            "Multiline + raw strings (~100 KB)",
            generate_multiline_raw_kdl2(100_000),
            3,
            15,
            False,
        ),
        (
            "Slashdash + block comments (~100 KB)",
            generate_slashdash_kdl2(100_000),
            3,
            15,
            False,
        ),
        ("Deeply nested (depth=400)", generate_deep_nested_kdl2(400), 3, 25, False),
        (
            "Fail syntax (error at end of ~100 KB)",
            generate_fail_end_kdl2(100_000),
            2,
            10,
            True,
        ),
    ]
    for title, src, warmup, runs, expect_err in workloads:
        run_parse_table(
            title, src, targets, warmup=warmup, runs=runs, expect_error=expect_err
        )

    print("\n=== Serialize throughput (medium ~100 KB, warm median) ===")
    src_med = generate_kdl2(100_000)
    size_med_mb = len(src_med.encode("utf-8")) / (1024 * 1024)
    print(
        f"{'Implementation':<26} {'Kind':<14} {'Median (ms)':>12} {'Throughput':>12} {'vs kdlquery':>12}"
    )
    print("-" * 80)
    ser_baseline: float | None = None
    for t in targets:
        if t.dump_fn is None:
            continue
        parsed = t.parse_fn(src_med)
        median_s = measure(lambda d=parsed, f=t.dump_fn: f(d), warmup=3, runs=15)
        if ser_baseline is None:
            ser_baseline = median_s
        mb_s = size_med_mb / median_s
        ratio = ser_baseline / median_s
        ratio_str = "1.00x" if t is targets[0] else f"{ratio:.2f}x"
        print(
            f"{t.label:<26} {t.kind:<14} {median_s * 1000:>11.2f} "
            f"{mb_s:>9.2f} MB/s {ratio_str:>12}"
        )

    if args.cold:
        run_cold_benchmarks()


if __name__ == "__main__":
    main()
