from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from helpers import BASE_URL
from xdoj.client import AuthError, MultiDeviceLoginError, SubmitError, XDOJClient
from xdoj.models import LanguageOption, SessionConfig, SubmitFormMeta

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_client_requires_base_url():
    with pytest.raises(AuthError, match="XDOJ_BASE_URL"):
        XDOJClient(SessionConfig(base_url=""))


def test_login_success_and_error_codes():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/xdoj-ssm/user/login.do":
            body = parse_qs(req.content.decode("utf-8"))
            uid = body.get("userId", [""])[0]
            if uid == "ok":
                return httpx.Response(
                    200,
                    json={"error": 0, "userType": 0},
                    headers={"Set-Cookie": "JSESSIONID=NEW_SESS_1; Path=/xdoj-ssm; HttpOnly"},
                )
            if uid == "bad":
                return httpx.Response(200, json={"error": 1})
            if uid == "other_device":
                return httpx.Response(200, json={"error": 3})
        if req.url.path == "/xdoj-ssm/team/contests.do":
            assert "JSESSIONID=NEW_SESS_1" in req.headers.get("cookie", "")
            return httpx.Response(200, text=_fixture_text("contests.html"))
        return httpx.Response(404)

    updates: list[SessionConfig] = []
    client = XDOJClient(
        SessionConfig(base_url=BASE_URL),
        on_session_update=updates.append,
        transport=httpx.MockTransport(handler),
    )
    cfg = client.login("ok", "pw123", save_password=True)
    assert cfg.jsessionid == "NEW_SESS_1"
    assert cfg.user_name == "测试同学"
    assert cfg.user_id == "20260000001"
    assert cfg.saved_user_id == "ok"
    assert cfg.saved_password == "pw123"
    assert len(updates) == 1

    with pytest.raises(AuthError):
        client.login("bad", "wrong")

    with pytest.raises(MultiDeviceLoginError):
        client.login("other_device", "pw123")


def test_verify_cookie_parses_user_info_and_fallback_uid():
    def handler(req: httpx.Request) -> httpx.Response:
        cookie = req.headers.get("cookie", "")
        if "GOOD" in cookie:
            return httpx.Response(200, text=_fixture_text("contests.html"))
        if "MINIMAL" in cookie:
            return httpx.Response(200, text="<html><body>no user-info</body></html>")
        return httpx.Response(302, headers={"Location": "/xdoj-ssm/"})

    client = XDOJClient(
        SessionConfig(base_url=BASE_URL), transport=httpx.MockTransport(handler)
    )
    cfg = client.verify_cookie("JSESSIONID=GOOD")
    assert cfg.jsessionid == "GOOD"
    assert cfg.user_id == "20260000001"
    assert cfg.user_name == "测试同学"

    cfg2 = client.verify_cookie("MINIMAL", fallback_user_id="20269999999")
    assert cfg2.user_id == "20269999999"

    with pytest.raises(AuthError):
        client.verify_cookie("EXPIRED")


