"""HTTP client for XDOJ (xdoj-ssm) with transparent 302 auto-relogin."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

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
from xdoj.parsers import decode_source_bytes, parse_submit_form, parse_user_info


class XDOJError(Exception):
    """Base error for XDOJ operations."""


class AuthError(XDOJError):
    """Raised when authentication fails or the session has expired."""


class MultiDeviceLoginError(AuthError):
    """Raised when XDOJ reports login error-3 (already logged in on another device)."""


class SubmitError(XDOJError):
    """Raised when code submission is rejected by XDOJ."""


_JSESSION_RE = re.compile(r"JSESSIONID=([^;,\s]+)")


def _extract_jsessionid(resp: httpx.Response) -> str:
    cookie_val = resp.cookies.get("JSESSIONID")
    if cookie_val:
        return cookie_val
    for hdr in resp.headers.get_list("set-cookie"):
        m = _JSESSION_RE.search(hdr)
        if m:
            return m.group(1)
    return ""


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def _build_multipart_body(
    fields: dict[str, str],
    file_field: tuple[str, str, bytes, str],
) -> tuple[bytes, str]:
    """Build multipart/form-data preserving explicit filename="" for empty file inputs."""
    boundary = f"----xdojBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8")
        )
        chunks.append(val.encode("utf-8"))
        chunks.append(b"\r\n")

    fname_key, filename, raw_bytes, content_type = file_field
    chunks.append(f"--{boundary}\r\n".encode("ascii"))
    chunks.append(
        f'Content-Disposition: form-data; name="{fname_key}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
    )
    chunks.append(raw_bytes)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _is_login_redirect(resp: httpx.Response) -> bool:
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("location", "")
        clean_loc = loc.split("?", 1)[0].split(";", 1)[0].rstrip("/")
        if (
            not clean_loc
            or clean_loc.endswith("/xdoj-ssm")
            or clean_loc.endswith("/index.jsp")
            or "login" in clean_loc.lower()
        ):
            return True
    if resp.status_code == 200:
        ctype = resp.headers.get("content-type", "").lower()
        if (not ctype or "html" in ctype or "text/" in ctype) and (
            "<title>Login Page - XDOJ</title>" in resp.text[:1024]
        ):
            return True
    return False


class XDOJClient:
    """Client for interacting with XDOJ SSM endpoints."""

    def __init__(
        self,
        session: SessionConfig,
        on_session_update: Callable[[SessionConfig], None] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        if not session.base_url.strip():
            raise AuthError(
                "尚未配置 XDOJ 地址，请运行 `xdoj login --base-url <地址>` 或设置环境变量 `XDOJ_BASE_URL`。"
            )
        self.session = session
        self._on_session_update = on_session_update
        self._active_contest_id: int | None = None
        self._http = httpx.Client(
            base_url=session.base_url.rstrip("/"),
            follow_redirects=False,
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> XDOJClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _notify_session_update(self) -> None:
        if self._on_session_update is not None:
            self._on_session_update(self.session)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs: dict[str, str] = {"Accept-Language": "zh-CN,zh;q=0.9"}
        if self.session.jsessionid:
            hdrs["Cookie"] = f"JSESSIONID={self.session.jsessionid}"
        if extra:
            hdrs.update(extra)
        return hdrs

    def _perform_login_post(self, user_id: str, password: str) -> str:
        self._http.cookies.clear()
        resp = self._http.post(
            "/user/login.do",
            data={
                "userId": user_id,
                "password": password,
                "preferLanguage": "zh_CN",
            },
            headers={"Accept-Language": "zh-CN,zh;q=0.9"},
        )
        if resp.status_code != 200:
            raise AuthError(f"登录接口异常：HTTP {resp.status_code}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise AuthError("登录接口未返回有效 JSON") from exc

        err = int(payload.get("error", -1))
        if err == 0:
            jsid = _extract_jsessionid(resp)
            if not jsid:
                # Some servers issue JSESSIONID on an initial GET before POST; probe root if needed
                init_resp = self._http.get("/")
                jsid = _extract_jsessionid(init_resp)
            if not jsid:
                raise AuthError("登录成功但未收到 JSESSIONID Cookie")
            return jsid
        if err == 1:
            raise AuthError("用户名或密码错误")
        if err == 2:
            raise AuthError("该计算机已登录其他用户（login error-2）")
        if err == 3:
            raise MultiDeviceLoginError(
                "账号已在其他计算机登录（login error-3）。"
                "如需与浏览器共用会话，请改用 `xdoj login --cookie <JSESSIONID>`。"
            )
        raise AuthError(f"登录失败（error={err}）")

    def login(
        self, user_id: str, password: str, save_password: bool = True
    ) -> SessionConfig:
        jsid = self._perform_login_post(user_id, password)
        self.session.jsessionid = jsid
        if save_password:
            self.session.saved_user_id = user_id
            self.session.saved_password = password
        else:
            self.session.saved_user_id = ""
            self.session.saved_password = ""

        # Fetch contests.do to populate user_name & confirmed user_id
        resp = self._http.get("/team/contests.do", headers=self._headers())
        if _is_login_redirect(resp) or resp.status_code != 200:
            self.session.user_id = user_id
        else:
            try:
                uname, uid = parse_user_info(resp.text)
                self.session.user_name = uname
                self.session.user_id = uid
            except ValueError:
                self.session.user_id = user_id

        self._notify_session_update()
        return self.session

    def verify_cookie(
        self, jsessionid: str, fallback_user_id: str = ""
    ) -> SessionConfig:
        raw_cookie = jsessionid.strip()
        if raw_cookie.upper().startswith("JSESSIONID="):
            raw_cookie = raw_cookie.split("=", 1)[1].strip()
        self.session.jsessionid = raw_cookie
        self.session.saved_user_id = ""
        self.session.saved_password = ""
        self.session.class_id = ""
        self.session.user_name = ""
        resp = self._http.get("/team/contests.do", headers=self._headers())
        if _is_login_redirect(resp):
            raise AuthError("提供的 JSESSIONID 无效或已过期，请重新登录。")
        if resp.status_code != 200:
            raise AuthError(f"校验会话失败：HTTP {resp.status_code}")

        try:
            uname, uid = parse_user_info(resp.text)
            self.session.user_name = uname
            self.session.user_id = uid
        except ValueError as exc:
            if fallback_user_id:
                self.session.user_id = fallback_user_id.strip()
            else:
                raise AuthError(
                    "会话有效但未能从页面解析学号，请补充 `--user-id <学号>`。"
                ) from exc

        self._notify_session_update()
        return self.session

    def _relogin_and_restore(self, contest_id: int | None, skip_select: bool) -> None:
        if not (self.session.saved_user_id and self.session.saved_password):
            raise AuthError("会话已过期，请重新运行 `xdoj login` 登录。")
        jsid = self._perform_login_post(
            self.session.saved_user_id, self.session.saved_password
        )
        self.session.jsessionid = jsid
        self._notify_session_update()

        target_cid = contest_id if contest_id is not None else self._active_contest_id
        if target_cid is not None and not skip_select:
            sel_resp = self._http.post(
                "/team/selectContest.do",
                data={"contestId": str(target_cid)},
                headers=self._headers(),
            )
            if sel_resp.status_code != 200:
                raise XDOJError(
                    f"自动续登后恢复练习 {target_cid} 失败：HTTP {sel_resp.status_code}"
                )
            self._active_contest_id = target_cid

    def _request(
        self,
        method: str,
        path: str,
        *,
        contest_id: int | None = None,
        allow_relogin: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        if not self.session.jsessionid and not (
            self.session.saved_user_id and self.session.saved_password
        ):
            raise AuthError("尚未登录，请先运行 `xdoj login`。")

        # If no cookie yet but credentials are saved, log in proactively
        if not self.session.jsessionid and allow_relogin:
            self._relogin_and_restore(
                contest_id=contest_id, skip_select=(path == "/team/selectContest.do")
            )

        extra_headers = kwargs.pop("headers", None)
        resp = self._http.request(
            method, path, headers=self._headers(extra_headers), **kwargs
        )
        if _is_login_redirect(resp):
            if not allow_relogin:
                raise AuthError("会话已过期，请重新运行 `xdoj login` 登录。")
            self._relogin_and_restore(
                contest_id=contest_id, skip_select=(path == "/team/selectContest.do")
            )
            resp = self._http.request(
                method, path, headers=self._headers(extra_headers), **kwargs
            )
            if _is_login_redirect(resp):
                raise AuthError("自动续登后仍被重定向至登录页，请手动 `xdoj login`。")

        if (
            resp.status_code == 500
            and contest_id is not None
            and allow_relogin
            and path != "/team/selectContest.do"
        ):
            # XDOJ throws HTTP 500 (ClassCastException / NullPointerException) on contest-scoped
            # endpoints when the Tomcat session hasn't selected a contest yet (or expired without 302).
            # Calling select_contest() restores the contest context and triggers 302 auto-relogin if needed.
            self.select_contest(contest_id)
            resp = self._http.request(
                method, path, headers=self._headers(extra_headers), **kwargs
            )
            if _is_login_redirect(resp):
                raise AuthError("会话已过期，请重新运行 `xdoj login` 登录。")

        if resp.status_code >= 400:
            raise XDOJError(f"请求 {path} 失败：HTTP {resp.status_code}")
        return resp

    def list_contests(self, rows: int = 100) -> list[Contest]:
        resp = self._request(
            "POST",
            "/contest/list.do",
            data={"page": "1", "rows": str(rows)},
        )
        payload = resp.json()
        contests: list[Contest] = []
        for item in payload.get("data") or []:
            langs = [
                LanguageOption(
                    id=int(lang["id"]),
                    name=str(lang.get("name") or ""),
                    compile_cmdline=str(lang.get("compileCmdline") or ""),
                )
                for lang in (item.get("languages") or [])
            ]
            contests.append(
                Contest(
                    id=int(item["id"]),
                    title=str(item.get("title") or ""),
                    running=bool(item.get("running", False)),
                    started=bool(item.get("started", False)),
                    start_time=str(item.get("startTime") or ""),
                    end_time=str(item.get("endTime") or ""),
                    languages=langs,
                )
            )
        return contests

    def select_contest(self, contest_id: int) -> None:
        resp = self._request(
            "POST",
            "/team/selectContest.do",
            contest_id=contest_id,
            data={"contestId": str(contest_id)},
        )
        payload = resp.json()
        if int(payload.get("code", -1)) != 0:
            raise XDOJError(f"切换练习 {contest_id} 失败：{payload.get('info', payload)}")
        self._active_contest_id = contest_id

    def list_problems(self, contest_id: int, rows: int = 200) -> list[ProblemMeta]:
        if not self.session.user_id:
            raise AuthError("缺少 user_id，请重新执行 `xdoj login`。")
        resp = self._request(
            "GET",
            "/contest/problems.do",
            contest_id=contest_id,
            params={
                "contestId": str(contest_id),
                "userId": self.session.user_id,
                "_search": "false",
                "rows": str(rows),
                "page": "1",
                "sidx": "",
                "sord": "asc",
            },
        )
        payload = resp.json()
        problems: list[ProblemMeta] = []
        for item in payload.get("data") or []:
            flags = ComparisonFlags(
                ignore_case=bool(item.get("ignoreCase", False)),
                ignore_empty_line=bool(item.get("ignoreEmptyLine", False)),
                ignore_line_edges=bool(
                    item.get("ignoreLineLeadingAndTailingSpace", False)
                ),
                collapse_spaces=bool(item.get("reserveOneSpaceBetweenData", False)),
            )
            problems.append(
                ProblemMeta(
                    id=_as_int(item.get("id")),
                    contest_id=contest_id,
                    title=str(item.get("title") or ""),
                    solution_type=_as_int(item.get("solutionType"), 0),
                    time_limit=_as_float(item.get("timeLimit"), 1.0),
                    memory_limit=_as_int(item.get("memoryLimit"), 100),
                    difficulty=_as_int(item.get("difficulty"), 0),
                    accepted=_as_int(item.get("userAcceptCount"), 0) > 0,
                    flags=flags,
                )
            )
        return problems

    def download_problem_pdf(self, problem_id: int) -> bytes:
        resp = self._request(
            "GET",
            "/problem/downloadTextFile.do",
            params={"problemId": str(problem_id)},
        )
        return resp.content

    def download_main_program(self, problem_id: int) -> str:
        resp = self._request(
            "GET",
            "/problem/downloadMainProgram.do",
            params={"problemId": str(problem_id)},
        )
        return decode_source_bytes(resp.content)

    def get_submit_form_meta(self, contest_id: int, problem_id: int) -> SubmitFormMeta:
        self.select_contest(contest_id)
        resp = self._request(
            "GET",
            "/team/submit.do",
            contest_id=contest_id,
            params={"problemId": str(problem_id)},
        )
        meta = parse_submit_form(resp.text)
        if meta.class_id and meta.class_id != self.session.class_id:
            self.session.class_id = meta.class_id
            self._notify_session_update()
        return meta

    def submit_solution(
        self,
        meta: SubmitFormMeta,
        source_path: Path,
        language_id: int | None = None,
    ) -> str:
        chosen_lang = language_id
        if chosen_lang is None:
            chosen_lang = meta.languages[0].id if meta.languages else 2

        form_data: dict[str, str] = {
            "solutionType": str(meta.solution_type),
            "contestId": str(meta.contest_id),
            "userId": meta.user_id or self.session.user_id,
            "classId": meta.class_id or self.session.class_id,
            "problemId": str(meta.problem_id),
            "languageId": str(chosen_lang),
        }

        if meta.solution_type == 1:
            code_text = decode_source_bytes(source_path.read_bytes())
            form_data["sourceCode"] = code_text
            body, content_type = _build_multipart_body(
                form_data, ("sourceFile", "", b"", "application/octet-stream")
            )
            resp = self._request(
                "POST",
                "/submission/submit.do",
                contest_id=meta.contest_id,
                content=body,
                headers={"Content-Type": content_type},
            )
        else:
            raw_bytes = source_path.read_bytes()
            body, content_type = _build_multipart_body(
                form_data, ("sourceFile", source_path.name, raw_bytes, "text/plain")
            )
            resp = self._request(
                "POST",
                "/submission/submit.do",
                contest_id=meta.contest_id,
                content=body,
                headers={"Content-Type": content_type},
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise SubmitError(f"提交接口未返回有效 JSON：{resp.text[:200]}") from exc

        code = int(payload.get("code", -1))
        info = str(payload.get("info") or "")
        if code != 0:
            raise SubmitError(f"提交被拒绝（code={code}）：{info or payload}")
        return info or "提交成功"

    def list_results(
        self, contest_id: int, rows: int = 20
    ) -> list[SubmissionRecord]:
        if not self.session.user_id:
            raise AuthError("缺少 user_id，请重新执行 `xdoj login`。")
        resp = self._request(
            "POST",
            "/submission/results.do",
            contest_id=contest_id,
            params={"contestId": str(contest_id), "userId": self.session.user_id},
            data={
                "_search": "false",
                "rows": str(rows),
                "page": "1",
                "sidx": "",
                "sord": "desc",
            },
        )
        payload = resp.json()
        records: list[SubmissionRecord] = []
        for item in payload.get("data") or []:
            lang_obj = item.get("language") or {}
            records.append(
                SubmissionRecord(
                    id=_as_int(item.get("id")),
                    contest_id=_as_int(item.get("contestId"), contest_id),
                    problem_id=_as_int(item.get("problemId"), 0),
                    judgement=_as_int(item.get("judgement"), 0),
                    judgement_text=str(item.get("judgementText") or ""),
                    points=_as_float(item.get("points"), 0.0),
                    submit_time=str(item.get("submitTime") or ""),
                    language_name=str(lang_obj.get("name") or ""),
                    preprocess_result=_as_int(item.get("preprocessResult"), 0),
                )
            )
        return records

    def list_judge_details(self, submission_id: int) -> list[JudgeDetail]:
        resp = self._request(
            "GET",
            "/submission/listJudge.do",
            params={
                "submissionId": str(submission_id),
                "_search": "false",
                "rows": "5",
                "page": "1",
                "sidx": "",
                "sord": "asc",
            },
        )
        payload = resp.json()
        details: list[JudgeDetail] = []
        for item in payload.get("data") or []:
            details.append(
                JudgeDetail(
                    id=_as_int(item.get("id")),
                    judgement=_as_int(item.get("judgement"), 0),
                    judgement_text=str(item.get("judgementText") or ""),
                    points=_as_float(item.get("points"), 0.0),
                    compile_output=str(item.get("compileOutputStr") or ""),
                )
            )
        return details

    def list_judge_runs(self, submission_id: int) -> list[JudgeRun]:
        resp = self._request(
            "GET",
            "/submission/listJudgeRunBySubmissionId.do",
            params={
                "submissionId": str(submission_id),
                "_search": "false",
                "rows": "100",
                "page": "1",
                "sidx": "",
                "sord": "asc",
            },
        )
        payload = resp.json()
        runs: list[JudgeRun] = []
        for item in payload.get("data") or []:
            runs.append(
                JudgeRun(
                    id=_as_int(item.get("id")),
                    testcase_id=_as_int(item.get("testcaseId"), 0),
                    description=str(item.get("testcaseDescription") or ""),
                    run_time_ms=_as_int(item.get("runTime"), 0),
                    memory_kb=_as_int(item.get("memory"), 0),
                    result_code=_as_int(item.get("result"), 0),
                )
            )
        return runs
