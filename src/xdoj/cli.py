"""Typer + Rich CLI entrypoint for XDOJ."""

from __future__ import annotations

import difflib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Optional

import httpx
import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from xdoj.client import AuthError, MultiDeviceLoginError, SubmitError, XDOJClient, XDOJError
from xdoj.models import Contest, JudgeDetail, JudgeRun, ProblemMeta, SessionConfig
from xdoj.storage import (
    DEFAULT_SESSION_PATH,
    WorkspaceStore,
    clear_session,
    find_workspace_root,
    load_session,
    save_session,
)
from xdoj.workflows import (
    LocalTestReport,
    SubmitOutcome,
    ensure_contest_dir,
    organize_workspace,
    pull_problem,
    run_local_tests,
    submit_and_poll,
    sync_contest_dirs,
)

app = typer.Typer(
    help="XDOJ (xdoj-ssm) 全流程本地命令行工具：拉题、本地测样例、提交、实时看评测结果。",
    no_args_is_help=True,
)
console = Console()


def get_session_path() -> Path:
    return DEFAULT_SESSION_PATH


def get_workspace_root() -> Path:
    return find_workspace_root(Path.cwd())


def _display_rel_path(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def build_client(
    cfg: SessionConfig, on_update: Callable[[SessionConfig], None]
) -> XDOJClient:
    return XDOJClient(cfg, on_session_update=on_update)


def _open_client() -> tuple[SessionConfig, WorkspaceStore, XDOJClient]:
    session_path = get_session_path()
    cfg = load_session(session_path)
    store = WorkspaceStore(get_workspace_root())
    client = build_client(cfg, lambda updated: save_session(updated, session_path))
    return cfg, store, client


def _resolve_match_mode(relaxed: bool, strict: bool) -> str:
    if relaxed and strict:
        console.print("[red]不能同时指定 --relaxed 和 --strict。[/red]")
        raise typer.Exit(2)
    if strict:
        return "strict"
    if relaxed:
        return "relaxed"
    return "oj"


def _render_problems_table(contest_id: int, problems: list[ProblemMeta]) -> None:
    table = Table(title=f"练习 {contest_id} 题单（共 {len(problems)} 题）")
    table.add_column("题号", style="cyan", justify="right")
    table.add_column("状态", justify="center")
    table.add_column("题型", justify="center")
    table.add_column("难度", justify="center")
    table.add_column("时限", justify="right")
    table.add_column("标题", style="bold")

    for p in problems:
        status = "[green]✓ AC[/green]" if p.accepted else "[red]✗ 未过[/red]"
        ptype = "[magenta]函数[/magenta]" if p.solution_type == 1 else "完整"
        stars = "★" * max(0, min(5, p.difficulty))
        table.add_row(
            str(p.id),
            status,
            ptype,
            stars or "-",
            f"{p.time_limit:g}s",
            p.title,
        )
    console.print(table)


def _render_test_report(report: LocalTestReport, match_mode: str = "oj") -> None:
    if not report.compile_result.ok:
        console.print(
            Panel(
                Text(report.compile_result.stderr.strip() or "(无编译器输出)"),
                title=f"[red]题目 {report.problem_id} 编译失败[/red]",
                border_style="red",
            )
        )
        return

    if report.compile_result.stderr.strip():
        console.print(
            Panel(
                Text(report.compile_result.stderr.strip()),
                title="[yellow]编译警告[/yellow]",
                border_style="yellow",
            )
        )

    if report.skipped_no_samples:
        console.print(
            f"[yellow]⚠ 题目 {report.problem_id} 编译通过，但未解析出本地样例。"
            f"可用 `xdoj open {report.problem_id}` 查看原版 PDF，或在 `.xdoj/problems/{report.problem_id}/samples/` 手动添加 1.in / 1.out。[/yellow]"
        )
        return

    table = Table(title=f"本地样例测试 - 题目 {report.problem_id}")
    table.add_column("样例", justify="right")
    table.add_column("结果", justify="center")
    table.add_column("耗时", justify="right")
    table.add_column("说明")

    for c in report.case_results:
        if c.status == "PASS":
            badge = "[green]PASS[/green]"
            note = ""
        elif c.status == "PE_HINT":
            badge = "[yellow]PE 警告[/yellow]"
            if match_mode == "relaxed":
                note = "内容一致但换行/空白格式不同（如需强制提交可用 --no-test）"
            else:
                note = "内容一致但空白格式不同，XDOJ 可能会判格式错误（可用 --relaxed 宽松对比）"
        elif c.status == "TLE":
            badge = "[red]TLE[/red]"
            note = c.stderr
        elif c.status == "RE":
            badge = "[red]RE[/red]"
            note = c.stderr
        else:
            badge = "[red]WA[/red]"
            note = "输出与期望不一致"
        table.add_row(f"#{c.index}", badge, f"{c.runtime_ms}ms", note)

    console.print(table)

    for c in report.case_results:
        if not c.passed and c.status in ("WA", "PE_HINT"):
            diff_lines = list(
                difflib.unified_diff(
                    c.expected_output.splitlines(keepends=True),
                    c.actual_output.splitlines(keepends=True),
                    fromfile="期望输出",
                    tofile="实际输出",
                )
            )
            diff_text = "".join(diff_lines) or (
                f"期望: {c.expected_output!r}\n实际: {c.actual_output!r}"
            )
            console.print(
                Panel(
                    Text(diff_text.rstrip("\n")),
                    title=f"样例 #{c.index} 差异",
                    border_style="yellow" if c.status == "PE_HINT" else "red",
                )
            )


def _render_judge_details(
    judge_detail: JudgeDetail | None, runs: list[JudgeRun]
) -> None:
    if judge_detail and judge_detail.compile_output.strip():
        console.print(
            Panel(
                Text(judge_detail.compile_output.strip()),
                title="[yellow]OJ 编译输出[/yellow]",
                border_style="yellow",
            )
        )
    if runs:
        table = Table(title="各测试点详情")
        table.add_column("#", justify="right")
        table.add_column("测试点描述")
        table.add_column("结果", justify="center")
        table.add_column("耗时", justify="right")
        table.add_column("内存", justify="right")
        for idx, run in enumerate(runs, start=1):
            color = "green" if run.passed else ("yellow" if run.result_code == 6 else "red")
            table.add_row(
                str(idx),
                run.description or str(run.testcase_id),
                f"[{color}]{run.result_text}[/{color}]",
                f"{run.run_time_ms}ms",
                f"{run.memory_kb}KB",
            )
        console.print(table)


def _render_submit_outcome(outcome: SubmitOutcome) -> None:
    sub = outcome.submission
    if outcome.timed_out:
        console.print(
            f"[yellow]⚠ 已提交（{outcome.server_info}），但轮询超时，请稍后运行 `xdoj status` 查看结果。[/yellow]"
        )
        return

    color = "green" if sub.judgement == 1 else "red"
    console.print(
        Panel(
            f"[bold {color}]{sub.judgement_text}[/bold {color}]  |  得分：[bold]{sub.points:g}[/bold]  |  提交号：#{sub.id}",
            title=f"XDOJ 评测结果（题目 {sub.problem_id}）",
            border_style=color,
        )
    )
    _render_judge_details(outcome.judge_detail, outcome.runs)


def _handle_error(exc: Exception) -> None:
    if isinstance(exc, httpx.HTTPError):
        console.print(f"[red]网络请求失败：{escape(str(exc))}[/red]")
        raise typer.Exit(1)
    if isinstance(exc, subprocess.CalledProcessError):
        console.print(f"[red]外部命令执行失败：{escape(str(exc))}[/red]")
        raise typer.Exit(1)
    if isinstance(exc, (MultiDeviceLoginError, AuthError, SubmitError, XDOJError, ValueError, FileNotFoundError)):
        console.print(f"[red]错误：{escape(str(exc))}[/red]")
        raise typer.Exit(1)
    raise exc


@app.command()
def login(
    user_id: Annotated[Optional[str], typer.Option("--user-id", "-u", help="学号/用户名")] = None,
    password: Annotated[Optional[str], typer.Option("--password", "-p", help="登录密码")] = None,
    no_save_password: Annotated[
        bool, typer.Option("--no-save-password", help="仅保存当前会话 Cookie，不落盘密码")
    ] = False,
    switch: Annotated[
        bool, typer.Option("--switch", help="忽略本地已保存凭证，重新输入学号和密码（用于切换账号）")
    ] = False,
    cookie: Annotated[
        Optional[str],
        typer.Option("--cookie", help="直接导入浏览器中的 JSESSIONID（避免多端互踢）"),
    ] = None,
    base_url: Annotated[
        Optional[str],
        typer.Option("--base-url", help="XDOJ 站点根地址（例如 http://<host>/xdoj-ssm，也可通过 XDOJ_BASE_URL 设置）"),
    ] = None,
) -> None:
    """登录 XDOJ（默认保存本地 0600 凭证并长期自动续登；已有凭证时直接运行可一键复用）。"""
    session_path = get_session_path()
    cfg = load_session(session_path)
    if base_url:
        cfg.base_url = base_url.rstrip("/")
    elif not cfg.base_url:
        cfg.base_url = typer.prompt("XDOJ 地址（如 http://<host>/xdoj-ssm）").strip().rstrip("/")

    try:
        with build_client(cfg, lambda updated: save_session(updated, session_path)) as client:
            if cookie:
                updated = client.verify_cookie(cookie, fallback_user_id=user_id or "")
                console.print(
                    f"[green]✓ Cookie 登录成功：{updated.user_name or '已认证'} ({updated.user_id})[/green]"
                )
                return

            if (
                not switch
                and not user_id
                and not password
                and cfg.saved_user_id
                and cfg.saved_password
            ):
                updated = client.login(
                    cfg.saved_user_id,
                    cfg.saved_password,
                    save_password=not no_save_password,
                )
                console.print(
                    f"[green]✓ 已复用本地凭证登录：{updated.user_name or cfg.saved_user_id} ({updated.user_id})[/green]"
                    " — 平时无需每次手动登录，会话过期会自动续登（换号请用 `--switch`）"
                )
                return

            uid = user_id or typer.prompt("学号")
            pwd = password or typer.prompt("密码", hide_input=True)
            updated = client.login(uid, pwd, save_password=not no_save_password)
            mode_note = (
                "已保存本地凭证（~/.config/xdoj/session.json, 0600），长期有效且过期自动续登"
                if not no_save_password
                else "仅保存本次会话 Cookie"
            )
            console.print(
                f"[green]✓ 登录成功：{updated.user_name or uid} ({updated.user_id})[/green] — {mode_note}"
            )
    except Exception as exc:
        _handle_error(exc)


@app.command()
def logout() -> None:
    """清除本地保存的 XDOJ 会话与凭证。"""
    clear_session(get_session_path())
    console.print("[green]✓ 已清除本地会话与凭证。[/green]")


@app.command()
def contests() -> None:
    """查看所有练习列表。"""
    try:
        _, store, client = _open_client()
        with client:
            items: list[Contest] = sync_contest_dirs(client, store)
        active_cid = store.load_state().active_contest_id
        table = Table(title="XDOJ 练习列表")
        table.add_column("编号", style="cyan", justify="right")
        table.add_column("当前", justify="center")
        table.add_column("状态", justify="center")
        table.add_column("标题", style="bold")
        table.add_column("截止时间")
        for c in items:
            mark = "[green]★[/green]" if c.id == active_cid else ""
            if c.running:
                st = "[green]进行中[/green]"
            elif not c.started:
                st = "[dim]未开始[/dim]"
            else:
                st = "[red]已结束[/red]"
            table.add_row(str(c.id), mark, st, c.title, c.end_time)
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@app.command()
def use(contest_id: Annotated[int, typer.Argument(help="练习编号")]) -> None:
    """切换当前工作练习并列出其中的题目。"""
    try:
        _, store, client = _open_client()
        with client:
            client.select_contest(contest_id)
            problems = client.list_problems(contest_id)
            ensure_contest_dir(client, store, contest_id)
        state = store.load_state()
        state.active_contest_id = contest_id
        for p in problems:
            state.problem_index[str(p.id)] = contest_id
        store.save_state(state)
        cdir = store.contest_dirname(contest_id)
        dir_hint = f"（目录：{cdir}/）" if cdir else ""
        console.print(f"[green]✓ 已切换到练习 {contest_id}{escape(dir_hint)}[/green]")
        _render_problems_table(contest_id, problems)
    except Exception as exc:
        _handle_error(exc)


@app.command("list")
def list_problems_cmd(
    contest_id: Annotated[Optional[int], typer.Argument(help="练习编号（默认使用当前练习）")] = None,
) -> None:
    """列出当前练习（或指定练习）的全部题目。"""
    try:
        _, store, client = _open_client()
        state = store.load_state()
        cid = contest_id if contest_id is not None else state.active_contest_id
        if cid is None:
            raise ValueError("尚未选择练习，请先运行 `xdoj contests` 查看编号，再执行 `xdoj use <编号>`。")
        with client:
            problems = client.list_problems(cid)
        for p in problems:
            state.problem_index[str(p.id)] = cid
        store.save_state(state)
        _render_problems_table(cid, problems)
    except Exception as exc:
        _handle_error(exc)


@app.command()
def pull(
    problem_id: Annotated[Optional[int], typer.Argument(help="题目编号")] = None,
    all_unsolved: Annotated[
        bool, typer.Option("--all", "-a", help="拉取当前练习中全部未 AC 的题目")
    ] = False,
    contest: Annotated[Optional[int], typer.Option("--contest", "-c", help="指定练习编号")] = None,
    force: Annotated[
        bool, typer.Option("--force", "-f", help="强制用最新含题面注释的模板覆盖已有 .cpp 文件")
    ] = False,
) -> None:
    """拉取题面 PDF、解析样例、下载函数题 main.cpp，并按需生成初始 .cpp 模板。"""
    try:
        _, store, client = _open_client()
        with client:
            if all_unsolved:
                cid = contest if contest is not None else store.load_state().active_contest_id
                if cid is None:
                    raise ValueError("使用 `--all` 前请先 `xdoj use <练习编号>` 或指定 `--contest`。")
                problems = [p for p in client.list_problems(cid) if not p.accepted]
                if not problems:
                    console.print(f"[green]练习 {cid} 中所有题目都已 AC！[/green]")
                    return
                for p in problems:
                    res = pull_problem(client, store, p.id, contest_id=cid, force=force)
                    rel = _display_rel_path(res.source_path, store.root)
                    if force:
                        tpl_note = "已覆盖模板"
                    elif res.created_template:
                        tpl_note = "新建模板"
                    else:
                        tpl_note = "保留已有文件"
                    console.print(
                        f"[green]✓[/green] {p.id} {escape(p.title)}（样例 {res.sample_count} 组，{tpl_note}：{escape(rel)}）"
                    )
                return

            if problem_id is None:
                raise ValueError("请提供题号（如 `xdoj pull 458`）或使用 `--all`。")

            res = pull_problem(client, store, problem_id, contest_id=contest, force=force)
            rel = _display_rel_path(res.source_path, store.root)
            ptype = "函数题（已下载 main.cpp）" if res.meta.solution_type == 1 else "完整程序"
            if force:
                tpl_note = f"已强制覆盖模板：{rel}"
            elif res.created_template:
                tpl_note = f"已生成模板：{rel}"
            else:
                tpl_note = f"已保留现有代码：{rel}"
            console.print(
                f"[green]✓ 题目 {res.meta.id}《{escape(res.meta.title)}》拉取完成[/green] | {ptype} | 样例 {res.sample_count} 组 | {escape(tpl_note)}"
            )
            if res.sample_count == 0:
                console.print(
                    f"[yellow]⚠ 未能从 PDF 自动提取出样例，可运行 `xdoj open {problem_id}` 查看原版 PDF。[/yellow]"
                )
            if res.statement_text.strip():
                console.print(
                    Panel(
                        Text(res.statement_text.strip()),
                        title=f"题面文本 - {res.meta.id} {escape(res.meta.title)}",
                        border_style="cyan",
                    )
                )
    except Exception as exc:
        _handle_error(exc)


def _list_cached_problem_ids(
    store: WorkspaceStore, contest_id: int | None = None
) -> list[int]:
    problems_root = store.xdoj_dir / "problems"
    if not problems_root.exists():
        return []
    target_cid = contest_id if contest_id is not None else store.load_state().active_contest_id
    all_ids: list[int] = []
    contest_ids: list[int] = []
    for child in problems_root.iterdir():
        if not child.is_dir():
            continue
        try:
            pid = int(child.name)
        except ValueError:
            continue
        all_ids.append(pid)
        if target_cid is not None:
            meta = store.load_problem_meta(pid)
            if meta is not None and meta.contest_id == target_cid:
                contest_ids.append(pid)
    all_ids.sort()
    contest_ids.sort()
    if contest_id is not None:
        return contest_ids
    return contest_ids if contest_ids else all_ids


def _show_single_problem(store: WorkspaceStore, problem_id: int) -> None:
    meta = store.load_problem_meta(problem_id)
    if meta is None:
        raise ValueError(f"本地尚未缓存题目 {problem_id}，请先运行 `xdoj pull {problem_id}`。")
    pdir = store.problem_dir(problem_id)
    txt_path = pdir / "statement.txt"
    statement = txt_path.read_text(encoding="utf-8") if txt_path.exists() else "(无提取文本)"
    console.print(
        Panel(
            Text(statement.strip() or "(无提取文本)"),
            title=f"题目 {meta.id} - {escape(meta.title)} ({'函数题' if meta.solution_type == 1 else '完整程序'})",
            border_style="cyan",
        )
    )
    samples = store.load_samples(problem_id)
    if samples:
        for s in samples:
            console.print(
                Panel(
                    f"[bold]输入：[/bold]\n{escape(s.input_text.rstrip())}\n\n[bold]期望输出：[/bold]\n{escape(s.expected_output.rstrip())}",
                    title=f"样例 #{s.index}",
                    border_style="blue",
                )
            )
    main_path = pdir / "main.cpp"
    if main_path.exists():
        console.print(
            Panel(
                Text(main_path.read_text(encoding="utf-8").strip()),
                title="官方主程序 main.cpp",
                border_style="magenta",
            )
        )


@app.command()
def show(
    problem_id: Annotated[Optional[int], typer.Argument(help="题目编号")] = None,
    all_cached: Annotated[
        bool, typer.Option("--all", "-a", help="依次查看当前练习已拉取的全部题目")
    ] = False,
    contest: Annotated[
        Optional[int], typer.Option("--contest", "-c", help="配合 --all 过滤指定练习编号")
    ] = None,
) -> None:
    """在终端重新查看已拉取的题面、样例和函数题 main.cpp（支持 --all）。"""
    try:
        store = WorkspaceStore(get_workspace_root())
        if all_cached:
            pids = _list_cached_problem_ids(store, contest_id=contest)
            if not pids:
                raise ValueError("本地尚未缓存任何题目，请先运行 `xdoj pull --all`。")
            for pid in pids:
                _show_single_problem(store, pid)
            return
        if problem_id is None:
            raise ValueError("请提供题号（如 `xdoj show 458`）或使用 `--all`。")
        _show_single_problem(store, problem_id)
    except Exception as exc:
        _handle_error(exc)


def _open_file_in_os(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=True)
    else:
        subprocess.run(["xdg-open", str(path)], check=True)


@app.command("open")
def open_pdf(
    problem_id: Annotated[Optional[int], typer.Argument(help="题目编号")] = None,
    all_cached: Annotated[
        bool, typer.Option("--all", "-a", help="批量打开当前练习已拉取的全部原版 PDF")
    ] = False,
    contest: Annotated[
        Optional[int], typer.Option("--contest", "-c", help="配合 --all 过滤指定练习编号")
    ] = None,
) -> None:
    """使用系统默认 PDF 阅读器打开题目原版 PDF（支持 Windows / macOS / Linux 与 --all）。"""
    try:
        store = WorkspaceStore(get_workspace_root())
        if all_cached:
            pids = _list_cached_problem_ids(store, contest_id=contest)
            pdf_paths = [
                p
                for pid in pids
                if (p := store.xdoj_dir / "problems" / str(pid) / "statement.pdf").exists()
            ]
            if not pdf_paths:
                raise FileNotFoundError("本地尚未缓存任何 PDF，请先运行 `xdoj pull --all`。")
            for pdf_path in pdf_paths:
                _open_file_in_os(pdf_path)
            console.print(f"[green]✓ 已打开 {len(pdf_paths)} 份 PDF[/green]")
            return
        if problem_id is None:
            raise ValueError("请提供题号（如 `xdoj open 458`）或使用 `--all`。")
        pdf_path = store.xdoj_dir / "problems" / str(problem_id) / "statement.pdf"
        if not pdf_path.exists():
            raise FileNotFoundError(
                f"未找到本地 PDF：{pdf_path}，请先运行 `xdoj pull {problem_id}`。"
            )
        _open_file_in_os(pdf_path)
        console.print(f"[green]✓ 已打开 {pdf_path}[/green]")
    except Exception as exc:
        _handle_error(exc)


@app.command()
def test(
    problem_id: Annotated[int, typer.Argument(help="题目编号")],
    file: Annotated[Optional[Path], typer.Argument(help="源文件路径（默认 <题号>.cpp）")] = None,
    relaxed: Annotated[bool, typer.Option("--relaxed", help="宽松比对：忽略行首/行尾空格、连续空白与空行")] = False,
    strict: Annotated[bool, typer.Option("--strict", help="严格逐字节比对")] = False,
    compiler: Annotated[Optional[str], typer.Option("--compiler", help="指定 C++ 编译器")] = None,
    contest: Annotated[Optional[int], typer.Option("--contest", "-c", help="指定练习编号（未拉取或切换练习时自动拉取）")] = None,
) -> None:
    """本地编译并运行样例测试（函数题自动拼接 main.cpp）。"""
    mode = _resolve_match_mode(relaxed, strict)
    try:
        cfg = load_session(get_session_path())
        store = WorkspaceStore(get_workspace_root())
        cached_meta = store.load_problem_meta(problem_id)
        if cached_meta is None or (contest is not None and cached_meta.contest_id != contest):
            _, _, client = _open_client()
            with client:
                pull_problem(client, store, problem_id, contest_id=contest)
        report = run_local_tests(
            store=store,
            problem_id=problem_id,
            source_path=file,
            compiler=compiler or cfg.compiler,
            mode=mode,
            cwd=Path.cwd(),
        )
        _render_test_report(report, match_mode=mode)
        if not report.passed:
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_error(exc)


def _run_submit_flow(
    problem_id: int,
    file: Path | None,
    contest: int | None,
    lang: int | None,
    no_test: bool,
    relaxed: bool,
    strict: bool,
    compiler: str | None,
) -> None:
    mode = _resolve_match_mode(relaxed, strict)
    try:
        cfg, store, client = _open_client()
        with client:
            with console.status("正在准备测试与提交...") as status:
                report, outcome = submit_and_poll(
                    client=client,
                    store=store,
                    problem_id=problem_id,
                    source_path=file,
                    contest_id=contest,
                    language_id=lang,
                    run_tests_first=not no_test,
                    compiler=compiler or cfg.compiler,
                    match_mode=mode,
                    on_poll=lambda msg: status.update(msg),
                    cwd=Path.cwd(),
                )
        if report is not None:
            _render_test_report(report, match_mode=mode)
            if not report.passed:
                console.print(
                    "[red]本地测试未通过，已中止提交（如需强制提交可加 `--no-test`）。[/red]"
                )
                raise typer.Exit(1)
        if outcome is not None:
            _render_submit_outcome(outcome)
            if outcome.timed_out or outcome.submission.judgement != 1:
                raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_error(exc)


@app.command()
def submit(
    problem_id: Annotated[int, typer.Argument(help="题目编号")],
    file: Annotated[Optional[Path], typer.Argument(help="源文件路径（默认 <题号>.cpp）")] = None,
    contest: Annotated[Optional[int], typer.Option("--contest", "-c", help="指定练习编号")] = None,
    lang: Annotated[Optional[int], typer.Option("--lang", "-l", help="指定语言 ID")] = None,
    no_test: Annotated[bool, typer.Option("--no-test", help="跳过本地样例测试直接提交")] = False,
    relaxed: Annotated[bool, typer.Option("--relaxed", help="本地测试采用宽松比对")] = False,
    strict: Annotated[bool, typer.Option("--strict", help="本地测试采用严格逐字节比对")] = False,
    compiler: Annotated[Optional[str], typer.Option("--compiler", help="指定 C++ 编译器")] = None,
) -> None:
    """本地测样例通过后提交代码并实时查看 XDOJ 评测结果。"""
    _run_submit_flow(problem_id, file, contest, lang, no_test, relaxed, strict, compiler)


@app.command()
def go(
    problem_id: Annotated[int, typer.Argument(help="题目编号")],
    file: Annotated[Optional[Path], typer.Argument(help="源文件路径（默认 <题号>.cpp）")] = None,
    contest: Annotated[Optional[int], typer.Option("--contest", "-c", help="指定练习编号")] = None,
    lang: Annotated[Optional[int], typer.Option("--lang", "-l", help="指定语言 ID")] = None,
    no_test: Annotated[bool, typer.Option("--no-test", help="跳过本地样例测试直接提交")] = False,
    relaxed: Annotated[bool, typer.Option("--relaxed", help="本地测试采用宽松比对")] = False,
    strict: Annotated[bool, typer.Option("--strict", help="本地测试采用严格逐字节比对")] = False,
    compiler: Annotated[Optional[str], typer.Option("--compiler", help="指定 C++ 编译器")] = None,
) -> None:
    """一键闭环：本地编译测样例 → 全过自动提交 → 实时轮询评测结果。"""
    _run_submit_flow(problem_id, file, contest, lang, no_test, relaxed, strict, compiler)


@app.command()
def status(
    problem_id: Annotated[Optional[int], typer.Argument(help="按题号过滤提交记录")] = None,
    contest: Annotated[Optional[int], typer.Option("--contest", "-c", help="指定练习编号")] = None,
    detail: Annotated[Optional[int], typer.Option("--detail", "-d", help="查看指定提交 ID 的测试点与编译输出")] = None,
) -> None:
    """查看最近提交记录或单次提交详情。"""
    try:
        _, store, client = _open_client()
        with client:
            if detail is not None:
                details = client.list_judge_details(detail)
                runs = client.list_judge_runs(detail)
                first = details[0] if details else None
                if first is not None:
                    color = "green" if first.judgement == 1 else ("dim" if first.judgement == 0 else "red")
                    console.print(
                        Panel(
                            f"[bold {color}]{escape(first.judgement_text or '未知')}[/bold {color}]  |  得分：[bold]{first.points:g}[/bold]",
                            title=f"提交 #{detail} 评判摘要",
                            border_style=color,
                        )
                    )
                elif not runs:
                    console.print(f"[yellow]提交 #{detail} 暂无评判详情记录。[/yellow]")
                    return
                _render_judge_details(first, runs)
                return

            state = store.load_state()
            cid = contest if contest is not None else state.active_contest_id
            if cid is None:
                raise ValueError("请先 `xdoj use <练习编号>` 或指定 `--contest <编号>`。")
            records = client.list_results(cid, rows=20)
            if problem_id is not None:
                records = [r for r in records if r.problem_id == problem_id]

            table = Table(title=f"练习 {cid} 提交记录")
            table.add_column("提交号", style="cyan", justify="right")
            table.add_column("题号", justify="right")
            table.add_column("结果", justify="center")
            table.add_column("得分", justify="right")
            table.add_column("语言")
            table.add_column("提交时间")
            for r in records:
                color = "green" if r.judgement == 1 else ("dim" if r.judgement == 0 else "red")
                table.add_row(
                    str(r.id),
                    str(r.problem_id),
                    f"[{color}]{r.judgement_text}[/{color}]",
                    f"{r.points:g}",
                    r.language_name,
                    r.submit_time,
                )
            console.print(table)
    except Exception as exc:
        _handle_error(exc)


@app.command()
def organize(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="仅预览移动方案，不实际移动文件")
    ] = False,
) -> None:
    """将工作区根目录中平铺的 <题号>.cpp 按所属练习自动整理到对应子文件夹（绝不覆盖已有文件）。"""
    try:
        session_path = get_session_path()
        cfg = load_session(session_path)
        store = WorkspaceStore(get_workspace_root())
        has_auth = bool(cfg.base_url and (cfg.jsessionid or (cfg.saved_user_id and cfg.saved_password)))
        if has_auth:
            with build_client(cfg, lambda updated: save_session(updated, session_path)) as client:
                items = organize_workspace(store, client=client, dry_run=dry_run)
        else:
            items = organize_workspace(store, client=None, dry_run=dry_run)

        if not items:
            console.print("[green]✓ 工作区根目录下没有需要整理的平铺 <题号>.cpp 文件。[/green]")
            return

        table = Table(title="工作区文件整理预览" if dry_run else "工作区文件整理结果")
        table.add_column("源文件", style="cyan")
        table.add_column("状态", justify="center")
        table.add_column("目标路径 / 说明")

        moved_cnt = 0
        skipped_cnt = 0
        for it in items:
            if it.status == "moved":
                badge = "[green]✓ 已移动[/green]"
                detail = _display_rel_path(it.dst, store.root) if it.dst else ""
                moved_cnt += 1
            elif it.status == "planned":
                badge = "[blue]→ 将移动[/blue]"
                detail = _display_rel_path(it.dst, store.root) if it.dst else ""
                moved_cnt += 1
            elif it.status == "skipped_exists":
                badge = "[yellow]⚠ 已存在跳过[/yellow]"
                detail = it.reason
                skipped_cnt += 1
            else:
                badge = "[dim]- 未识别跳过[/dim]"
                detail = it.reason
                skipped_cnt += 1
            table.add_row(it.src.name, badge, escape(detail))

        console.print(table)
        verb = "计划移动" if dry_run else "已移动"
        console.print(f"[bold]{verb} {moved_cnt} 个，跳过 {skipped_cnt} 个。[/bold]")
    except Exception as exc:
        _handle_error(exc)


if __name__ == "__main__":
    app()
