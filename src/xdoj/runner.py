"""Local C++ compiler, function-snippet stitcher, timeout runner, and XDOJ output matcher."""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from xdoj.models import ComparisonFlags, SampleCase
from xdoj.parsers import decode_source_bytes


@dataclass
class CompileResult:
    ok: bool
    binary_path: Path | None
    stderr: str
    command: list[str]


@dataclass
class CaseResult:
    index: int
    passed: bool
    status: str
    runtime_ms: int
    actual_output: str
    expected_output: str
    stderr: str
    whitespace_only_diff: bool


def compile_solution(
    source_path: Path,
    build_dir: Path,
    problem_id: int,
    solution_type: int,
    main_cpp: str | None = None,
    compiler: str = "g++",
) -> CompileResult:
    """Compile a full-program or function-snippet C++ solution."""
    build_dir.mkdir(parents=True, exist_ok=True)
    exe_suffix = ".exe" if os.name == "nt" else ""
    binary_path = build_dir / f"p{problem_id}{exe_suffix}"

    if solution_type == 1:
        if not main_cpp:
            return CompileResult(
                ok=False,
                binary_path=None,
                stderr="函数题缺少 main.cpp，请先执行 `xdoj pull <题号>` 下载主程序。",
                command=[],
            )
        student_code = decode_source_bytes(source_path.read_bytes())
        combined_path = build_dir / f"p{problem_id}_combined.cpp"
        combined_code = (
            main_cpp.rstrip()
            + "\n\n// --- student solution ---\n"
            + student_code
            + "\n"
        )
        combined_path.write_text(combined_code, encoding="utf-8")
        compile_input = combined_path
    else:
        compile_input = source_path

    cmd = [
        compiler,
        "-std=c++17",
        "-O2",
        "-Wall",
        str(compile_input),
        "-o",
        str(binary_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except FileNotFoundError:
        return CompileResult(
            ok=False,
            binary_path=None,
            stderr=f"未找到编译器 `{compiler}`，请确认已安装或用 `--compiler` 指定路径。",
            command=cmd,
        )
    except subprocess.TimeoutExpired:
        return CompileResult(
            ok=False,
            binary_path=None,
            stderr="编译超时（>30s）。",
            command=cmd,
        )

    if proc.returncode != 0:
        return CompileResult(
            ok=False,
            binary_path=None,
            stderr=proc.stderr or proc.stdout,
            command=cmd,
        )
    return CompileResult(
        ok=True,
        binary_path=binary_path,
        stderr=proc.stderr,
        command=cmd,
    )


def _normalize_oj(text: str, flags: ComparisonFlags) -> str:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    # Ignore a single trailing newline difference (e.g. main33 prints without \n while PDF sample has \n)
    if norm.endswith("\n"):
        norm = norm[:-1]
    lines = norm.split("\n")
    if flags.ignore_line_edges:
        lines = [ln.strip() for ln in lines]
    if flags.collapse_spaces:
        lines = [re.sub(r"[ \t]+", " ", ln) for ln in lines]
    if flags.ignore_empty_line:
        lines = [ln for ln in lines if ln.strip() != ""]
    result = "\n".join(lines)
    if flags.ignore_case:
        result = result.lower()
    return result


def _normalize_relaxed(text: str) -> str:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", ln.strip()) for ln in norm.split("\n")]
    lines = [ln for ln in lines if ln != ""]
    return "\n".join(lines)


def match_output(
    actual: str,
    expected: str,
    flags: ComparisonFlags,
    mode: str = "oj",
) -> tuple[bool, bool]:
    """Compare actual vs expected output. Returns (matched, whitespace_only_diff)."""
    if mode == "strict":
        matched = actual == expected
    elif mode == "relaxed":
        matched = _normalize_relaxed(actual) == _normalize_relaxed(expected)
    else:
        matched = _normalize_oj(actual, flags) == _normalize_oj(expected, flags)

    if matched:
        return True, False

    a_tokens = actual.lower().split() if flags.ignore_case else actual.split()
    e_tokens = expected.lower().split() if flags.ignore_case else expected.split()
    return False, a_tokens == e_tokens


def run_samples(
    binary_path: Path,
    samples: list[SampleCase],
    flags: ComparisonFlags,
    timeout_sec: float = 3.0,
    mode: str = "oj",
) -> list[CaseResult]:
    """Run compiled binary against each SampleCase with timeout protection."""
    results: list[CaseResult] = []
    for sample in samples:
        start = time.perf_counter()
        try:
            proc = subprocess.run(
                [str(binary_path)],
                input=sample.input_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            elapsed_ms = int((time.perf_counter() - start) * 1000)
        except subprocess.TimeoutExpired as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            out = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            results.append(
                CaseResult(
                    index=sample.index,
                    passed=False,
                    status="TLE",
                    runtime_ms=elapsed_ms,
                    actual_output=out,
                    expected_output=sample.expected_output,
                    stderr=f"运行超时（>{timeout_sec:.1f}s）",
                    whitespace_only_diff=False,
                )
            )
            continue

        if proc.returncode != 0:
            results.append(
                CaseResult(
                    index=sample.index,
                    passed=False,
                    status="RE",
                    runtime_ms=elapsed_ms,
                    actual_output=proc.stdout,
                    expected_output=sample.expected_output,
                    stderr=proc.stderr or f"非零退出码：{proc.returncode}",
                    whitespace_only_diff=False,
                )
            )
            continue

        matched, ws_only = match_output(
            proc.stdout, sample.expected_output, flags, mode=mode
        )
        if matched:
            status = "PASS"
        elif ws_only:
            status = "PE_HINT"
        else:
            status = "WA"

        results.append(
            CaseResult(
                index=sample.index,
                passed=matched,
                status=status,
                runtime_ms=elapsed_ms,
                actual_output=proc.stdout,
                expected_output=sample.expected_output,
                stderr=proc.stderr,
                whitespace_only_diff=ws_only,
            )
        )
    return results
