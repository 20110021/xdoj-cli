from pathlib import Path

import httpx
from typer.testing import CliRunner

from helpers import BASE_URL, make_simple_pdf
import xdoj.cli as cli_mod
from xdoj.models import (
    ComparisonFlags,
    Contest,
    JudgeDetail,
    JudgeRun,
    LanguageOption,
    ProblemMeta,
    SessionConfig,
    SubmissionRecord,
    SubmitFormMeta,
)

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()

PDF_101 = make_simple_pdf(
    [
        "Prime Check",
        "Sample Input 1:",
        "3",
        "Sample Output 1:",
        "YES",
        "Sample Input 2:",
        "10",
        "Sample Output 2:",
        "NO",
    ]
)

PDF_102 = make_simple_pdf(
    [
        "Recursive Series",
        "Sample Input:",
        "5",
        "Sample Output:",
        "0.625000",
    ]
)


class StubClient:
    def __init__(self, session: SessionConfig, on_update=None, verdict_judgement: int = 1):
        self.session = session
        self._on_update = on_update
        self._verdict_judgement = verdict_judgement
        self._poll_calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def login(self, user_id: str, password: str, save_password: bool = True):
        self.session.jsessionid = "S_LOGIN"
        self.session.user_id = user_id
        self.session.user_name = "测试同学"
        if save_password:
            self.session.saved_user_id = user_id
            self.session.saved_password = password
        if self._on_update:
            self._on_update(self.session)
        return self.session

    def verify_cookie(self, jsessionid: str, fallback_user_id: str = ""):
        self.session.jsessionid = jsessionid
        self.session.user_id = fallback_user_id or "20260000001"
        self.session.user_name = "测试同学"
        if self._on_update:
            self._on_update(self.session)
        return self.session

    def list_contests(self):
        return [
            Contest(10, "练习1-函数基础", True, True, "2026-10-01", "2027-03-01", [LanguageOption(2, "GNU C/C++")])
        ]

    def select_contest(self, contest_id: int):
        return None

    def list_problems(self, contest_id: int):
        return [
            ProblemMeta(101, 10, "素数判定", 0, 1.0, 100, 1, True, ComparisonFlags()),
            ProblemMeta(102, 10, "递归计算", 1, 1.0, 100, 2, False, ComparisonFlags()),
        ]

    def download_problem_pdf(self, problem_id: int) -> bytes:
        return PDF_102 if problem_id == 102 else PDF_101

    def download_main_program(self, problem_id: int) -> str:
        return (FIXTURES / "main_snippet.cpp").read_text(encoding="utf-8")

    def get_submit_form_meta(self, contest_id: int, problem_id: int) -> SubmitFormMeta:
        sol_type = 1 if problem_id == 102 else 0
        return SubmitFormMeta(problem_id, contest_id, "20260000001", "CLASS-01", sol_type, [LanguageOption(2, "GNU C/C++")])

    def submit_solution(self, meta, source_path, language_id=None) -> str:
        return "提交成功"

    def list_results(self, contest_id: int, rows: int = 20):
        self._poll_calls += 1
        if self._poll_calls == 1:
            return [SubmissionRecord(1001, 10, 101, 1, "正确", 100.0, "2026-12-06 09:50:00", "GNU C/C++")]
        j = self._verdict_judgement
        txt = "正确" if j == 1 else "结果错误"
        pts = 100.0 if j == 1 else 0.0
        return [
            SubmissionRecord(1002, 10, 101, j, txt, pts, "2026-12-06 10:00:00", "GNU C/C++"),
            SubmissionRecord(1001, 10, 101, 1, "正确", 100.0, "2026-12-06 09:50:00", "GNU C/C++"),
        ]

    def list_judge_details(self, submission_id: int):
        return [JudgeDetail(901, 2, "结果错误", 0.0, "warning: test compile output")]

    def list_judge_runs(self, submission_id: int):
        return [JudgeRun(1, 1, "常规数据", 15, 76, 6)]


def _patch_env(monkeypatch, tmp_path: Path, verdict_judgement: int = 1):
    session_file = tmp_path / "cfg" / "session.json"
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("XDOJ_BASE_URL", BASE_URL)
    monkeypatch.setattr(cli_mod, "get_session_path", lambda: session_file)
    monkeypatch.setattr(cli_mod, "get_workspace_root", lambda: workspace)
    monkeypatch.setattr(
        cli_mod,
        "build_client",
        lambda cfg, on_update: StubClient(cfg, on_update, verdict_judgement=verdict_judgement),
    )
    return session_file, workspace


