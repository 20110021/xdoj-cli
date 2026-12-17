from pathlib import Path

import pytest

from helpers import make_simple_pdf
from xdoj.models import (
    ComparisonFlags,
    Contest,
    JudgeDetail,
    JudgeRun,
    LanguageOption,
    ProblemMeta,
    SubmissionRecord,
    SubmitFormMeta,
    WorkspaceState,
)
from xdoj.storage import WorkspaceStore
from xdoj.workflows import (
    pull_problem,
    resolve_problem_meta,
    submit_and_poll,
)

FIXTURES = Path(__file__).parent / "fixtures"

SAMPLE_PDF_FULL = make_simple_pdf(
    [
        "Prime Check",
        "Sample Input 1:",
        "3",
        "Sample Output 1:",
        "YES ",
        "Sample Input 2:",
        "10",
        "Sample Output 2:",
        "NO ",
    ]
)

SAMPLE_PDF_SNIPPET = make_simple_pdf(
    [
        "Recursive Series",
        "Sample Input:",
        "5",
        "Sample Output:",
        "0.625000",
    ]
)


class FakeClient:
    def __init__(self, contests, problems_by_contest, pdfs=None, mains=None, poll_seq=None):
        self._contests = contests
        self._problems_by_contest = problems_by_contest
        self._pdfs = pdfs or {}
        self._mains = mains or {}
        self._poll_seq = list(poll_seq or [])
        self.submitted: list[tuple[int, Path]] = []
        self.judge_detail_calls: list[int] = []
        self.judge_run_calls: list[int] = []

    def list_contests(self):
        return self._contests

    def list_problems(self, contest_id: int):
        return self._problems_by_contest.get(contest_id, [])

    def download_problem_pdf(self, problem_id: int) -> bytes:
        return self._pdfs.get(problem_id, SAMPLE_PDF_FULL)

    def download_main_program(self, problem_id: int) -> str:
        return self._mains.get(
            problem_id, (FIXTURES / "main_snippet.cpp").read_text(encoding="utf-8")
        )

    def get_submit_form_meta(self, contest_id: int, problem_id: int) -> SubmitFormMeta:
        meta = next(p for p in self._problems_by_contest[contest_id] if p.id == problem_id)
        return SubmitFormMeta(
            problem_id=problem_id,
            contest_id=contest_id,
            user_id="20260000001",
            class_id="CLASS-01",
            solution_type=meta.solution_type,
            languages=[LanguageOption(2, "GNU C/C++")],
        )

    def submit_solution(self, meta: SubmitFormMeta, source_path: Path, language_id=None) -> str:
        self.submitted.append((meta.problem_id, source_path))
        return "提交成功"

    def list_results(self, contest_id: int, rows: int = 20):
        if len(self._poll_seq) > 1:
            return self._poll_seq.pop(0)
        return self._poll_seq[0] if self._poll_seq else []

    def list_judge_details(self, submission_id: int):
        self.judge_detail_calls.append(submission_id)
        return [JudgeDetail(901, 2, "结果错误", 50.0, "warning: unused variable")]

    def list_judge_runs(self, submission_id: int):
        self.judge_run_calls.append(submission_id)
        return [JudgeRun(1, 10, "常规数据", 12, 76, 6)]


def _prob(pid: int, cid: int, title: str, sol_type: int = 0) -> ProblemMeta:
    return ProblemMeta(
        id=pid,
        contest_id=cid,
        title=title,
        solution_type=sol_type,
        time_limit=1.0,
        memory_limit=100,
        difficulty=1,
        accepted=False,
        flags=ComparisonFlags(),
    )


def _contest(cid: int, title: str, running: bool = True) -> Contest:
    return Contest(cid, title, running, True, "2026-01-01", "2027-01-01", [])


