"""HTML, PDF statement, sample, and main.cpp parsers for XDOJ."""

from __future__ import annotations

import io
import re
import unicodedata

from bs4 import BeautifulSoup
from pypdf import PdfReader

from xdoj.models import LanguageOption, SampleCase, SubmitFormMeta

_ZH_NUM = r"(?:\d+|[一二三四五六七八九十]+)"

_SAMPLE_HEADER_RE = re.compile(
    r"^\s*(?:"
    rf"(?P<zh_prefix>主函数\s*)?(?P<zh_kind>输入|输出)\s*(?:样例|示例)\s*(?P<zh_num>{_ZH_NUM})?"
    r"|"
    rf"(?:样例|示例)\s*(?P<zh_mid_num>{_ZH_NUM})?\s*(?P<zh_rev_kind>输入|输出)\s*(?P<zh_rev_num>{_ZH_NUM})?"
    r"|"
    r"Sample\s+(?P<en_kind>Input|Output)\s*(?P<en_num>\d*)"
    r")(?:\s*[:：]\s*|\s+|\s*$)(?P<inline>.*)$",
    re.IGNORECASE,
)

_STOP_SECTION_RE = re.compile(
    r"^\s*(?:提示|说明|数据范围|注意|样例说明|样例解释|来源|Hint|Note|Explanation|Constraints?)\s*[:：]?.*$",
    re.IGNORECASE,
)

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

_TRAILING_ZH_NOTE_RE = re.compile(
    r"^(?P<data>.+?)\s*[（(][^()（）]*[\u4e00-\u9fff][^()（）]*[）)]\s*$"
)

_FUNC_PROTO_RE = re.compile(
    r"^\s*(?:extern\s+)?(?:static\s+)?(?:inline\s+)?"
    r"[A-Za-z_][\w\s\*&:<>]*?(?:\s+|\s*[\*&]+\s*)[A-Za-z_]\w*\s*\([^;{}]*\)\s*;\s*$"
)


def _normalize_kangxi_radicals(text: str) -> str:
    """Normalize CJK/Kangxi radicals (e.g. U+2F0A '⼊' -> '入') without altering full-width punctuation."""
    return "".join(
        unicodedata.normalize("NFKC", ch) if "\u2e80" <= ch <= "\u2fd5" else ch
        for ch in text
    )


def _strip_trailing_zh_annotation(line: str) -> str:
    """Strip PDF author notes like '123（整数）' / '-456（字符串）' appended to non-Chinese sample data."""
    m = _TRAILING_ZH_NOTE_RE.match(line)
    if not m:
        return line
    data = m.group("data").rstrip()
    if not data or _CJK_CHAR_RE.search(data):
        return line
    return data


def parse_user_info(contests_html: str) -> tuple[str, str]:
    """Extract (user_name, user_id) from XDOJ navbar <span class='user-info'>."""
    soup = BeautifulSoup(contests_html, "html.parser")
    span = soup.find("span", class_="user-info")
    if span is None:
        raise ValueError("未在页面中找到用户信息（可能未登录或页面结构已变更）")
    smalls = [s.get_text(strip=True) for s in span.find_all("small") if s.get_text(strip=True)]
    if len(smalls) >= 2:
        return smalls[0], smalls[1]
    if len(smalls) == 1:
        return smalls[0], smalls[0]
    raise ValueError("未能从页面用户信息中解析学号")


