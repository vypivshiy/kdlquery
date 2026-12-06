"""Compare KDL 2.0 parsing and serialization throughput across Python libraries.

Compares:
  - kdlquery.parse()                  (pure Python, mutable KdlDocument + spans + parent/doc refs)
  - kdlquery.parser.KDL2CSTParser()   (pure Python, low-level CSTDocument with raw entry spans)
  - kdl-py (tabatkins/kdlpy)          (pure Python, KDL 2.0 + v1 fallback; tested with version=2 & default)
  - ckdl (tjol/ckdl)                  (C11 extension reference ceiling)

Usage (zero impact on project dependencies or .venv):
    uv run --no-project --python 3.12 --with-editable . --with kdl-py --with ckdl python benchmarks/compare.py
"""

from __future__ import annotations

import gc
import importlib.metadata
import platform
import statistics
import sys
import time
from dataclasses import dataclass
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


def generate_kdl2(target_bytes: int) -> str:
    parts: list[str] = []
    curr = 0
    i = 0
    while curr < target_bytes:
        block = _SYNTHETIC_TEMPLATE.format(i=i)
        parts.append(block)
        curr += len(block.encode("utf-8"))
        i += 1
    return "".join(parts)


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
        targets.append(
            Target(
                label="kdl-py (default/auto)",
                kind="pure-py",
                version=kdl_ver,
                parse_fn=kdl.parse,
                dump_fn=None,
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


def main() -> None:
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

    workloads = [
        ("small (~5 KB)", 5_000, 5, 40),
        ("medium (~100 KB)", 100_000, 3, 15),
        ("large (~500 KB)", 500_000, 2, 5),
    ]

    print("\n=== Parse throughput (median) ===")
    for name, target_bytes, warmup, runs in workloads:
        src = generate_kdl2(target_bytes)
        size_bytes = len(src.encode("utf-8"))
        size_mb = size_bytes / (1024 * 1024)
        print(f"\nWorkload: {name} ({size_bytes:,} bytes, {runs} runs)")
        print(
            f"{'Implementation':<26} {'Kind':<14} {'Median (ms)':>12} {'Throughput':>12} {'vs kdlquery':>12}"
        )
        print("-" * 80)

        baseline_s: float | None = None
        for t in targets:
            median_s = measure(lambda s=src, f=t.parse_fn: f(s), warmup=warmup, runs=runs)
            if baseline_s is None:
                baseline_s = median_s
            mb_s = size_mb / median_s
            ratio = baseline_s / median_s
            ratio_str = "1.00x" if t is targets[0] else f"{ratio:.2f}x"
            print(
                f"{t.label:<26} {t.kind:<14} {median_s * 1000:>11.2f} "
                f"{mb_s:>9.2f} MB/s {ratio_str:>12}"
            )

    print("\n=== Serialize throughput (medium ~100 KB, median) ===")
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


if __name__ == "__main__":
    main()