def test_cli_login_cookie_and_logout(monkeypatch, tmp_path: Path):
    session_file, _ = _patch_env(monkeypatch, tmp_path)
    res = runner.invoke(cli_mod.app, ["login", "--cookie", "COOKIE123", "--base-url", BASE_URL])
    assert res.exit_code == 0, res.output
    assert "测试同学" in res.output
    assert session_file.exists()

    res_out = runner.invoke(cli_mod.app, ["logout"])
    assert res_out.exit_code == 0
    assert not session_file.exists()


def test_cli_contests_use_and_list(monkeypatch, tmp_path: Path):
    _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])

    res_c = runner.invoke(cli_mod.app, ["contests"])
    assert res_c.exit_code == 0, res_c.output
    assert "练习1-函数基础" in res_c.output

    res_u = runner.invoke(cli_mod.app, ["use", "10"])
    assert res_u.exit_code == 0, res_u.output
    assert "素数判定" in res_u.output
    assert "函数" in res_u.output

    res_l = runner.invoke(cli_mod.app, ["list"])
    assert res_l.exit_code == 0
    assert "递归计算" in res_l.output


def test_cli_pull_show_and_test_exit_codes(monkeypatch, tmp_path: Path):
    _, ws = _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])

    res_p = runner.invoke(cli_mod.app, ["pull", "101"])
    assert res_p.exit_code == 0, res_p.output
    f101 = ws / "练习1-函数基础" / "101.cpp"
    assert f101.exists()

    res_s = runner.invoke(cli_mod.app, ["show", "101"])
    assert res_s.exit_code == 0
    assert "素数判定" in res_s.output

    f101.write_text('#include <stdio.h>\nint main(){printf("WRONG\\n");return 0;}\n', encoding="utf-8")
    res_t_fail = runner.invoke(cli_mod.app, ["test", "101"])
    assert res_t_fail.exit_code != 0

    f101.write_text(
        '#include <stdio.h>\nint main(){int n;scanf("%d",&n);printf("%s\\n",n==3?"YES":"NO");return 0;}\n',
        encoding="utf-8",
    )
    res_t_ok = runner.invoke(cli_mod.app, ["test", "101"])
    assert res_t_ok.exit_code == 0, res_t_ok.output


def test_cli_go_and_submit_render_verdict_and_testcase_table(monkeypatch, tmp_path: Path):
    _, ws = _patch_env(monkeypatch, tmp_path, verdict_judgement=1)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])
    (ws / "101.cpp").write_text(
        '#include <stdio.h>\nint main(){int n;scanf("%d",&n);printf("%s\\n",n==3?"YES":"NO");return 0;}\n',
        encoding="utf-8",
    )
    res_ac = runner.invoke(cli_mod.app, ["go", "101"])
    assert res_ac.exit_code == 0, res_ac.output
    assert "正确" in res_ac.output

    monkeypatch.setattr(
        cli_mod,
        "build_client",
        lambda cfg, on_update: StubClient(cfg, on_update, verdict_judgement=2),
    )
    res_wa = runner.invoke(cli_mod.app, ["submit", "101"])
    assert res_wa.exit_code == 1, res_wa.output
    assert "结果错误" in res_wa.output
    assert "格式错误" in res_wa.output
    assert "warning: test compile output" in res_wa.output

    # `xdoj go --no-test` must work when local samples fail (matches the CLI hint)
    (ws / "101.cpp").write_text('#include <stdio.h>\nint main(){printf("BAD\\n");return 0;}\n', encoding="utf-8")
    monkeypatch.setattr(
        cli_mod,
        "build_client",
        lambda cfg, on_update: StubClient(cfg, on_update, verdict_judgement=1),
    )
    res_go_notest = runner.invoke(cli_mod.app, ["go", "101", "--no-test"])
    assert res_go_notest.exit_code == 0, res_go_notest.output
    assert "正确" in res_go_notest.output


def test_cli_status_and_detail(monkeypatch, tmp_path: Path):
    _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])

    res_st = runner.invoke(cli_mod.app, ["status"])
    assert res_st.exit_code == 0, res_st.output
    assert "1001" in res_st.output

    res_det = runner.invoke(cli_mod.app, ["status", "--detail", "1001"])
    assert res_det.exit_code == 0, res_det.output
    assert "格式错误" in res_det.output


