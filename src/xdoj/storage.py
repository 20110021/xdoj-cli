"""Session config (~/.config/xdoj/session.json) and workspace (.xdoj/) storage."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from xdoj.models import ProblemMeta, SampleCase, SessionConfig, WorkspaceState

DEFAULT_SESSION_PATH = Path.home() / ".config" / "xdoj" / "session.json"

_FORBIDDEN_DIR_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_contest_dirname(title: str, contest_id: int) -> str:
    """Turn a contest title into a safe cross-platform directory name."""
    cleaned = _FORBIDDEN_DIR_CHARS_RE.sub("_", title.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    if not cleaned:
        return f"contest-{contest_id}"
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        return f"{cleaned}-{contest_id}"
    return cleaned


def find_workspace_root(start: Path | None = None, max_depth: int = 2) -> Path:
    """Locate the workspace root containing .xdoj/ by walking up at most max_depth parents."""
    cwd = (start or Path.cwd()).resolve()
    home = Path.home().resolve()
    cur = cwd
    for depth in range(max_depth + 1):
        if (cur / ".xdoj").is_dir():
            return cur
        if cur == cur.parent or cur == home:
            break
        cur = cur.parent
    return cwd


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
    try:
        if path.exists():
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

    def register_contest_dir(self, contest_id: int, title: str) -> str:
        """Record contest title and assign a unique folder name (appending -<id> on collision)."""
        state = self.load_state()
        cid_key = str(contest_id)
        if title:
            state.contest_titles[cid_key] = title

        existing = state.contest_dirs.get(cid_key)
        base = sanitize_contest_dirname(title, contest_id)
        if existing and not title:
            return existing

        # Check whether another contest already claimed `base` (case-insensitive for macOS/Windows)
        claimed_by_other = any(
            k != cid_key and v.lower() == base.lower()
            for k, v in state.contest_dirs.items()
        )
        chosen = f"{base}-{contest_id}" if claimed_by_other else base
        state.contest_dirs[cid_key] = chosen
        self.save_state(state)
        return chosen

    def contest_dirname(self, contest_id: int) -> str | None:
        state = self.load_state()
        cid_key = str(contest_id)
        if cid_key in state.contest_dirs:
            return state.contest_dirs[cid_key]
        title = state.contest_titles.get(cid_key)
        if title:
            return self.register_contest_dir(contest_id, title)
        return None

    def preferred_source_path(
        self, problem_id: int, contest_id: int | None = None
    ) -> Path:
        """Return <root>/<contest_dir>/<pid>.cpp when contest folder is known, else <root>/<pid>.cpp."""
        cid = contest_id
        if cid is None:
            meta = self.load_problem_meta(problem_id)
            if meta is not None:
                cid = meta.contest_id
            else:
                cid = self.load_state().problem_index.get(str(problem_id))
        if cid is not None:
            dirname = self.contest_dirname(cid)
            if dirname:
                return self.root / dirname / f"{problem_id}.cpp"
        return self.root / f"{problem_id}.cpp"

    def find_existing_source_path(
        self,
        problem_id: int,
        contest_id: int | None = None,
        cwd: Path | None = None,
    ) -> Path:
        """Locate an existing <pid>.cpp checking contest folder, cwd, then legacy root."""
        preferred = self.preferred_source_path(problem_id, contest_id=contest_id)
        if preferred.exists():
            return preferred
        if cwd is not None:
            cwd_candidate = cwd / f"{problem_id}.cpp"
            if cwd_candidate.exists():
                return cwd_candidate
        legacy_flat = self.root / f"{problem_id}.cpp"
        if legacy_flat.exists():
            return legacy_flat
        return preferred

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
