"""High-level orchestration workflows: resolve contest, pull, local test, submit & poll."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from xdoj.models import (
    Contest,
    JudgeDetail,
    JudgeRun,
    ProblemMeta,
    SubmissionRecord,
    SubmitFormMeta,
)
from xdoj.parsers import extract_pdf_text, generate_cpp_template, parse_samples_from_text
from xdoj.runner import CaseResult, CompileResult, compile_solution, run_samples
from xdoj.storage import WorkspaceStore


class XDOJClientProto(Protocol):
    def list_contests(self) -> list[Contest]: ...
    def list_problems(self, contest_id: int) -> list[ProblemMeta]: ...
    def download_problem_pdf(self, problem_id: int) -> bytes: ...
    def download_main_program(self, problem_id: int) -> str: ...
    def get_submit_form_meta(self, contest_id: int, problem_id: int) -> SubmitFormMeta: ...
    def submit_solution(
        self, meta: SubmitFormMeta, source_path: Path, language_id: int | None = None
    ) -> str: ...
    def list_results(self, contest_id: int, rows: int = 20) -> list[SubmissionRecord]: ...
    def list_judge_details(self, submission_id: int) -> list[JudgeDetail]: ...
    def list_judge_runs(self, submission_id: int) -> list[JudgeRun]: ...


@dataclass
class PullResult:
    meta: ProblemMeta
    source_path: Path
    created_template: bool
    sample_count: int
    statement_text: str
    main_cpp: str | None


@dataclass
class LocalTestReport:
    problem_id: int
    compile_result: CompileResult
    case_results: list[CaseResult]
    skipped_no_samples: bool = False

    @property
    def passed(self) -> bool:
        if not self.compile_result.ok:
            return False
        if self.skipped_no_samples:
            return True
        return all(c.passed for c in self.case_results)


@dataclass
class SubmitOutcome:
    submission: SubmissionRecord
    judge_detail: JudgeDetail | None
    runs: list[JudgeRun]
    server_info: str
    timed_out: bool = False


@dataclass
class OrganizeItem:
    problem_id: int
    src: Path
    dst: Path | None
    status: str  # "moved" | "planned" | "skipped_exists" | "skipped_unknown"
    reason: str = ""


def sync_contest_dirs(client: XDOJClientProto, store: WorkspaceStore) -> list[Contest]:
    """Fetch contests from XDOJ and cache their titles and sanitized folder names."""
    contests = client.list_contests()
    for c in contests:
        store.register_contest_dir(c.id, c.title)
    return contests


def ensure_contest_dir(
    client: XDOJClientProto, store: WorkspaceStore, contest_id: int
) -> str:
    """Return the cached folder name for contest_id, fetching contest titles once if missing."""
    existing = store.contest_dirname(contest_id)
    if existing:
        return existing
    sync_contest_dirs(client, store)
    resolved = store.contest_dirname(contest_id)
    if resolved:
        return resolved
    return store.register_contest_dir(contest_id, "")


def resolve_problem_meta(
    client: XDOJClientProto,
    store: WorkspaceStore,
    problem_id: int,
    contest_id: int | None = None,
) -> ProblemMeta:
    """Resolve ProblemMeta for a problem_id using explicit contest, cache, active contest, or contest scan."""
    state = store.load_state()

    def _find_in_contest(cid: int) -> ProblemMeta | None:
        problems = client.list_problems(cid)
        for p in problems:
            state.problem_index[str(p.id)] = cid
        store.save_state(state)
        for p in problems:
            if p.id == problem_id:
                return p
        return None

    # 1. Explicit contest_id
    if contest_id is not None:
        found = _find_in_contest(contest_id)
        if found is None:
            raise ValueError(f"在练习 {contest_id} 中未找到题目 {problem_id}。")
        return found

    # 2. Cached meta.json for this problem
    cached = store.load_problem_meta(problem_id)
    if cached is not None:
        return cached

    # 3. Active contest in workspace state
    if state.active_contest_id is not None:
        found = _find_in_contest(state.active_contest_id)
        if found is not None:
            return found

    # 4. Cached problem_index
    indexed_cid = state.problem_index.get(str(problem_id))
    if indexed_cid is not None:
        found = _find_in_contest(indexed_cid)
        if found is not None:
            return found

    # 5. Scan running contests (then non-running if none found)
    contests = sync_contest_dirs(client, store)
    running_matches: list[ProblemMeta] = []
    other_matches: list[ProblemMeta] = []
    for contest in contests:
        problems = client.list_problems(contest.id)
        for p in problems:
            if p.id == problem_id:
                p.contest_title = contest.title
                if contest.running:
                    running_matches.append(p)
                else:
                    other_matches.append(p)

    matches = running_matches or other_matches
    if len(matches) == 1:
        state.problem_index[str(problem_id)] = matches[0].contest_id
        store.save_state(state)
        return matches[0]
    if len(matches) > 1:
        cids = ", ".join(str(m.contest_id) for m in matches)
        raise ValueError(
            f"题目 {problem_id} 同时出现在多个练习（{cids}）中，请先运行 `xdoj use <练习编号>` 或指定 `--contest <练习编号>`。"
        )
    raise ValueError(f"在所有练习中均未找到题目 {problem_id}。")


def pull_problem(
    client: XDOJClientProto,
    store: WorkspaceStore,
    problem_id: int,
    contest_id: int | None = None,
    force: bool = False,
) -> PullResult:
    """Download problem PDF, extract text & samples, download main.cpp if snippet, and scaffold <contest_dir>/<pid>.cpp."""
    meta = resolve_problem_meta(client, store, problem_id, contest_id=contest_id)
    ensure_contest_dir(client, store, meta.contest_id)
    state = store.load_state()
    if not meta.contest_title:
        meta.contest_title = state.contest_titles.get(str(meta.contest_id), "")

    pdir = store.problem_dir(problem_id)

    pdf_bytes = client.download_problem_pdf(problem_id)
    (pdir / "statement.pdf").write_bytes(pdf_bytes)

    statement_text = extract_pdf_text(pdf_bytes)
    (pdir / "statement.txt").write_text(statement_text, encoding="utf-8")

    samples = parse_samples_from_text(statement_text)
    store.save_samples(problem_id, samples)

    main_cpp: str | None = None
    if meta.solution_type == 1:
        main_cpp = client.download_main_program(problem_id)
        (pdir / "main.cpp").write_text(main_cpp, encoding="utf-8")

    store.save_problem_meta(meta)

    state = store.load_state()
    state.problem_index[str(problem_id)] = meta.contest_id
    store.save_state(state)

    preferred = store.preferred_source_path(problem_id, contest_id=meta.contest_id)
    legacy_flat = store.root / f"{problem_id}.cpp"
    created_template = False
    if force:
        target = preferred if preferred.exists() or not legacy_flat.exists() else legacy_flat
        target.parent.mkdir(parents=True, exist_ok=True)
        tpl = generate_cpp_template(
            problem_id=problem_id,
            title=meta.title,
            solution_type=meta.solution_type,
            main_cpp=main_cpp,
            statement_text=statement_text,
        )
        target.write_text(tpl, encoding="utf-8")
        source_path = target
        created_template = True
    elif preferred.exists():
        source_path = preferred
    elif legacy_flat.exists():
        source_path = legacy_flat
    else:
        preferred.parent.mkdir(parents=True, exist_ok=True)
        tpl = generate_cpp_template(
            problem_id=problem_id,
            title=meta.title,
            solution_type=meta.solution_type,
            main_cpp=main_cpp,
            statement_text=statement_text,
        )
        preferred.write_text(tpl, encoding="utf-8")
        source_path = preferred
        created_template = True

    return PullResult(
        meta=meta,
        source_path=source_path,
        created_template=created_template,
        sample_count=len(samples),
        statement_text=statement_text,
        main_cpp=main_cpp,
    )


def run_local_tests(
    store: WorkspaceStore,
    problem_id: int,
    source_path: Path | None = None,
    compiler: str = "g++",
    mode: str = "oj",
    timeout_override: float | None = None,
    cwd: Path | None = None,
) -> LocalTestReport:
    """Compile and run all cached local samples for problem_id."""
    meta = store.load_problem_meta(problem_id)
    if meta is None:
        raise ValueError(f"本地尚未缓存题目 {problem_id}，请先运行 `xdoj pull {problem_id}`。")

    src = (
        source_path
        if source_path is not None
        else store.find_existing_source_path(problem_id, contest_id=meta.contest_id, cwd=cwd)
    )
    if not src.exists():
        raise FileNotFoundError(f"未找到源文件：{src}")

    main_cpp: str | None = None
    if meta.solution_type == 1:
        main_path = store.problem_dir(problem_id) / "main.cpp"
        if main_path.exists():
            main_cpp = main_path.read_text(encoding="utf-8")

    compile_res = compile_solution(
        source_path=src,
        build_dir=store.build_dir(),
        problem_id=problem_id,
        solution_type=meta.solution_type,
        main_cpp=main_cpp,
        compiler=compiler,
    )
    if not compile_res.ok or compile_res.binary_path is None:
        return LocalTestReport(
            problem_id=problem_id,
            compile_result=compile_res,
            case_results=[],
            skipped_no_samples=False,
        )

    samples = store.load_samples(problem_id)
    if not samples:
        return LocalTestReport(
            problem_id=problem_id,
            compile_result=compile_res,
            case_results=[],
            skipped_no_samples=True,
        )

    timeout_sec = (
        timeout_override
        if timeout_override is not None
        else max(3.0, float(meta.time_limit) * 2.0)
    )
    cases = run_samples(
        binary_path=compile_res.binary_path,
        samples=samples,
        flags=meta.flags,
        timeout_sec=timeout_sec,
        mode=mode,
    )
    return LocalTestReport(
        problem_id=problem_id,
        compile_result=compile_res,
        case_results=cases,
        skipped_no_samples=False,
    )


def submit_and_poll(
    client: XDOJClientProto,
    store: WorkspaceStore,
    problem_id: int,
    source_path: Path | None = None,
    contest_id: int | None = None,
    language_id: int | None = None,
    run_tests_first: bool = True,
    compiler: str = "g++",
    match_mode: str = "oj",
    poll_interval: float = 1.0,
    poll_timeout: float = 60.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    on_poll: Callable[[str], None] | None = None,
    cwd: Path | None = None,
) -> tuple[LocalTestReport | None, SubmitOutcome | None]:
    """Optionally test locally, then submit solution and poll XDOJ until judged."""
    if source_path is not None and not source_path.exists():
        raise FileNotFoundError(f"未找到源文件：{source_path}")

    meta = store.load_problem_meta(problem_id)
    if meta is None or (contest_id is not None and meta.contest_id != contest_id):
        resolved_meta = resolve_problem_meta(client, store, problem_id, contest_id=contest_id)
        ensure_contest_dir(client, store, resolved_meta.contest_id)
        src = (
            source_path
            if source_path is not None
            else store.find_existing_source_path(
                problem_id, contest_id=resolved_meta.contest_id, cwd=cwd
            )
        )
        if not src.exists():
            raise FileNotFoundError(f"未找到源文件：{src}")
        pull_res = pull_problem(client, store, problem_id, contest_id=resolved_meta.contest_id)
        meta = pull_res.meta
    else:
        src = (
            source_path
            if source_path is not None
            else store.find_existing_source_path(
                problem_id, contest_id=meta.contest_id, cwd=cwd
            )
        )
        if not src.exists():
            raise FileNotFoundError(f"未找到源文件：{src}")

    test_report: LocalTestReport | None = None
    if run_tests_first:
        test_report = run_local_tests(
            store=store,
            problem_id=problem_id,
            source_path=src,
            compiler=compiler,
            mode=match_mode,
        )
        if not test_report.passed:
            return test_report, None

    # Record latest submission id before submitting
    pre_results = client.list_results(meta.contest_id, rows=20)
    last_id = max((r.id for r in pre_results), default=0)

    form_meta = client.get_submit_form_meta(meta.contest_id, problem_id)
    server_info = client.submit_solution(form_meta, src, language_id=language_id)

    deadline = time.monotonic() + poll_timeout
    matched_sub: SubmissionRecord | None = None
    attempt = 0
    while True:
        attempt += 1
        results = client.list_results(meta.contest_id, rows=20)
        candidates = [
            r for r in results if r.id > last_id and r.problem_id == problem_id
        ]
        if candidates:
            matched_sub = max(candidates, key=lambda r: r.id)
            if matched_sub.judgement != 0:
                break
            if on_poll:
                on_poll(f"提交 #{matched_sub.id} 评测中（{matched_sub.judgement_text or '等待'}）...")
        else:
            if on_poll:
                on_poll("已提交，等待评测队列响应...")

        if time.monotonic() >= deadline or attempt > 120:
            fallback = matched_sub or SubmissionRecord(
                id=0,
                contest_id=meta.contest_id,
                problem_id=problem_id,
                judgement=0,
                judgement_text="轮询超时（请稍后用 xdoj status 查看）",
                points=0.0,
                submit_time="",
                language_name="",
            )
            return test_report, SubmitOutcome(
                submission=fallback,
                judge_detail=None,
                runs=[],
                server_info=server_info,
                timed_out=True,
            )

        wait_sec = poll_interval if attempt <= 5 else min(2.0, poll_interval * 2)
        sleep_fn(wait_sec)

    judge_detail: JudgeDetail | None = None
    runs: list[JudgeRun] = []
    if matched_sub.judgement != 1 or matched_sub.points < 100.0:
        details = client.list_judge_details(matched_sub.id)
        if details:
            judge_detail = details[0]
        runs = client.list_judge_runs(matched_sub.id)

    # Update local cached accepted status if AC
    if matched_sub.judgement == 1 and not meta.accepted:
        meta.accepted = True
        store.save_problem_meta(meta)

    return test_report, SubmitOutcome(
        submission=matched_sub,
        judge_detail=judge_detail,
        runs=runs,
        server_info=server_info,
        timed_out=False,
    )


def organize_workspace(
    store: WorkspaceStore,
    client: XDOJClientProto | None = None,
    dry_run: bool = False,
) -> list[OrganizeItem]:
    """Move legacy flat <pid>.cpp files in workspace root into per-contest folders safely."""
    candidates: list[tuple[int, Path]] = []
    for p in store.root.glob("*.cpp"):
        if p.is_file() and p.stem.isdigit():
            candidates.append((int(p.stem), p))
    candidates.sort(key=lambda pair: pair[0])

    if not candidates:
        return []

    contests_synced = False
    state = store.load_state()
    items: list[OrganizeItem] = []

    for pid, src in candidates:
        cid: int | None = None
        meta = store.load_problem_meta(pid)
        if meta is not None:
            cid = meta.contest_id
        if cid is None:
            cid = state.problem_index.get(str(pid))
        if cid is None and client is not None:
            try:
                resolved = resolve_problem_meta(client, store, pid)
                cid = resolved.contest_id
                contests_synced = True
                state = store.load_state()
            except ValueError as exc:
                items.append(
                    OrganizeItem(
                        problem_id=pid,
                        src=src,
                        dst=None,
                        status="skipped_unknown",
                        reason=str(exc),
                    )
                )
                continue

        if cid is None:
            items.append(
                OrganizeItem(
                    problem_id=pid,
                    src=src,
                    dst=None,
                    status="skipped_unknown",
                    reason="未找到所属练习（请先登录或运行 `xdoj pull`）",
                )
            )
            continue

        dirname = store.contest_dirname(cid)
        if not dirname and client is not None and not contests_synced:
            sync_contest_dirs(client, store)
            contests_synced = True
            dirname = store.contest_dirname(cid)
        if not dirname:
            dirname = store.register_contest_dir(cid, "")

        dst = store.root / dirname / src.name
        if dst.exists():
            items.append(
                OrganizeItem(
                    problem_id=pid,
                    src=src,
                    dst=dst,
                    status="skipped_exists",
                    reason=f"目标文件已存在：{dirname}/{src.name}",
                )
            )
            continue

        if dry_run:
            items.append(
                OrganizeItem(
                    problem_id=pid,
                    src=src,
                    dst=dst,
                    status="planned",
                    reason=dirname,
                )
            )
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            items.append(
                OrganizeItem(
                    problem_id=pid,
                    src=src,
                    dst=dst,
                    status="moved",
                    reason=dirname,
                )
            )

    return items
