import os
import stat
from pathlib import Path

from helpers import BASE_URL
from xdoj.models import (
    ComparisonFlags,
    ProblemMeta,
    SampleCase,
    SessionConfig,
    WorkspaceState,
)
from xdoj.storage import WorkspaceStore, clear_session, load_session, save_session


def test_session_roundtrip_and_0600_permissions(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("XDOJ_BASE_URL", raising=False)
    session_file = tmp_path / "xdoj" / "session.json"
    cfg = SessionConfig(
        base_url=BASE_URL,
        jsessionid="ABC123",
        user_id="20260000001",
        user_name="测试同学",
        class_id="CLASS-01",
        saved_user_id="20260000001",
        saved_password="secret",
    )
    save_session(cfg, session_file)
    mode = stat.S_IMODE(os.stat(session_file).st_mode)
    assert mode == 0o600
    loaded = load_session(session_file)
    assert loaded == cfg

    clear_session(session_file)
    assert not session_file.exists()
    default_cfg = load_session(session_file)
    assert default_cfg.jsessionid == ""
    assert default_cfg.base_url == "http://47.92.139.74/xdoj-ssm"

    # XDOJ_BASE_URL env var overrides default when session file does not exist
    monkeypatch.setenv("XDOJ_BASE_URL", f"{BASE_URL}/")
    env_cfg = load_session(session_file)
    assert env_cfg.base_url == BASE_URL


def test_corrupted_session_file_falls_back_to_defaults(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("XDOJ_BASE_URL", raising=False)
    session_file = tmp_path / "session.json"
    session_file.write_text("{not valid json", encoding="utf-8")
    loaded = load_session(session_file)
    assert loaded.jsessionid == ""


def test_workspace_store_meta_state_and_samples(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    state = WorkspaceState(active_contest_id=10, problem_index={"101": 10, "102": 10})
    store.save_state(state)
    assert store.load_state() == state

    meta = ProblemMeta(
        id=101,
        contest_id=10,
        title="素数判定",
        solution_type=0,
        time_limit=1.0,
        memory_limit=100,
        difficulty=1,
        accepted=True,
        flags=ComparisonFlags(ignore_case=False, ignore_empty_line=True),
    )
    store.save_problem_meta(meta)
    assert store.load_problem_meta(101) == meta
    assert store.load_problem_meta(9999) is None

    samples = [SampleCase(1, "3\n", "YES\n"), SampleCase(2, "10\n", "NO\n")]
    store.save_samples(101, samples)
    assert store.load_samples(101) == samples
    assert (
        tmp_path / ".xdoj" / "problems" / "101" / "samples" / "1.in"
    ).read_text(encoding="utf-8") == "3\n"


def test_save_samples_empty_preserves_existing_manual_samples(tmp_path: Path):
    store = WorkspaceStore(tmp_path)
    manual = [SampleCase(1, "42\n", "84\n")]
    store.save_samples(105, manual)
    store.save_samples(105, [])
    assert store.load_samples(105) == manual


def test_contest_dir_sanitization_collision_and_upward_root_discovery(tmp_path: Path):
    from xdoj.storage import find_workspace_root, sanitize_contest_dirname

    assert sanitize_contest_dirname("练习5-函数", 630) == "练习5-函数"
    assert sanitize_contest_dirname('A/B:C*?"<>|  .', 99) == "A_B_C"
    assert sanitize_contest_dirname("   ...", 99) == "contest-99"

    store = WorkspaceStore(tmp_path)
    d1 = store.register_contest_dir(10, "练习1-基础")
    d2 = store.register_contest_dir(20, "练习1-基础")
    assert d1 == "练习1-基础"
    assert d2 == "练习1-基础-20"
    assert store.contest_dirname(10) == "练习1-基础"
    assert store.contest_dirname(20) == "练习1-基础-20"

    # Upward discovery from contest subfolder finds workspace root containing .xdoj/
    sub = tmp_path / d1
    sub.mkdir()
    assert find_workspace_root(sub) == tmp_path
    assert find_workspace_root(tmp_path) == tmp_path

    # Preferred source path uses contest subfolder; falls back to legacy flat file if present
    assert store.preferred_source_path(101, contest_id=10) == sub / "101.cpp"
    flat = tmp_path / "101.cpp"
    flat.write_text("// flat\n", encoding="utf-8")
    assert store.find_existing_source_path(101, contest_id=10) == flat
    nested = sub / "101.cpp"
    nested.write_text("// nested\n", encoding="utf-8")
    assert store.find_existing_source_path(101, contest_id=10) == nested
