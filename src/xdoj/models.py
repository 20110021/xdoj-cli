"""Typed data models for XDOJ CLI."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

DEFAULT_BASE_URL = "http://47.92.139.74/xdoj-ssm"


@dataclass
class SessionConfig:
    base_url: str = DEFAULT_BASE_URL
    jsessionid: str = ""
    user_id: str = ""
    user_name: str = ""
    class_id: str = ""
    saved_user_id: str = ""
    saved_password: str = ""
    compiler: str = "g++"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionConfig:
        return cls(
            base_url=str(data.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
            jsessionid=str(data.get("jsessionid") or ""),
            user_id=str(data.get("user_id") or ""),
            user_name=str(data.get("user_name") or ""),
            class_id=str(data.get("class_id") or ""),
            saved_user_id=str(data.get("saved_user_id") or ""),
            saved_password=str(data.get("saved_password") or ""),
            compiler=str(data.get("compiler") or "g++"),
        )


@dataclass
class LanguageOption:
    id: int
    name: str
    compile_cmdline: str = ""


@dataclass
class Contest:
    id: int
    title: str
    running: bool
    started: bool
    start_time: str
    end_time: str
    languages: list[LanguageOption] = field(default_factory=list)


@dataclass
class ComparisonFlags:
    ignore_case: bool = False
    ignore_empty_line: bool = False
    ignore_line_edges: bool = False
    collapse_spaces: bool = False

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ComparisonFlags:
        return cls(
            ignore_case=bool(data.get("ignore_case", False)),
            ignore_empty_line=bool(data.get("ignore_empty_line", False)),
            ignore_line_edges=bool(data.get("ignore_line_edges", False)),
            collapse_spaces=bool(data.get("collapse_spaces", False)),
        )


@dataclass
class ProblemMeta:
    id: int
    contest_id: int
    title: str
    solution_type: int
    time_limit: float
    memory_limit: int
    difficulty: int
    accepted: bool
    flags: ComparisonFlags = field(default_factory=ComparisonFlags)
    contest_title: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "contest_id": self.contest_id,
            "title": self.title,
            "solution_type": self.solution_type,
            "time_limit": self.time_limit,
            "memory_limit": self.memory_limit,
            "difficulty": self.difficulty,
            "accepted": self.accepted,
            "flags": self.flags.to_dict(),
            "contest_title": self.contest_title,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProblemMeta:
        return cls(
            id=int(data["id"]),
            contest_id=int(data["contest_id"]),
            title=str(data.get("title") or ""),
            solution_type=int(data.get("solution_type", 0)),
            time_limit=float(data.get("time_limit", 1.0)),
            memory_limit=int(data.get("memory_limit", 100)),
            difficulty=int(data.get("difficulty", 0)),
            accepted=bool(data.get("accepted", False)),
            flags=ComparisonFlags.from_dict(data.get("flags") or {}),
            contest_title=str(data.get("contest_title") or ""),
        )


@dataclass
class SampleCase:
    index: int
    input_text: str
    expected_output: str


@dataclass
class SubmitFormMeta:
    problem_id: int
    contest_id: int
    user_id: str
    class_id: str
    solution_type: int
    languages: list[LanguageOption] = field(default_factory=list)


@dataclass
class SubmissionRecord:
    id: int
    contest_id: int
    problem_id: int
    judgement: int
    judgement_text: str
    points: float
    submit_time: str
    language_name: str
    preprocess_result: int = 0


@dataclass
class JudgeDetail:
    id: int
    judgement: int
    judgement_text: str
    points: float
    compile_output: str


@dataclass
class JudgeRun:
    id: int
    testcase_id: int
    description: str
    run_time_ms: int
    memory_kb: int
    result_code: int

    @property
    def passed(self) -> bool:
        return self.result_code == 1

    @property
    def result_text(self) -> str:
        labels = {
            0: "EXECUTE_CORRECT",
            1: "正确",
            2: "错误",
            3: "输出超限",
            4: "超时",
            5: "运行时错误",
            6: "格式错误",
        }
        return labels.get(self.result_code, f"未知({self.result_code})")


@dataclass
class WorkspaceState:
    active_contest_id: int | None = None
    problem_index: dict[str, int] = field(default_factory=dict)
    contest_titles: dict[str, str] = field(default_factory=dict)
    contest_dirs: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_contest_id": self.active_contest_id,
            "problem_index": dict(self.problem_index),
            "contest_titles": dict(self.contest_titles),
            "contest_dirs": dict(self.contest_dirs),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkspaceState:
        raw_cid = data.get("active_contest_id")
        cid = int(raw_cid) if raw_cid is not None else None
        raw_idx = data.get("problem_index") or {}
        idx = {str(k): int(v) for k, v in raw_idx.items()}
        raw_titles = data.get("contest_titles") or {}
        titles = {str(k): str(v) for k, v in raw_titles.items()}
        raw_dirs = data.get("contest_dirs") or {}
        dirs = {str(k): str(v) for k, v in raw_dirs.items()}
        return cls(
            active_contest_id=cid,
            problem_index=idx,
            contest_titles=titles,
            contest_dirs=dirs,
        )
