from pathlib import Path

from helpers import make_simple_pdf
from xdoj.parsers import (
    decode_source_bytes,
    extract_pdf_text,
    generate_cpp_template,
    parse_samples_from_text,
    parse_submit_form,
    parse_user_info,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_user_info_from_contests_html():
    html = (FIXTURES / "contests.html").read_text(encoding="utf-8")
    name, uid = parse_user_info(html)
    assert name == "测试同学"
    assert uid == "20260000001"


def test_parse_submit_form_full_and_snippet():
    meta_full = parse_submit_form(
        (FIXTURES / "submit_full.html").read_text(encoding="utf-8")
    )
    assert meta_full.problem_id == 101
    assert meta_full.contest_id == 10
    assert meta_full.class_id == "CLASS-01"
    assert meta_full.solution_type == 0
    assert [lang.id for lang in meta_full.languages] == [2]

    meta_snip = parse_submit_form(
        (FIXTURES / "submit_snippet.html").read_text(encoding="utf-8")
    )
    assert meta_snip.problem_id == 102
    assert meta_snip.solution_type == 1


def test_extract_samples_from_pdf_and_multiformat_text():
    # Real pypdf roundtrip on a synthetic PDF with trailing spaces (mirroring Word PDF exports)
    pdf_bytes = make_simple_pdf(
        [
            "Prime Check",
            "Sample Input 1:",
            "3 ",
            "Sample Output 1:",
            "YES ",
            "Sample Input 2:",
            "10",
            "Sample Output 2:",
            "NO ",
        ]
    )
    s_pdf = parse_samples_from_text(extract_pdf_text(pdf_bytes))
    assert len(s_pdf) == 2
    assert s_pdf[0].input_text == "3\n"
    assert s_pdf[0].expected_output == "YES\n"
    assert s_pdf[1].input_text == "10\n"
    assert s_pdf[1].expected_output == "NO\n"

    # Chinese numbered, main-function, and inline multi-line headings
    zh_main = "主函数输入样例\n5\n主函数输出样例\n0.625000\n提示\n使用 double。\n"
    s_main = parse_samples_from_text(zh_main)
    assert len(s_main) == 1
    assert s_main[0].input_text == "5\n"
    assert s_main[0].expected_output == "0.625000\n"

    zh_inline = "输入示例：10\n输出示例：4\n   2 3 5 7 \n"
    s_inline = parse_samples_from_text(zh_inline)
    assert len(s_inline) == 1
    assert s_inline[0].input_text == "10\n"
    assert s_inline[0].expected_output == "4\n2 3 5 7\n"


def test_parse_pdf_no_samples_returns_empty_without_crash():
    assert parse_samples_from_text("问题描述：请实现一个排序函数。\n提示：无。") == []
    assert extract_pdf_text(b"not a pdf") == ""


def test_decode_source_bytes_gbk_fallback():
    raw = "// 中文注释\r\nint main() { return 0; }\r\n".encode("gb18030")
    decoded = decode_source_bytes(raw)
    assert "中文注释" in decoded
    assert "\r" not in decoded


def test_generate_cpp_template_full_and_snippet():
    full_tpl = generate_cpp_template(101, "素数判定", solution_type=0)
    assert "int main()" in full_tpl

    main_cpp = (FIXTURES / "main_snippet.cpp").read_text(encoding="utf-8")
    snippet_tpl = generate_cpp_template(102, "递归计算", solution_type=1, main_cpp=main_cpp)
    assert "double compute(int n)" in snippet_tpl
    assert "int main()" not in snippet_tpl

    multi_main = (
        "struct Node { int x; };\n"
        "int f(int a);\n"
        "int g(int b);\n"
        "int main(){return 0;}"
    )
    multi_tpl = generate_cpp_template(999, "多函数", solution_type=1, main_cpp=multi_main)
    assert "int f(int a);" in multi_tpl
    assert "int g(int b);" in multi_tpl


def test_sample_parser_ignores_prose_and_matches_pointer_prototype():
    text = (
        "问题描述：\n"
        "输入样例中的数都是正整数，输出样例按升序排列。\n"
        "输入样例 1：\n"
        "5\n"
        "输出样例 1：\n"
        "10\n"
    )
    samples = parse_samples_from_text(text)
    assert len(samples) == 1
    assert samples[0].input_text == "5\n"
    assert samples[0].expected_output == "10\n"

    ptr_main = "#include <stdio.h>\nint *fun(int *a, int n);\nint main(){return 0;}\n"
    tpl = generate_cpp_template(801, "指针函数", solution_type=1, main_cpp=ptr_main)
    assert "int *fun(int *a, int n) {" in tpl


def test_generate_cpp_template_embeds_statement_comment_and_escapes_block_close():
    tpl = generate_cpp_template(
        101,
        "素数判定",
        solution_type=0,
        statement_text="问题描述：\n判断素数 /* 注意边界 */\n输入样例 1：\n3\n",
    )
    assert "/*" in tpl and "*/" in tpl
    assert "判断素数 /* 注意边界 * /" in tpl
    assert "输入样例 1：" in tpl
    assert "int main()" in tpl
    # Only one closing */ for the comment block
    assert tpl.count("*/") == 1

    tpl_empty = generate_cpp_template(101, "素数判定", solution_type=0, statement_text="   \n")
    assert "/*" not in tpl_empty


def test_sample_parser_handles_nested_subheaders_chinese_numerals_and_kangxi_radicals():
    # Nested parent header ("输入样例") + sub-headers ("样例 1 输入", "样例 2 输入")
    nested = (
        "输入样例\n"
        "样例 1 输入\n"
        "[(d+f)*{}2]\n"
        "样例 2 输入\n"
        "[(2+3))\n"
        "输出样例\n"
        "样例 1 输出\n"
        "yes\n"
        "样例 2 输出\n"
        "no\n"
    )
    s_nested = parse_samples_from_text(nested)
    assert len(s_nested) == 2
    assert s_nested[0].input_text == "[(d+f)*{}2]\n"
    assert s_nested[0].expected_output == "yes\n"
    assert s_nested[1].input_text == "[(2+3))\n"
    assert s_nested[1].expected_output == "no\n"

    # Chinese numeral suffixes ("输入样例一：", "输出样例一：")
    zh_nums = (
        "输入样例一：123\n"
        "输出样例一：123\n"
        "输入样例二：-456\n"
        "输出样例二：-456\n"
    )
    s_zh = parse_samples_from_text(zh_nums)
    assert len(s_zh) == 2
    assert s_zh[0].input_text == "123\n"
    assert s_zh[1].expected_output == "-456\n"

    # Kangxi radical U+2F0A ("输⼊样例" instead of "输入样例")
    kangxi = (
        "输\u2f0a样例\n"
        "样例 1 输\u2f0a\n"
        "2 2\n"
        "输出样例\n"
        "样例 1 输出\n"
        "1 2 3 4\n"
    )
    s_kx = parse_samples_from_text(kangxi)
    assert len(s_kx) == 1
    assert s_kx[0].input_text == "2 2\n"
    assert s_kx[0].expected_output == "1 2 3 4\n"


def test_sample_parser_strips_trailing_chinese_notes_and_preserves_fullwidth_inline():
    annotated = (
        "输入样例一：123（整数）\n"
        "输出样例一：123（字符串）\n"
        "输入样例二：-456 (整数)\n"
        "输出样例二：-456（字符串）\n"
    )
    s_ann = parse_samples_from_text(annotated)
    assert len(s_ann) == 2
    assert s_ann[0].input_text == "123\n"
    assert s_ann[0].expected_output == "123\n"
    assert s_ann[1].input_text == "-456\n"
    assert s_ann[1].expected_output == "-456\n"

    # Full-width punctuation and Chinese text with parens must NOT be corrupted by NFKC or stripped
    fullwidth_zh = (
        "输入样例：你好，世界\n"
        "输出样例：结果（共3项）\n"
    )
    s_fw = parse_samples_from_text(fullwidth_zh)
    assert len(s_fw) == 1
    assert s_fw[0].input_text == "你好，世界\n"
    assert s_fw[0].expected_output == "结果（共3项）\n"

    # ASCII parentheses without Chinese characters remain untouched
    ascii_parens = (
        "输入样例：(1+2)*3\n"
        "输出样例：9 (ok)\n"
    )
    s_asc = parse_samples_from_text(ascii_parens)
    assert len(s_asc) == 1
    assert s_asc[0].input_text == "(1+2)*3\n"
    assert s_asc[0].expected_output == "9 (ok)\n"
