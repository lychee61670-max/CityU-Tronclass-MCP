"""Regression coverage for table redaction in both URP academic parsers."""

import pytest

from cityu_tronclass_mcp.urp_academic import parse_thesis_plan_html
from cityu_tronclass_mcp.urp_records import parse_study_map_html


def _check_table(rows: str, expected: list[list[str]]) -> None:
    html = f"<body><table>{rows}</table></body>"
    assert parse_study_map_html(html)["tables"] == [expected]
    assert parse_thesis_plan_html(html)["tables"] == [
        {"headers": expected[0], "rows": expected[1:]}
    ]


@pytest.mark.parametrize(
    ("first", "name", "email"),
    [("備註", "中文姓名", "聯絡電郵"), ("備註", "姓名（中文）", "常用電郵地址"), ("學號", "中文姓名", "聯絡電郵")],
)
def test_blank_first_form_value_preserves_th_td_pairs_with_unfamiliar_labels(first, name, email):
    _check_table(
        f"""
        <tr><th>{first}</th><td></td></tr>
        <tr><th>口試委員</th><td>待定</td></tr>
        <tr><th>{name}</th><td>陳大文</td></tr>
        <tr><th>{email}</th><td>chan@example.org</td></tr>
        """,
        [[first, ""], ["口試委員", "待定"], [name, "<redacted>"], [email, "<redacted>"]],
    )


def test_empty_operation_column_does_not_turn_row_headers_into_vertical_pairs():
    _check_table(
        """
        <tr><th>姓名</th><td></td></tr>
        <tr><th>陳大文</th><td>查閱</td></tr>
        <tr><th>電郵確認</th><td>查看</td></tr>
        """,
        [["姓名", ""], ["<redacted>", "查閱"], ["<redacted>", "查看"]],
    )


@pytest.mark.parametrize("span", ["0", "9"])
def test_rowspan_stops_at_each_row_group(span):
    _check_table(
        f"""
        <thead><tr><th rowspan="{span}">課程</th><th>姓名</th><th>學分</th></tr></thead>
        <tbody>
          <tr><td rowspan="{span}">Math</td><td>陳大文</td><td>3</td></tr>
          <tr><td>李小明</td><td>2</td></tr>
        </tbody>
        <tbody><tr><td rowspan="{span}">Art</td><td>張三</td><td>1</td></tr></tbody>
        <tfoot><tr><td>Music</td><td>李四</td><td>3</td></tr></tfoot>
        """,
        [
            ["課程", "姓名", "學分"],
            ["Math", "<redacted>", "3"],
            ["<redacted>", "2"],
            ["Art", "<redacted>", "1"],
            ["Music", "<redacted>", "3"],
        ],
    )


def test_grouped_td_subheaders_recognize_compound_sensitive_labels():
    _check_table(
        """
        <tr><th rowspan="2">課程</th><th colspan="2">資料</th></tr>
        <tr><td>中文姓名</td><td>常用電郵</td></tr>
        <tr><td>Math</td><td>陳大文</td><td>chan@example.org</td></tr>
        """,
        [
            ["課程", "資料"],
            ["中文姓名", "常用電郵"],
            ["Math", "<redacted>", "<redacted>"],
        ],
    )


def test_header_rowspan_retains_third_header_level_after_unmerged_row():
    _check_table(
        """
        <tr><th rowspan="3">課程</th><th colspan="2">資料</th></tr>
        <tr><th>基本</th><th>聯絡</th></tr>
        <tr><th>姓名</th><th>電郵</th></tr>
        <tr><td>Math</td><td>陳大文</td><td>chan@example.org</td></tr>
        """,
        [
            ["課程", "資料"],
            ["基本", "聯絡"],
            ["姓名", "電郵"],
            ["Math", "<redacted>", "<redacted>"],
        ],
    )


@pytest.mark.parametrize("course_first", [True, False])
def test_merged_data_beside_a_rowspan_is_not_a_banner(course_first):
    course = '<td rowspan="2">Math</td>'
    person = "<td>陳大文</td><td>chan@example.org</td>"
    header = ["課程", "姓名", "電郵"] if course_first else ["姓名", "電郵", "課程"]
    _check_table(
        f"""
        <tr>{"".join(f"<th>{title}</th>" for title in header)}</tr>
        <tr>{course + person if course_first else person + course}</tr>
        <tr><td colspan="2">李小明 / lee@example.org</td></tr>
        <tr><td colspan="3">下一組</td></tr>
        """,
        [
            header,
            ["Math", "<redacted>", "<redacted>"] if course_first else ["<redacted>", "<redacted>", "Math"],
            ["<redacted>"],
            ["下一組"],
        ],
    )


@pytest.mark.parametrize("blank", ["", "<td></td>", "<td> </td><td></td>"])
def test_empty_rows_count_towards_rowspan_without_being_returned(blank):
    _check_table(
        f"""
        <tr><th>課程</th><th>姓名</th><th>學分</th></tr>
        <tr><td rowspan="2">Math</td><td>陳大文</td><td>3</td></tr>
        <tr>{blank}</tr>
        <tr><td>Art</td><td>李小明</td><td>2</td></tr>
        """,
        [["課程", "姓名", "學分"], ["Math", "<redacted>", "3"], ["Art", "<redacted>", "2"]],
    )


def test_study_map_placeholder_counts_towards_rowspan():
    result = parse_study_map_html(
        """
        <body><table>
        <tr><th>課程</th><th>姓名</th><th>學分</th></tr>
        <tr><td rowspan="2">Math</td><td>陳大文</td><td>3</td></tr>
        <tr><td colspan="2">培養方案尚未發佈</td></tr>
        <tr><td>Art</td><td>李小明</td><td>2</td></tr>
        </table></body>
        """
    )
    assert result["tables"] == [
        [["課程", "姓名", "學分"], ["Math", "<redacted>", "3"], ["Art", "<redacted>", "2"]]
    ]


def test_study_map_blank_row_before_a_single_column_header():
    result = parse_study_map_html(
        "<body><table><tr></tr><tr><th>姓名</th></tr><tr><td>陳大文</td></tr></table></body>"
    )
    assert result["tables"] == [[["姓名"], ["<redacted>"]]]


@pytest.mark.parametrize("text", ["", "培養方案尚未發佈"])
def test_study_map_hidden_row_can_also_start_a_rowspan(text):
    result = parse_study_map_html(
        f"""
        <body><table>
        <tr><th>課程</th><th>姓名</th><th>學分</th></tr>
        <tr><td rowspan="2">{text}</td></tr>
        <tr><td>陳大文</td><td>3</td></tr>
        </table></body>
        """
    )
    assert result["tables"] == [[["課程", "姓名", "學分"], ["<redacted>", "3"]]]