def test_cli_renders_square_brackets_in_code_and_diagnostics_without_markup_crash(
    monkeypatch, tmp_path: Path
):
    _, ws = _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])
    runner.invoke(cli_mod.app, ["pull", "101"])

    pdir = ws / ".xdoj" / "problems" / "101"
    (pdir / "statement.txt").write_text("数组 a[i] 满足 [/bold] 与 [1, n]\n", encoding="utf-8")
    res_show = runner.invoke(cli_mod.app, ["show", "101"])
    assert res_show.exit_code == 0, res_show.output
    assert "[/bold]" in res_show.output

    (ws / "练习1-函数基础" / "101.cpp").write_text("int main(){ int a[5]; [/bold] return 0; }\n", encoding="utf-8")
    res_test = runner.invoke(cli_mod.app, ["test", "101"])
    assert res_test.exit_code == 1
    assert "编译失败" in res_test.output


def test_cli_handles_network_errors_cleanly(monkeypatch, tmp_path: Path):
    _patch_env(monkeypatch, tmp_path)

    class FailingClient(StubClient):
        def list_contests(self):
            raise httpx.ConnectError("network down")

    monkeypatch.setattr(cli_mod, "build_client", lambda cfg, on_update: FailingClient(cfg, on_update))
    res = runner.invoke(cli_mod.app, ["contests"])
    assert res.exit_code == 1
    assert "网络请求失败" in res.output


def test_cli_open_pdf_cross_platform(monkeypatch, tmp_path: Path):
    _, ws = _patch_env(monkeypatch, tmp_path)
    pdf = ws / ".xdoj" / "problems" / "101" / "statement.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4")

    # Windows -> os.startfile
    started: list[str] = []
    monkeypatch.setattr(cli_mod.os, "name", "nt")
    monkeypatch.setattr(cli_mod.os, "startfile", started.append, raising=False)
    res_win = runner.invoke(cli_mod.app, ["open", "101"])
    assert res_win.exit_code == 0, res_win.output
    assert started == [str(pdf)]

    # Linux -> xdg-open
    cmds: list[list[str]] = []
    monkeypatch.setattr(cli_mod.os, "name", "posix")
    monkeypatch.setattr(cli_mod.sys, "platform", "linux")
    monkeypatch.setattr(cli_mod.subprocess, "run", lambda cmd, check=True: cmds.append(cmd))
    res_lin = runner.invoke(cli_mod.app, ["open", "101"])
    assert res_lin.exit_code == 0, res_lin.output
    assert cmds == [["xdg-open", str(pdf)]]


def test_cli_show_all_and_open_all(monkeypatch, tmp_path: Path):
    _, ws = _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])
    runner.invoke(cli_mod.app, ["pull", "101"])
    runner.invoke(cli_mod.app, ["pull", "102"])

    res_show = runner.invoke(cli_mod.app, ["show", "--all"])
    assert res_show.exit_code == 0, res_show.output
    assert "素数判定" in res_show.output
    assert "递归计算" in res_show.output

    opened: list[str] = []
    monkeypatch.setattr(cli_mod.os, "name", "nt")
    monkeypatch.setattr(cli_mod.os, "startfile", opened.append, raising=False)
    res_open = runner.invoke(cli_mod.app, ["open", "--all"])
    assert res_open.exit_code == 0, res_open.output
    assert len(opened) == 2
    assert opened[0].endswith("101/statement.pdf") or opened[0].endswith("101\\statement.pdf")
    assert opened[1].endswith("102/statement.pdf") or opened[1].endswith("102\\statement.pdf")