def test_resolve_problem_meta_scans_contests_and_detects_ambiguity(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    c1, c2 = _contest(10, "练习1"), _contest(20, "练习2")
    client = FakeClient(
        [c1, c2],
        {
            10: [_prob(101, 10, "素数判定"), _prob(500, 10, "重复题")],
            20: [_prob(500, 20, "重复题"), _prob(888, 20, "唯一题")],
        },
    )

    meta = resolve_problem_meta(client, store, 888)
    assert meta.contest_id == 20

    with pytest.raises(ValueError, match="--contest"):
        resolve_problem_meta(client, store, 500)

    store.save_state(WorkspaceState(active_contest_id=10))
    meta_active = resolve_problem_meta(client, store, 500)
    assert meta_active.contest_id == 10


def test_pull_never_overwrites_existing_source_file(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    existing = tmp_path / "101.cpp"
    existing.write_text("// my precious code\n", encoding="utf-8")

    client = FakeClient(
        [_contest(10, "练习1")],
        {10: [_prob(101, 10, "素数判定", 0), _prob(102, 10, "递归计算", 1)]},
        pdfs={101: SAMPLE_PDF_FULL, 102: SAMPLE_PDF_SNIPPET},
    )

    res101 = pull_problem(client, store, 101, contest_id=10)
    assert not res101.created_template
    assert existing.read_text(encoding="utf-8") == "// my precious code\n"
    assert res101.sample_count == 2

    res102 = pull_problem(client, store, 102, contest_id=10)
    assert res102.created_template
    assert res102.source_path == tmp_path / "练习1" / "102.cpp"
    assert (tmp_path / "练习1" / "102.cpp").exists()
    content102 = (tmp_path / "练习1" / "102.cpp").read_text(encoding="utf-8")
    assert "double compute(int n)" in content102
    assert "Recursive Series" in content102
    assert (tmp_path / ".xdoj" / "problems" / "102" / "main.cpp").exists()

    # With force=True, existing file IS overwritten with fresh statement-comment template
    res101_force = pull_problem(client, store, 101, contest_id=10, force=True)
    assert res101_force.created_template
    updated101 = existing.read_text(encoding="utf-8")
    assert "Prime Check" in updated101
    assert "// my precious code" not in updated101


def test_submit_blocks_when_local_tests_fail_and_allows_no_test_bypass(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    src = tmp_path / "101.cpp"
    src.write_text('#include <stdio.h>\nint main(){printf("WRONG\\n");return 0;}\n', encoding="utf-8")

    pre = [SubmissionRecord(100, 10, 101, 1, "正确", 100.0, "2026-12-06", "GNU C/C++")]
    post_ac = [
        SubmissionRecord(101, 10, 101, 1, "正确", 100.0, "2026-12-06", "GNU C/C++"),
        pre[0],
    ]
    client = FakeClient(
        [_contest(10, "练习1")],
        {10: [_prob(101, 10, "素数判定", 0)]},
        poll_seq=[pre, post_ac],
    )
    pull_problem(client, store, 101, contest_id=10)

    report, outcome = submit_and_poll(client, store, 101, contest_id=10, sleep_fn=lambda _: None)
    assert report is not None and not report.passed
    assert outcome is None
    assert client.submitted == []

    report2, outcome2 = submit_and_poll(
        client, store, 101, contest_id=10, run_tests_first=False, sleep_fn=lambda _: None
    )
    assert report2 is None
    assert outcome2 is not None and outcome2.submission.id == 101
    assert len(client.submitted) == 1


def test_submit_warns_and_proceeds_when_no_samples(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    src = tmp_path / "105.cpp"
    src.write_text("int main(){return 0;}\n", encoding="utf-8")

    post_ac = [SubmissionRecord(201, 10, 105, 1, "正确", 100.0, "2026-12-06", "GNU C/C++")]
    client = FakeClient(
        [_contest(10, "练习1")],
        {10: [_prob(105, 10, "无样例题", 0)]},
        pdfs={105: b"unreadable pdf"},
        poll_seq=[[], post_ac],
    )

    report, outcome = submit_and_poll(client, store, 105, contest_id=10, sleep_fn=lambda _: None)
    assert report is not None and report.skipped_no_samples and report.passed
    assert outcome is not None and outcome.submission.id == 201


def test_submit_polls_until_judged_and_fetches_compile_and_runs_on_non_ac(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    src = tmp_path / "101.cpp"
    src.write_text(
        '#include <stdio.h>\nint main(){int n;scanf("%d",&n);printf("%s\\n",n==3?"YES":"NO");return 0;}\n',
        encoding="utf-8",
    )

    pre = [SubmissionRecord(500, 10, 101, 1, "正确", 100.0, "2026-12-06", "GNU C/C++")]
    pending = [SubmissionRecord(501, 10, 101, 0, "评测中", 0.0, "2026-12-06", "GNU C/C++"), pre[0]]
    done_wa = [SubmissionRecord(501, 10, 101, 2, "结果错误", 50.0, "2026-12-06", "GNU C/C++"), pre[0]]

    client = FakeClient(
        [_contest(10, "练习1")],
        {10: [_prob(101, 10, "素数判定", 0)]},
        poll_seq=[pre, pending, done_wa],
    )
    pull_problem(client, store, 101, contest_id=10)

    report, outcome = submit_and_poll(client, store, 101, contest_id=10, sleep_fn=lambda _: None)
    assert report is not None and report.passed
    assert outcome is not None
    assert outcome.submission.id == 501
    assert outcome.submission.judgement == 2
    assert outcome.judge_detail is not None
    assert "unused variable" in outcome.judge_detail.compile_output
    assert len(outcome.runs) == 1
    assert outcome.runs[0].result_text == "格式错误"
    assert client.judge_detail_calls == [501]
    assert client.judge_run_calls == [501]


def test_organize_workspace_moves_flat_files_safely_and_supports_dry_run(tmp_path: Path):
    from xdoj.workflows import organize_workspace

    store = WorkspaceStore(tmp_path)
    store.save_state(
        WorkspaceState(
            active_contest_id=20,
            problem_index={"101": 10, "102": 10, "201": 20},
        )
    )
    (tmp_path / "101.cpp").write_text("// p101\n", encoding="utf-8")
    (tmp_path / "102.cpp").write_text("// p102 flat\n", encoding="utf-8")
    (tmp_path / "201.cpp").write_text("// p201\n", encoding="utf-8")
    (tmp_path / "999.cpp").write_text("// unknown\n", encoding="utf-8")
    (tmp_path / "notes.cpp").write_text("// non-numeric ignored\n", encoding="utf-8")

    # Pre-existing target for 102 must NOT be overwritten
    (tmp_path / "练习1-函数").mkdir()
    (tmp_path / "练习1-函数" / "102.cpp").write_text("// keep existing target\n", encoding="utf-8")

    client = FakeClient(
        [_contest(10, "练习1-函数"), _contest(20, "练习2-数组")],
        {10: [_prob(101, 10, "A"), _prob(102, 10, "B")], 20: [_prob(201, 20, "C")]},
    )

    # Dry run must not move any files
    plan = organize_workspace(store, client=client, dry_run=True)
    by_pid = {item.problem_id: item for item in plan}
    assert by_pid[101].status == "planned"
    assert by_pid[102].status == "skipped_exists"
    assert by_pid[201].status == "planned"
    assert by_pid[999].status == "skipped_unknown"
    assert (tmp_path / "101.cpp").exists()

    # Real run moves 101 and 201, preserves 102 target, leaves 999 and notes.cpp in place
    done = organize_workspace(store, client=client, dry_run=False)
    done_by_pid = {item.problem_id: item for item in done}
    assert done_by_pid[101].status == "moved"
    assert done_by_pid[201].status == "moved"
    assert done_by_pid[102].status == "skipped_exists"
    assert (tmp_path / "练习1-函数" / "101.cpp").read_text(encoding="utf-8") == "// p101\n"
    assert (tmp_path / "练习2-数组" / "201.cpp").read_text(encoding="utf-8") == "// p201\n"
    assert (tmp_path / "练习1-函数" / "102.cpp").read_text(encoding="utf-8") == "// keep existing target\n"
    assert (tmp_path / "102.cpp").exists()
    assert (tmp_path / "999.cpp").exists()
    assert (tmp_path / "notes.cpp").exists()
