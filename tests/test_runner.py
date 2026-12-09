from pathlib import Path

from xdoj.models import ComparisonFlags, SampleCase
from xdoj.runner import compile_solution, match_output, run_samples


def test_compile_and_run_full_program(tmp_path: Path):
    src = tmp_path / "219.cpp"
    src.write_text(
        '#include <stdio.h>\nint main(){int n;scanf("%d",&n);printf("%s\\n",n==3?"YES":"NO");return 0;}\n',
        encoding="utf-8",
    )
    res = compile_solution(src, tmp_path / "build", 219, solution_type=0)
    assert res.ok and res.binary_path is not None
    outcomes = run_samples(
        res.binary_path,
        [SampleCase(1, "3\n", "YES\n"), SampleCase(2, "10\n", "NO\n")],
        ComparisonFlags(),
    )
    assert [o.status for o in outcomes] == ["PASS", "PASS"]


def test_compile_and_run_function_snippet_with_main_cpp(tmp_path: Path):
    main_cpp = (
        "#include <stdio.h>\n"
        "double function(int n);\n"
        'int main(){int n;scanf("%d",&n);printf("%f",function(n));return 0;}\n'
    )
    src = tmp_path / "33.cpp"
    src.write_text(
        "#include <stdio.h>\n"
        "double function(int n){return n==1?1.0:1.0/(1.0+function(n-1));}\n",
        encoding="utf-8",
    )
    res = compile_solution(
        src, tmp_path / "build", 33, solution_type=1, main_cpp=main_cpp
    )
    assert res.ok and res.binary_path is not None
    outcomes = run_samples(
        res.binary_path,
        [SampleCase(1, "5\n", "0.625000\n")],
        ComparisonFlags(),
    )
    assert outcomes[0].passed


def test_compile_error_captures_stderr(tmp_path: Path):
    src = tmp_path / "bad.cpp"
    src.write_text("int main(){ undeclared_var = 1; }\n", encoding="utf-8")
    res = compile_solution(src, tmp_path / "build", 1, solution_type=0)
    assert not res.ok
    assert "undeclared_var" in res.stderr


def test_runner_kills_infinite_loop_on_timeout(tmp_path: Path):
    src = tmp_path / "loop.cpp"
    src.write_text("int main(){ while(1){} }\n", encoding="utf-8")
    res = compile_solution(src, tmp_path / "build", 2, solution_type=0)
    assert res.ok and res.binary_path is not None
    outcomes = run_samples(
        res.binary_path,
        [SampleCase(1, "", "")],
        ComparisonFlags(),
        timeout_sec=0.3,
    )
    assert outcomes[0].status == "TLE"
    assert not outcomes[0].passed


def test_matcher_flags_whitespace_only_presentation_error():
    strict_flags = ComparisonFlags()
    # Trailing space differs when OJ flags are all False -> fails with whitespace_only_diff=True
    matched, ws_only = match_output("2 3 5 7 \n", "2 3 5 7\n", strict_flags, mode="oj")
    assert not matched and ws_only

    # Relaxed mode accepts leading/trailing spaces and extra blank lines
    matched_rel, _ = match_output(
        "2 3 5 7 \n\n", "2 3 5 7\n", strict_flags, mode="relaxed"
    )
    assert matched_rel
    matched_lead, _ = match_output(
        "22 28\n 49 64\n", "22 28\n49 64\n", strict_flags, mode="relaxed"
    )
    assert matched_lead

    # Strict mode rejects trailing newline difference
    matched_st, ws_st = match_output("YES", "YES\n", strict_flags, mode="strict")
    assert not matched_st and ws_st

    # OJ 4-flag normalization honored
    oj_flags = ComparisonFlags(
        ignore_case=True,
        collapse_spaces=True,
        ignore_line_edges=True,
        ignore_empty_line=True,
    )
    matched_oj, _ = match_output("  yes   1   2 \n\n", "YES 1 2\n", oj_flags, mode="oj")
    assert matched_oj


def test_runner_handles_invalid_utf8_stdout_without_crashing(tmp_path: Path):
    src = tmp_path / "bytes.cpp"
    src.write_text(
        '#include <stdio.h>\nint main(){ putchar(0xff); putchar(0xfe); putchar(\'\\n\'); return 0; }\n',
        encoding="utf-8",
    )
    res = compile_solution(src, tmp_path / "build", 77, solution_type=0)
    assert res.ok and res.binary_path is not None
    outcomes = run_samples(
        res.binary_path, [SampleCase(1, "", "OK\n")], ComparisonFlags()
    )
    assert outcomes[0].status == "WA"
    assert not outcomes[0].passed


def test_compile_uses_exe_suffix_on_windows(monkeypatch, tmp_path: Path):
    import subprocess
    import xdoj.runner as runner_mod

    seen_cmd: list[str] = []

    def fake_run(cmd, **kwargs):
        seen_cmd.extend(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    src = tmp_path / "101.cpp"
    src.write_text("int main(){return 0;}\n", encoding="utf-8")
    monkeypatch.setattr(runner_mod.os, "name", "nt")
    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)

    res = compile_solution(src, tmp_path / "build", 101, solution_type=0)
    assert res.ok and res.binary_path is not None
    assert res.binary_path.name == "p101.exe"
    assert seen_cmd[-1].endswith("p101.exe")
