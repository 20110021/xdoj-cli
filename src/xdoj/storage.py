"""Session config (~/.config/xdoj/session.json) and workspace (.xdoj/) storage."""

from __future__ import annotations

import json
import os
from pathlib import Path

from xdoj.models import ProblemMeta, SampleCase, SessionConfig, WorkspaceState

DEFAULT_SESSION_PATH = Path.home() / ".config" / "xdoj" / "session.json"


def _write_json_atomic(path: Path, payload: dict, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if mode is not None:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
        finally:
            os.chmod(tmp_path, mode)
    else:
        tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    if mode is not None:
        os.chmod(path, mode)


def _env_base_url() -> str:
    return os.environ.get("XDOJ_BASE_URL", "").strip().rstrip("/")


def load_session(path: Path = DEFAULT_SESSION_PATH) -> SessionConfig:
    env_url = _env_base_url()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg = SessionConfig.from_dict(data)
                if env_url and not data.get("base_url"):
                    cfg.base_url = env_url
                return cfg
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass
    cfg = SessionConfig()
    if env_url:
        cfg.base_url = env_url
    return cfg


def save_session(cfg: SessionConfig, path: Path = DEFAULT_SESSION_PATH) -> None:
    _write_json_atomic(path, cfg.to_dict(), mode=0o600)


def clear_session(path: Path = DEFAULT_SESSION_PATH) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


class WorkspaceStore:
    """Manages workspace-local .xdoj/ state, problem cache, samples, and build artifacts."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.xdoj_dir = root / ".xdoj"

    @property
    def state_path(self) -> Path:
        return self.xdoj_dir / "state.json"

    def build_dir(self) -> Path:
        path = self.xdoj_dir / "build"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def problem_dir(self, problem_id: int) -> Path:
        path = self.xdoj_dir / "problems" / str(problem_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def samples_dir(self, problem_id: int) -> Path:
        path = self.problem_dir(problem_id) / "samples"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def load_state(self) -> WorkspaceState:
        if not self.state_path.exists():
            return WorkspaceState()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return WorkspaceState()
            return WorkspaceState.from_dict(data)
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            return WorkspaceState()

    def save_state(self, state: WorkspaceState) -> None:
        _write_json_atomic(self.state_path, state.to_dict())

    def save_problem_meta(self, meta: ProblemMeta) -> None:
        meta_path = self.problem_dir(meta.id) / "meta.json"
        _write_json_atomic(meta_path, meta.to_dict())

    def load_problem_meta(self, problem_id: int) -> ProblemMeta | None:
        meta_path = self.xdoj_dir / "problems" / str(problem_id) / "meta.json"
        if not meta_path.exists():
            return None
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return None
            return ProblemMeta.from_dict(data)
        except (OSError, json.JSONDecodeError, KeyError, ValueError, TypeError):
            return None

    def save_samples(self, problem_id: int, samples: list[SampleCase]) -> None:
        if not samples:
            return
        sdir = self.samples_dir(problem_id)
        for old in sdir.glob("*"):
            if old.is_file():
                old.unlink()
        for sample in samples:
            (sdir / f"{sample.index}.in").write_text(
                sample.input_text, encoding="utf-8"
            )
            (sdir / f"{sample.index}.out").write_text(
                sample.expected_output, encoding="utf-8"
            )

    def load_samples(self, problem_id: int) -> list[SampleCase]:
        sdir = self.xdoj_dir / "problems" / str(problem_id) / "samples"
        if not sdir.exists():
            return []

        def _sort_key(p: Path) -> tuple[int, str]:
            try:
                return (int(p.stem), p.stem)
            except ValueError:
                return (10**9, p.stem)

        cases: list[SampleCase] = []
        for in_file in sorted(sdir.glob("*.in"), key=_sort_key):
            out_file = in_file.with_suffix(".out")
            if not out_file.exists():
                continue
            try:
                idx = int(in_file.stem)
            except ValueError:
                idx = len(cases) + 1
            cases.append(
                SampleCase(
                    index=idx,
                    input_text=in_file.read_text(encoding="utf-8"),
                    expected_output=out_file.read_text(encoding="utf-8"),
                )
            )
        return cases