def test_cli_parity_pull_short_a_offline_test_and_status_detail_summary(
    monkeypatch, tmp_path: Path
):
    _, ws = _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])

    # 1. `xdoj pull -a` short option works and scaffolds inside contest folder
    res_pull = runner.invoke(cli_mod.app, ["pull", "-a"])
    assert res_pull.exit_code == 0, res_pull.output
    f102 = ws / "练习1-函数基础" / "102.cpp"
    assert f102.exists()

    # `xdoj pull -a -f` overwrites existing template with statement comment
    f102.write_text("// old template without statement\n", encoding="utf-8")
    res_force = runner.invoke(cli_mod.app, ["pull", "-a", "-f"])
    assert res_force.exit_code == 0, res_force.output
    assert "Recursive Series" in f102.read_text(encoding="utf-8")

    # 2. `xdoj test` runs completely offline (never constructs HTTP client) when cached
    runner.invoke(cli_mod.app, ["pull", "101"])
    (ws / "练习1-函数基础" / "101.cpp").write_text(
        '#include <stdio.h>\nint main(){int n;scanf("%d",&n);printf("%s\\n",n==3?"YES":"NO");return 0;}\n',
        encoding="utf-8",
    )

    def _forbid_client(*args, **kwargs):
        raise AssertionError("build_client must not be called for cached local test")

    monkeypatch.setattr(cli_mod, "build_client", _forbid_client)
    res_test = runner.invoke(cli_mod.app, ["test", "101"])
    assert res_test.exit_code == 0, res_test.output

    # 3. `xdoj status --detail` renders summary even when compile_output and runs are empty
    class EmptyDetailClient(StubClient):
        def list_judge_details(self, submission_id: int):
            return [JudgeDetail(901, 0, "评测中", 0.0, "")]

        def list_judge_runs(self, submission_id: int):
            return []

    monkeypatch.setattr(
        cli_mod,
        "build_client",
        lambda cfg, on_update: EmptyDetailClient(cfg, on_update),
    )
    res_det = runner.invoke(cli_mod.app, ["status", "--detail", "1001"])
    assert res_det.exit_code == 0, res_det.output
    assert "评测中" in res_det.output


def test_cli_organize_and_subfolder_execution(monkeypatch, tmp_path: Path):
    _, ws = _patch_env(monkeypatch, tmp_path)
    runner.invoke(cli_mod.app, ["login", "--cookie", "C1"])
    runner.invoke(cli_mod.app, ["use", "10"])

    # Legacy flat file in workspace root
    flat = ws / "101.cpp"
    flat.write_text(
        '#include <stdio.h>\nint main(){int n;scanf("%d",&n);printf("%s\\n",n==3?"YES":"NO");return 0;}\n',
        encoding="utf-8",
    )
    runner.invoke(cli_mod.app, ["pull", "101"])

    # Dry run does not move file
    res_dry = runner.invoke(cli_mod.app, ["organize", "--dry-run"])
    assert res_dry.exit_code == 0, res_dry.output
    assert flat.exists()

    # Real organize moves 101.cpp into contest folder
    res_org = runner.invoke(cli_mod.app, ["organize"])
    assert res_org.exit_code == 0, res_org.output
    nested = ws / "练习1-函数基础" / "101.cpp"
    assert nested.exists() and not flat.exists()

    # Running `xdoj test 101` from INSIDE the contest subfolder works via upward .xdoj discovery
    monkeypatch.chdir(nested.parent)
    monkeypatch.setattr(cli_mod, "get_workspace_root", lambda: cli_mod.find_workspace_root(Path.cwd()))
    res_sub = runner.invoke(cli_mod.app, ["test", "101"])
    assert res_sub.exit_code == 0, res_sub.output


def test_cli_login_reuses_saved_credentials_and_switch_prompts(monkeypatch, tmp_path: Path):
    session_file, _ = _patch_env(monkeypatch, tmp_path)
    calls: list[tuple[str, str, bool]] = []

    class RecordingClient(StubClient):
        def login(self, user_id: str, password: str, save_password: bool = True):
            calls.append((user_id, password, save_password))
            return super().login(user_id, password, save_password=save_password)

    monkeypatch.setattr(
        cli_mod,
        "build_client",
        lambda cfg, on_update: RecordingClient(cfg, on_update),
    )

    # First login saves credentials
    res1 = runner.invoke(cli_mod.app, ["login", "-u", "20260000001", "-p", "secret123"])
    assert res1.exit_code == 0, res1.output
    assert session_file.exists()
    assert calls == [("20260000001", "secret123", True)]

    # Subsequent bare `xdoj login` reuses saved credentials without prompting
    res2 = runner.invoke(cli_mod.app, ["login"], input="")
    assert res2.exit_code == 0, res2.output
    assert calls[-1] == ("20260000001", "secret123", True)
    assert "复用" in res2.output

    # `xdoj login --switch` forces prompting for new credentials
    res3 = runner.invoke(cli_mod.app, ["login", "--switch"], input="20260000002\nnewpass\n")
    assert res3.exit_code == 0, res3.output
    assert calls[-1] == ("20260000002", "newpass", True)

    # Explicit `-u` still prompts for password instead of reusing old password
    res4 = runner.invoke(cli_mod.app, ["login", "-u", "20260000003"], input="otherpass\n")
    assert res4.exit_code == 0, res4.output
    assert calls[-1] == ("20260000003", "otherpass", True)