def parse_submit_form(submit_html: str) -> SubmitFormMeta:
    """Parse hidden inputs, authoritative solutionType, and language options from team/submit.do."""
    soup = BeautifulSoup(submit_html, "html.parser")
    form = soup.find("form", id="submit_form")
    if form is None:
        raise ValueError("未在提交页中找到 submit_form 表单")

    def _hidden(name: str, default: str = "") -> str:
        inp = form.find("input", {"name": name})
        if inp is None:
            return default
        return str(inp.get("value", default)).strip()

    problem_id = int(_hidden("problemId"))
    contest_id = int(_hidden("contestId"))
    user_id = _hidden("userId")
    class_id = _hidden("classId")

    # submit.do JSP leaves hidden input solutionType="0" and overrides it in inline JS:
    #   var solutionTypeVal='1'; $("#solutionType").val(solutionTypeVal);
    script_match = re.search(r"solutionTypeVal\s*=\s*['\"]?(\d+)['\"]?", submit_html)
    if script_match:
        solution_type = int(script_match.group(1))
    else:
        solution_type = int(_hidden("solutionType", "0"))

    languages: list[LanguageOption] = []
    select = form.find("select", id="languageId")
    if select is not None:
        for opt in select.find_all("option"):
            val = str(opt.get("value", "")).strip()
            if not val:
                continue
            try:
                lang_id = int(val)
            except ValueError:
                continue
            languages.append(LanguageOption(id=lang_id, name=opt.get_text(strip=True)))

    return SubmitFormMeta(
        problem_id=problem_id,
        contest_id=contest_id,
        user_id=user_id,
        class_id=class_id,
        solution_type=solution_type,
        languages=languages,
    )


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract UTF-8 text from a PDF byte buffer, returning '' on unreadable inputs."""
    if not pdf_bytes:
        return ""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = [(page.extract_text() or "") for page in reader.pages]
        text = "\n".join(pages)
        return text.replace("\r\n", "\n").replace("\r", "\n")
    except Exception:
        return ""


def _clean_sample_block(lines: list[str], had_inline: bool) -> str:
    """Trim leading/trailing empty lines and normalize PDF visual alignment indentation."""
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    if had_inline:
        # When an inline header like "输出示例：4\n   2 3 5 7" is visually aligned in Word/PDF,
        # strip common/visual leading spaces from continuation lines and PDF trailing-space artifacts.
        cleaned = [lines[0].strip()] + [ln.strip() for ln in lines[1:]]
    else:
        non_empty = [ln for ln in lines if ln.strip()]
        min_indent = min(len(ln) - len(ln.lstrip(" ")) for ln in non_empty) if non_empty else 0
        cleaned = [
            (ln[min_indent:] if len(ln) >= min_indent else ln).rstrip()
            for ln in lines
        ]
    cleaned = [_strip_trailing_zh_annotation(ln) for ln in cleaned]
    return "\n".join(cleaned) + "\n"


def parse_samples_from_text(text: str) -> list[SampleCase]:
    """Parse (input, output) sample pairs from extracted XDOJ PDF text."""
    if not text.strip():
        return []

    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sections: list[tuple[str, str, list[str], bool]] = []
    current: tuple[str, str, list[str], bool] | None = None

    for line in raw_lines:
        # Normalize Kangxi radicals (e.g. U+2F0A '⼊' -> '入') without altering full-width punctuation
        norm_line = _normalize_kangxi_radicals(line)
        m = _SAMPLE_HEADER_RE.match(norm_line)
        if m:
            if current is not None:
                sections.append(current)
            if m.group("zh_kind"):
                kind = "input" if m.group("zh_kind") == "输入" else "output"
                num = m.group("zh_num") or ""
            elif m.group("zh_rev_kind"):
                kind = "input" if m.group("zh_rev_kind") == "输入" else "output"
                num = m.group("zh_mid_num") or m.group("zh_rev_num") or ""
            else:
                kind = "input" if m.group("en_kind").lower() == "input" else "output"
                num = m.group("en_num") or ""
            inline = m.group("inline").strip()
            buf = [inline] if inline else []
            current = (kind, num, buf, bool(inline))
            continue

        if current is not None:
            if _STOP_SECTION_RE.match(norm_line):
                sections.append(current)
                current = None
            else:
                current[2].append(line)

    if current is not None:
        sections.append(current)

    inputs: list[str] = []
    outputs: list[str] = []
    for kind, _num, buf, had_inline in sections:
        cleaned = _clean_sample_block(list(buf), had_inline)
        if not cleaned:
            # Skip empty wrapper headings such as "输入样例\n样例 1 输入\n..."
            continue
        if kind == "input":
            inputs.append(cleaned)
        else:
            outputs.append(cleaned)

    pair_count = min(len(inputs), len(outputs))
    return [
        SampleCase(index=i + 1, input_text=inputs[i], expected_output=outputs[i])
        for i in range(pair_count)
    ]


def decode_source_bytes(raw: bytes) -> str:
    """Decode C/C++ source bytes trying UTF-8 first, falling back to GB18030."""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _extract_non_main_prototypes(main_cpp: str) -> list[str]:
    """Extract top-level function prototypes declared before main() in main.cpp."""
    before_main = re.split(r"\bint\s+main\s*\(", main_cpp, maxsplit=1)[0]
    prototypes: list[str] = []
    for raw_line in before_main.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if _FUNC_PROTO_RE.match(line) and not re.search(r"\bmain\s*\(", line):
            prototypes.append(line)
    return prototypes


def _format_statement_comment(statement_text: str | None) -> str:
    """Wrap extracted problem statement text in a foldable C++ block comment safely."""
    if not statement_text or not statement_text.strip():
        return ""
    lines = [ln.rstrip() for ln in statement_text.strip().splitlines()]
    body = "\n".join(lines)
    while "*/" in body:
        body = body.replace("*/", "* /")
    return f"/*\n{body}\n*/\n"


def generate_cpp_template(
    problem_id: int,
    title: str,
    solution_type: int,
    main_cpp: str | None = None,
    statement_text: str | None = None,
) -> str:
    """Generate an initial .cpp starter template for full-program or function-snippet problems."""
    header = f"// XDOJ Problem {problem_id}: {title}\n"
    comment_block = _format_statement_comment(statement_text)
    if solution_type == 1:
        prototypes = _extract_non_main_prototypes(main_cpp or "")
        if len(prototypes) == 1:
            sig = prototypes[0].rstrip(";").strip()
            return (
                header
                + "// 题型：程序片段（仅提交函数实现，无需写 main 函数）\n"
                + comment_block
                + "\n#include <stdio.h>\n\n"
                + f"{sig} {{\n"
                + "    // TODO: implement\n"
                + "}\n"
            )
        hints = ""
        if prototypes:
            hints = "// main.cpp 中的函数声明：\n" + "".join(
                f"//   {p}\n" for p in prototypes
            )
        return (
            header
            + "// 题型：程序片段（仅提交函数实现，无需写 main 函数）\n"
            + hints
            + comment_block
            + "\n#include <stdio.h>\n\n"
            + "// TODO: 在此实现题目要求的函数\n"
        )

    return (
        header
        + comment_block
        + ("\n" if comment_block else "")
        + "#include <iostream>\n"
        + "using namespace std;\n\n"
        + "int main() {\n"
        + "    ios::sync_with_stdio(false);\n"
        + "    cin.tie(nullptr);\n\n"
        + "    return 0;\n"
        + "}\n"
    )