def test_list_contests_and_problems_uses_jqgrid_params():
    seen_queries: list[dict[str, list[str]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/xdoj-ssm/contest/list.do":
            return httpx.Response(200, text=_fixture_text("contest_list.json"))
        if req.url.path == "/xdoj-ssm/contest/problems.do":
            seen_queries.append(parse_qs(req.url.query.decode("utf-8")))
            return httpx.Response(200, text=_fixture_text("contest_problems.json"))
        return httpx.Response(404)

    cfg = SessionConfig(base_url=BASE_URL, jsessionid="S1", user_id="20260000001")
    client = XDOJClient(cfg, transport=httpx.MockTransport(handler))
    contests = client.list_contests()
    assert len(contests) == 2
    assert contests[0].id == 10
    assert contests[0].title == "练习1-函数基础"

    problems = client.list_problems(10)
    assert len(problems) == 2
    assert problems[0].id == 101 and problems[0].solution_type == 0 and problems[0].accepted
    assert problems[1].id == 102 and problems[1].solution_type == 1
    assert seen_queries[0]["_search"] == ["false"]
    assert seen_queries[0]["sord"] == ["asc"]
    assert seen_queries[0]["contestId"] == ["10"]


def test_submit_solution_full_program_and_snippet_payloads(tmp_path: Path):
    captured: list[bytes] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/xdoj-ssm/submission/submit.do":
            captured.append(req.content)
            if b"FAIL_ME" in req.content:
                return httpx.Response(200, json={"code": 1, "info": "提交太频繁"})
            return httpx.Response(200, json={"code": 0, "info": "提交成功"})
        return httpx.Response(404)

    client = XDOJClient(
        SessionConfig(base_url=BASE_URL, jsessionid="S1", user_id="20260000001"),
        transport=httpx.MockTransport(handler),
    )

    f101 = tmp_path / "101.cpp"
    f101.write_text("int main(){return 0;}\n", encoding="utf-8")
    meta0 = SubmitFormMeta(
        problem_id=101,
        contest_id=10,
        user_id="20260000001",
        class_id="CLASS-01",
        solution_type=0,
        languages=[LanguageOption(2, "GNU C/C++")],
    )
    info0 = client.submit_solution(meta0, f101)
    assert info0 == "提交成功"
    assert b'name="sourceFile"; filename="101.cpp"' in captured[0]
    assert b"int main(){return 0;}" in captured[0]

    f102 = tmp_path / "102.cpp"
    f102.write_text("double compute(int n){return 1;}\n", encoding="utf-8")
    meta1 = SubmitFormMeta(
        problem_id=102,
        contest_id=10,
        user_id="20260000001",
        class_id="CLASS-01",
        solution_type=1,
        languages=[LanguageOption(2, "GNU C/C++")],
    )
    info1 = client.submit_solution(meta1, f102)
    assert info1 == "提交成功"
    assert b'name="sourceCode"' in captured[1]
    assert b'name="sourceFile"; filename=""' in captured[1]
    assert b"double compute(int n){return 1;}" in captured[1]

    f_fail = tmp_path / "fail.cpp"
    f_fail.write_text("// FAIL_ME\n", encoding="utf-8")
    with pytest.raises(SubmitError, match="提交太频繁"):
        client.submit_solution(meta0, f_fail)


def test_results_judge_details_and_runs_parsing():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/xdoj-ssm/submission/results.do":
            return httpx.Response(200, text=_fixture_text("results.json"))
        if req.url.path == "/xdoj-ssm/submission/listJudge.do":
            return httpx.Response(
                200,
                json={
                    "totalCount": 1,
                    "totalpages": 1,
                    "page": 1,
                    "data": [
                        {
                            "id": 9001,
                            "judgement": 3,
                            "judgementText": "编译错误",
                            "points": 0.0,
                            "compileOutputStr": "101.cpp:3:1: error: expected ';'",
                        }
                    ],
                },
            )
        if req.url.path == "/xdoj-ssm/submission/listJudgeRunBySubmissionId.do":
            return httpx.Response(200, text=_fixture_text("runs.json"))
        return httpx.Response(404)

    client = XDOJClient(
        SessionConfig(base_url=BASE_URL, jsessionid="S1", user_id="20260000001"),
        transport=httpx.MockTransport(handler),
    )
    results = client.list_results(10)
    assert len(results) == 2
    assert results[0].id == 1002
    assert results[0].judgement == 2

    judges = client.list_judge_details(1002)
    assert len(judges) == 1
    assert "expected ';'" in judges[0].compile_output

    runs = client.list_judge_runs(1002)
    assert len(runs) == 2
    assert runs[0].memory_kb == 76
    assert runs[0].result_code == 6
    assert runs[0].result_text == "格式错误"
    assert not runs[0].passed
    assert runs[1].passed


def test_auto_relogin_restores_contest_and_replays_request():
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        cookie = req.headers.get("cookie", "")
        if req.url.path == "/xdoj-ssm/user/login.do":
            return httpx.Response(
                200,
                json={"error": 0, "userType": 0},
                headers={"Set-Cookie": "JSESSIONID=FRESH_99; Path=/xdoj-ssm; HttpOnly"},
            )
        if "FRESH_99" not in cookie:
            return httpx.Response(302, headers={"Location": "/xdoj-ssm/"})
        if req.url.path == "/xdoj-ssm/team/selectContest.do":
            return httpx.Response(200, json={"code": 0, "info": "success"})
        if req.url.path == "/xdoj-ssm/team/submit.do":
            assert "POST /xdoj-ssm/team/selectContest.do" in calls
            return httpx.Response(200, text=_fixture_text("submit_full.html"))
        return httpx.Response(404)

    updated: list[SessionConfig] = []
    cfg = SessionConfig(
        base_url=BASE_URL,
        jsessionid="STALE_01",
        user_id="20260000001",
        saved_user_id="20260000001",
        saved_password="pw",
    )
    client = XDOJClient(
        cfg, on_session_update=updated.append, transport=httpx.MockTransport(handler)
    )
    meta = client.get_submit_form_meta(10, 101)
    assert meta.problem_id == 101
    assert meta.class_id == "CLASS-01"
    assert updated[-1].jsessionid == "FRESH_99"


def test_auto_relogin_stops_on_error_3_without_loop():
    login_attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal login_attempts
        if req.url.path == "/xdoj-ssm/user/login.do":
            login_attempts += 1
            return httpx.Response(200, json={"error": 3})
        return httpx.Response(302, headers={"Location": "/xdoj-ssm/"})

    cfg = SessionConfig(
        base_url=BASE_URL,
        jsessionid="STALE",
        user_id="20260000001",
        saved_user_id="20260000001",
        saved_password="pw",
    )
    client = XDOJClient(cfg, transport=httpx.MockTransport(handler))
    with pytest.raises(MultiDeviceLoginError, match="--cookie"):
        client.list_contests()
    assert login_attempts == 1

    cfg_no_pw = SessionConfig(base_url=BASE_URL, jsessionid="STALE", user_id="20260000001")
    client_no_pw = XDOJClient(cfg_no_pw, transport=httpx.MockTransport(handler))
    with pytest.raises(AuthError):
        client_no_pw.list_contests()
    assert login_attempts == 1


def test_verify_cookie_clears_stale_saved_credentials():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/xdoj-ssm/team/contests.do":
            return httpx.Response(200, text=_fixture_text("contests.html"))
        if req.url.path == "/xdoj-ssm/contest/list.do":
            return httpx.Response(302, headers={"Location": "/xdoj-ssm/;jsessionid=OLD"})
        raise AssertionError(f"Unexpected request {req.url.path}")

    cfg = SessionConfig(
        base_url=BASE_URL,
        jsessionid="OLD",
        user_id="20260000001",
        class_id="OLD-CLASS",
        saved_user_id="20260000001",
        saved_password="secret",
    )
    client = XDOJClient(cfg, transport=httpx.MockTransport(handler))
    updated = client.verify_cookie("NEW_COOKIE")
    assert updated.saved_user_id == ""
    assert updated.saved_password == ""
    assert updated.class_id == ""
    with pytest.raises(AuthError):
        client.list_contests()


def test_client_handles_json_null_numeric_fields():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/xdoj-ssm/submission/results.do":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": 800,
                            "contestId": 10,
                            "problemId": 101,
                            "judgement": 0,
                            "judgementText": None,
                            "points": None,
                            "submitTime": None,
                            "language": None,
                            "preprocessResult": None,
                        }
                    ]
                },
            )
        if req.url.path == "/xdoj-ssm/submission/listJudgeRunBySubmissionId.do":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": 1,
                            "testcaseId": None,
                            "testcaseDescription": None,
                            "runTime": None,
                            "memory": None,
                            "result": None,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    client = XDOJClient(
        SessionConfig(base_url=BASE_URL, jsessionid="S1", user_id="20260000001"),
        transport=httpx.MockTransport(handler),
    )
    res = client.list_results(10)
    assert res[0].points == 0.0
    assert res[0].preprocess_result == 0
    runs = client.list_judge_runs(800)
    assert runs[0].run_time_ms == 0
    assert runs[0].memory_kb == 0


def test_http_500_on_contest_endpoint_recovers_via_select_contest():
    selected = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal selected
        if req.url.path == "/xdoj-ssm/team/selectContest.do":
            selected = True
            return httpx.Response(200, json={"code": 0, "info": "success"})
        if req.url.path == "/xdoj-ssm/contest/problems.do":
            if not selected:
                return httpx.Response(500, text="ClassCastException")
            return httpx.Response(200, text=_fixture_text("contest_problems.json"))
        return httpx.Response(404)

    cfg = SessionConfig(base_url=BASE_URL, jsessionid="S1", user_id="20260000001")
    client = XDOJClient(cfg, transport=httpx.MockTransport(handler))
    problems = client.list_problems(10)
    assert selected is True
    assert len(problems) == 2
    assert problems[0].id == 101
