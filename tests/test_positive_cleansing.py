# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: tests/test_positive_cleansing.py
# 概要: POSITIVE連携CSV検査の設定、入力検証、エラー出力、タイムアウトおよびCLI動作を確認する。
# 単体テストに必要な標準ライブラリ、pytestおよび検査処理を読み込む。
from __future__ import annotations

import csv
import multiprocessing
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import pytest

import src.positive_data_cleansing as cleansing
from src.positive_data_cleansing import (
    AbortFile,
    ERROR_HEADER,
    JST,
    REPORT_HEADER,
    load_settings,
    load_spec,
    main,
    process_file,
    validate_rows,
)


# テスト共通の仕様定義、期待列数および基準データを準備する。
ROOT = Path(__file__).resolve().parents[1]
SPEC = load_spec(ROOT / "specs" / "positive_spec.yaml")
EXPECTED_COUNTS = {
    "H001": 31,
    "H005": 13,
    "H007": 5,
    "H008": 5,
    "H009": 6,
    "H034": 10,
    "M001": 68,
    "M011": 4,
    "M012": 4,
    "M014": 4,
}


# 各ファイルIDの正常データとCSVバイト列を生成する補助処理を定義する。
def valid_row(file_id: str) -> list[str]:
    spec = SPEC.files[file_id]
    values: dict[str, str] = {column.name: "" for column in spec.columns}
    values.update({
        "社員番号": "000001",
        "ユーザーID": "RC000001",
        "氏名": "楽天　太郎",
        "カナ氏名": "ﾗｸﾃﾝ ﾀﾛｳ",
        "性別": "1",
        "入社年月日": "2025/1/1",
        "退職フラグ": "0",
        "退職年月日": "",
        "兼務区分": "00",
        "在籍フラグ": "0",
        "発令日": "2026/1/1",
        "異動種類": "001",
        "部門ランク": "1",
        "部門コード": "部門",
        "所属コード": "500001",
        "役職": "A01",
        "社内資格": "01",
        "職掌": "001",
        "職種": "001",
        "滞留継続": "0",
        "上位組織コード": "500000",
        "部門名称": "テスト部門",
        "略称": "テスト",
        "コード": "001",
        "ランク": "1",
        "適用開始日": "2026/1/1",
        "開始日": "2026/1/1",
        "名称": "テスト名称",
    })
    return [values[column.name] for column in spec.columns]


def csv_bytes(rows: list[list[str]], line_ending: str = "\r\n") -> bytes:
    from io import StringIO

    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator=line_ending, quoting=csv.QUOTE_ALL)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def write_valid(path: Path, file_id: str, rows: Optional[list[list[str]]] = None) -> None:
    spec = SPEC.files[file_id]
    body = rows if rows is not None else [valid_row(file_id)]
    path.write_bytes(csv_bytes([[column.name for column in spec.columns], *body]))


def error_codes(errors):
    return [error.code for error in errors]


# 仕様定義とタイムアウト設定の妥当性を確認する。
def test_spec_has_all_ten_files_and_expected_columns():
    assert list(SPEC.files) == list(EXPECTED_COUNTS)
    assert {key: len(value.columns) for key, value in SPEC.files.items()} == EXPECTED_COUNTS


def test_default_settings_timeout_is_300_seconds():
    settings = load_settings(ROOT / "config" / "settings.ini")
    assert settings.file_timeout_seconds == 300


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_invalid_timeout_setting_is_rejected(tmp_path, value):
    path = tmp_path / "settings.ini"
    path.write_text(f"[execution]\nfile_timeout_seconds = {value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="E804"):
        load_settings(path)


# 全ファイルの正常行と、ヘッダー・項目・重複キーの各検査を確認する。
@pytest.mark.parametrize("file_id", EXPECTED_COUNTS)
def test_valid_row_for_every_file(file_id):
    spec = SPEC.files[file_id]
    header = [column.name for column in spec.columns]
    errors, input_count, error_rows = validate_rows([header, valid_row(file_id)], spec)
    assert errors == []
    assert (input_count, error_rows) == (1, 0)


def test_header_count_error():
    spec = SPEC.files["H007"]
    with pytest.raises(AbortFile) as caught:
        validate_rows([["社員番号"]], spec)
    assert caught.value.record.code == "E101"


def test_header_name_error():
    spec = SPEC.files["H007"]
    header = [column.name for column in spec.columns]
    header[2] = "誤った項目名"
    with pytest.raises(AbortFile) as caught:
        validate_rows([header], spec)
    assert caught.value.record.code == "E102"


def test_header_order_error():
    spec = SPEC.files["H007"]
    header = [column.name for column in spec.columns]
    header[1], header[2] = header[2], header[1]
    with pytest.raises(AbortFile) as caught:
        validate_rows([header], spec)
    assert caught.value.record.code == "E103"


def test_required_length_value_date_and_duplicate_errors():
    spec = SPEC.files["H005"]
    header = [column.name for column in spec.columns]
    row1 = valid_row("H005")
    row2 = valid_row("H005")
    row1[header.index("異動種類")] = "999"
    row1[header.index("発令日")] = "2026/2/30"
    row2[header.index("発令日")] = "2026/2/30"
    row1[header.index("所属コード")] = "123"
    row2[header.index("所属コード")] = "123"
    row1[header.index("部門コード")] = ""
    errors, _, error_rows = validate_rows([header, row1, row2], spec)
    assert {"E201", "E202", "E203", "E204"}.issubset(set(error_codes(errors)))
    assert error_rows == 2


def test_user_id_must_equal_rc_plus_employee_number():
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("ユーザーID")] = "RC999999"
    errors, _, _ = validate_rows([header, row], spec)
    assert any(error.code == "E203" and error.item_name == "ユーザーID" for error in errors)


def test_four_byte_character_is_rejected_from_name():
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("氏名")] = "楽😀　太郎"
    errors, _, _ = validate_rows([header, row], spec)
    assert any(error.code == "E203" and error.item_name == "氏名" for error in errors)


def test_h001_retirement_fields_except_type_and_benefit_start_are_blank_when_not_retired():
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    for item, value in {
        "退職年月日": "2026/1/1",
        "退職理由": "101",
        "退職先": "転職先",
    }.items():
        row = valid_row("H001")
        row[header.index(item)] = value
        errors, _, _ = validate_rows([header, row], spec)
        assert any(error.code == "E203" and error.item_name == item for error in errors)


@pytest.mark.parametrize(("value", "has_error"), [("2026/1/1", False), ("2026/2/30", True)])
def test_h001_retirement_benefit_start_is_optional_for_active_employee_and_validated_when_present(
    value, has_error
):
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職金起算日")] = value
    errors, _, _ = validate_rows([header, row], spec)
    actual = any(error.code == "E203" and error.item_name == "退職金起算日" for error in errors)
    assert actual is has_error


def test_h001_retirement_date_is_required_when_retired_but_other_fields_are_optional():
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職フラグ")] = "-1"
    errors, _, _ = validate_rows([header, row], spec)
    assert [(error.code, error.item_name) for error in errors] == [("E201", "退職年月日")]


@pytest.mark.parametrize(
    ("retirement_date", "has_error"),
    [("2026/2/30", True), ("2025/1/1", False), ("2024/12/31", True), ("2025/1/2", False)],
)
def test_h001_retirement_date_must_be_real_and_not_precede_hire_date(retirement_date, has_error):
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職フラグ")] = "-1"
    row[header.index("退職年月日")] = retirement_date
    errors, _, _ = validate_rows([header, row], spec)
    actual = any(error.code == "E203" and error.item_name == "退職年月日" for error in errors)
    assert actual is has_error


# 入社年月日の前日・同日・翌日を境界値として、退職日が同日以降なら正常であることを検査する。
@pytest.mark.parametrize(
    ("retirement_date", "has_error"),
    [("2024/12/31", True), ("2025/1/1", False), ("2025/1/2", False)],
)
def test_h001_retirement_date_hire_boundary_previous_same_next_day(retirement_date, has_error):
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職フラグ")] = "-1"
    row[header.index("退職年月日")] = retirement_date
    errors, _, _ = validate_rows([header, row], spec)
    retirement_errors = [error for error in errors if error.item_name == "退職年月日"]
    assert bool(retirement_errors) is has_error
    if has_error:
        assert [(error.code, error.message.split(": ")[-1]) for error in retirement_errors] == [
            ("E203", "入社年月日=2025/1/1以降の日付であること")
        ]


def test_h001_optional_retirement_fields_are_checked_only_when_present():
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職フラグ")] = "-1"
    row[header.index("退職年月日")] = "2025/1/2"
    assert validate_rows([header, row], spec)[0] == []
    row[header.index("退職区分")] = "99"
    row[header.index("退職理由")] = "999"
    row[header.index("退職金起算日")] = "2026/2/30"
    errors, _, _ = validate_rows([header, row], spec)
    assert {error.item_name for error in errors if error.code == "E203"} == {"退職区分", "退職理由", "退職金起算日"}


# 入社年月日は必須（空欄E201）、入力時は実在日付を検査する。
@pytest.mark.parametrize(("value", "expected"), [("", "E201"), ("2025/2/30", "E203"), ("2025/1/1", None)])
def test_h001_hire_date_is_required_and_must_be_real_date(value, expected):
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("入社年月日")] = value
    errors, _, _ = validate_rows([header, row], spec)
    actual = [error.code for error in errors if error.item_name == "入社年月日"]
    assert actual == ([] if expected is None else [expected])


# 退職フラグ×退職年月日：0は未設定、-1は必須かつ入社年月日以降（同日可）。
@pytest.mark.parametrize(
    ("flag", "retirement_date", "expected"),
    [
        ("0", "", None),
        ("0", "2026/1/1", "E203"),
        ("-1", "", "E201"),
        ("-1", "2025/1/1", None),
        ("-1", "2024/12/31", "E203"),
    ],
)
def test_h001_retirement_flag_and_retirement_date_matrix(flag, retirement_date, expected):
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職フラグ")] = flag
    row[header.index("退職年月日")] = retirement_date
    errors, _, _ = validate_rows([header, row], spec)
    actual = [error.code for error in errors if error.item_name == "退職年月日"]
    assert actual == ([] if expected is None else [expected])


# 退職区分は退職フラグにかかわらず任意、入力時のみ許容値01～09を検査する。
@pytest.mark.parametrize(
    ("flag", "retirement_date", "retirement_type", "expected"),
    [
        ("0", "", "", None),
        ("0", "", "01", None),
        ("0", "", "99", "E203"),
        ("-1", "2025/1/2", "", None),
        ("-1", "2025/1/2", "09", None),
        ("-1", "2025/1/2", "10", "E203"),
        ("-1", "2025/1/2", "123", "E202"),
    ],
)
def test_h001_retirement_type_is_optional_regardless_of_flag(flag, retirement_date, retirement_type, expected):
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    row[header.index("退職フラグ")] = flag
    row[header.index("退職年月日")] = retirement_date
    row[header.index("退職区分")] = retirement_type
    errors, _, _ = validate_rows([header, row], spec)
    actual = [error.code for error in errors if error.item_name == "退職区分"]
    assert actual == ([] if expected is None else [expected])


@pytest.mark.parametrize("value", [str(number) for number in range(10)] + [f"{number:02d}" for number in range(16)])
def test_h005_concurrent_assignment_code_accepts_0_through_9_and_00_through_15(value):
    spec = SPEC.files["H005"]
    header = [column.name for column in spec.columns]
    row = valid_row("H005")
    row[header.index("兼務区分")] = value
    assert validate_rows([header, row], spec)[0] == []


@pytest.mark.parametrize("value", ["-1", "16", "99", "A", "000"])
def test_h005_concurrent_assignment_code_rejects_values_outside_allowed_ranges(value):
    spec = SPEC.files["H005"]
    header = [column.name for column in spec.columns]
    row = valid_row("H005")
    row[header.index("兼務区分")] = value
    assert any(error.item_name == "兼務区分" for error in validate_rows([header, row], spec)[0])


def test_h005_duplicate_uses_employee_assignment_date_and_department():
    spec = SPEC.files["H005"]
    header = [column.name for column in spec.columns]
    base = valid_row("H005")
    distinct_rows = []
    for item, value in [
        ("社員番号", "000002"),
        ("兼務区分", "01"),
        ("発令日", "2026/1/2"),
        ("所属コード", "500002"),
    ]:
        row = base.copy()
        row[header.index(item)] = value
        distinct_rows.append(row)
    assert validate_rows([header, base, *distinct_rows], spec)[0] == []
    errors, _, _ = validate_rows([header, base, base.copy()], spec)
    assert error_codes(errors) == ["E204"]


def test_h005_duplicate_treats_5_and_05_as_distinct_string_values():
    spec = SPEC.files["H005"]
    header = [column.name for column in spec.columns]
    one_digit = valid_row("H005")
    one_digit[header.index("兼務区分")] = "5"
    two_digits = one_digit.copy()
    two_digits[header.index("兼務区分")] = "05"
    assert validate_rows([header, one_digit, two_digits], spec)[0] == []
    errors, _, _ = validate_rows([header, one_digit, two_digits, one_digit.copy()], spec)
    assert error_codes(errors) == ["E204"]


def test_h007_duplicate_uses_employee_and_appointment_date():
    spec = SPEC.files["H007"]
    header = [column.name for column in spec.columns]
    base = valid_row("H007")
    other_date = base.copy()
    other_date[header.index("発令日")] = "2026/1/2"
    assert validate_rows([header, base, other_date], spec)[0] == []
    errors, _, _ = validate_rows([header, base, base.copy()], spec)
    assert error_codes(errors) == ["E204"]


def test_m001_accepts_two_header_rows_and_uses_second_row_as_header():
    spec = SPEC.files["M001"]
    header = [column.name for column in spec.columns]
    leading = ["組織基本情報"] + [""] * (len(header) - 1)
    errors, input_count, error_rows = validate_rows([leading, header, valid_row("M001")], spec)
    assert errors == []
    assert (input_count, error_rows) == (1, 0)


def test_m001_validates_second_header_row_when_two_header_rows_are_present():
    spec = SPEC.files["M001"]
    header = [column.name for column in spec.columns]
    invalid_header = header.copy()
    invalid_header[1] = "誤った部門名称"
    leading = ["組織基本情報"] + [""] * (len(header) - 1)
    with pytest.raises(AbortFile) as caught:
        validate_rows([leading, invalid_header], spec)
    assert caught.value.record.code == "E102"
    assert caught.value.record.line_number == 2


def test_m001_does_not_mistake_first_data_row_for_second_header():
    spec = SPEC.files["M001"]
    invalid_header = [column.name for column in spec.columns]
    invalid_header[0] = "誤った所属コード"
    with pytest.raises(AbortFile) as caught:
        validate_rows([invalid_header, valid_row("M001")], spec)
    assert caught.value.record.code == "E102"
    assert caught.value.record.line_number == 1


@pytest.mark.parametrize(("parent_code", "expected_codes"), [("", []), ("12345", ["E202"]), ("1234567", ["E202"])])
def test_m001_parent_organization_code_is_optional_but_validated_when_present(parent_code, expected_codes):
    spec = SPEC.files["M001"]
    header = [column.name for column in spec.columns]
    row = valid_row("M001")
    row[header.index("上位組織コード")] = parent_code
    errors, _, _ = validate_rows([header, row], spec)
    actual = [error.code for error in errors if error.item_name == "上位組織コード"]
    assert actual == expected_codes


@pytest.mark.parametrize(("code", "name", "has_error"), [("X00", "", False), ("X00", "一般社員", False), ("A01", "", True)])
def test_m011_name_is_optional_only_for_general_employee_code_x00(code, name, has_error):
    spec = SPEC.files["M011"]
    header = [column.name for column in spec.columns]
    row = valid_row("M011")
    row[header.index("コード")] = code
    row[header.index("名称")] = name
    errors, _, _ = validate_rows([header, row], spec)
    actual = any(error.code == "E201" and error.item_name == "名称" for error in errors)
    assert actual is has_error


def test_m011_general_employee_name_is_length_checked_when_present():
    spec = SPEC.files["M011"]
    header = [column.name for column in spec.columns]
    row = valid_row("M011")
    row[header.index("コード")] = "X00"
    row[header.index("名称")] = "X" * 256
    errors, _, _ = validate_rows([header, row], spec)
    assert any(error.code == "E202" and error.item_name == "名称" for error in errors)


@pytest.mark.parametrize(("code", "name", "has_error"), [("X00", "", False), ("X00", "一般社員", False), ("A01", "", True)])
def test_m012_name_is_optional_only_for_general_employee_code_x00(code, name, has_error):
    spec = SPEC.files["M012"]
    header = [column.name for column in spec.columns]
    row = valid_row("M012")
    row[header.index("コード")] = code
    row[header.index("名称")] = name
    errors, _, _ = validate_rows([header, row], spec)
    actual = any(error.code == "E201" and error.item_name == "名称" for error in errors)
    assert actual is has_error


def test_optional_email_is_checked_only_when_present():
    spec = SPEC.files["H034"]
    header = [column.name for column in spec.columns]
    blank = valid_row("H034")
    invalid = valid_row("H034")
    assert "会社用メールアドレス" in header
    assert "会社のメールアドレス" not in header
    invalid[header.index("会社用メールアドレス")] = "not-an-email"
    assert validate_rows([header, blank], spec)[0] == []
    assert any(error.code == "E203" for error in validate_rows([header, invalid], spec)[0])


def test_unchecked_column_is_not_modified_or_validated():
    spec = SPEC.files["H001"]
    header = [column.name for column in spec.columns]
    row = valid_row("H001")
    value = " 前後空白を保持😀 "
    row[header.index("ニックネーム")] = value
    errors, _, _ = validate_rows([header, row], spec)
    assert not any(error.item_name == "ニックネーム" for error in errors)
    assert row[header.index("ニックネーム")] == value


def test_duplicate_composite_key():
    spec = SPEC.files["M011"]
    header = [column.name for column in spec.columns]
    row = valid_row("M011")
    errors, _, _ = validate_rows([header, row, row.copy()], spec)
    assert error_codes(errors) == ["E204"]


# ファイル処理の正常終了、入力欠落およびログ出力を確認する。
def test_process_success_always_writes_header_only_error_csv(tmp_path):
    input_dir, output_dir, log_dir = tmp_path / "input", tmp_path / "output", tmp_path / "logs"
    input_dir.mkdir()
    spec = SPEC.files["H007"]
    write_valid(input_dir / spec.filename, "H007")
    result = process_file("H007", spec, input_dir, output_dir, log_dir)
    assert result.exit_code == 0
    with result.error_csv.open(encoding="utf-8", newline="") as handle:
        assert list(csv.reader(handle)) == [ERROR_HEADER]
    assert "入力件数=1" in result.run_log.read_text(encoding="utf-8")


def test_run_log_uses_actual_start_and_end_times_and_omits_error_detail_count(tmp_path):
    input_dir, output_dir, log_dir = tmp_path / "input", tmp_path / "output", tmp_path / "logs"
    input_dir.mkdir()
    spec = SPEC.files["H007"]
    write_valid(input_dir / spec.filename, "H007")
    before = datetime.now(JST)
    result = process_file("H007", spec, input_dir, output_dir, log_dir)
    after = datetime.now(JST)
    lines = result.run_log.read_text(encoding="utf-8").splitlines()
    assert "エラー明細件数" not in "\n".join(lines)
    start_text = lines[0][:23]
    end_text = lines[-1][:23]
    start_time = datetime.strptime(start_text, "%Y/%m/%d %H:%M:%S.%f").replace(tzinfo=JST)
    end_time = datetime.strptime(end_text, "%Y/%m/%d %H:%M:%S.%f").replace(tzinfo=JST)
    assert before.replace(microsecond=(before.microsecond // 1000) * 1000) <= start_time <= end_time <= after
    match = re.search(r"所要時間=(\d+\.\d{3})秒", lines[-1])
    assert match is not None
    assert abs(float(match.group(1)) - result.elapsed_seconds) < 0.002


def test_missing_file_writes_e801_logs(tmp_path):
    result = process_file("H007", SPEC.files["H007"], tmp_path / "input", tmp_path / "output", tmp_path / "logs")
    assert result.exit_code == 8
    assert "E801" in result.error_csv.read_text(encoding="utf-8")


# タイムアウト停止とCSVファイル形式エラーの処理を確認する。
def test_file_processing_is_stopped_on_timeout(tmp_path, monkeypatch):
    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("このテストはforkで差し替えた遅延処理を子プロセスへ引き継ぐ")

    def slow_process(*args, **kwargs):
        time.sleep(10)

    monkeypatch.setattr(cleansing, "_process_file_core", slow_process)
    started = time.perf_counter()
    result = process_file(
        "H007",
        SPEC.files["H007"],
        tmp_path / "input",
        tmp_path / "output",
        tmp_path / "logs",
        timeout_seconds=1,
    )
    elapsed = time.perf_counter() - started

    assert elapsed < 5
    assert result.exit_code == 8
    assert result.error_code == "E805"
    assert result.error_csv is None and result.run_log is None
    assert "性能評価基準時間を超過" in (result.error_message or "")
    assert "1秒以内" in (result.error_message or "")
    assert not list((tmp_path / "output").glob("Err_log_*.csv"))
    assert not list((tmp_path / "logs").glob("Run_log_*.log"))


@pytest.mark.parametrize(
    ("prefix", "line_ending", "expected"),
    [(b"\xef\xbb\xbf", "\r\n", "BOM"), (b"", "\n", "改行")],
)
def test_bom_and_non_crlf_are_rejected(tmp_path, prefix, line_ending, expected):
    spec = SPEC.files["H007"]
    path = tmp_path / spec.filename
    rows = [[column.name for column in spec.columns], valid_row("H007")]
    path.write_bytes(prefix + csv_bytes(rows, line_ending))
    result = process_file("H007", spec, tmp_path, tmp_path / "out", tmp_path / "logs")
    text = result.error_csv.read_text(encoding="utf-8")
    assert result.exit_code == 8
    assert "E802" in text and expected in text


def test_data_column_count_aborts_file(tmp_path):
    spec = SPEC.files["H007"]
    path = tmp_path / spec.filename
    rows = [[column.name for column in spec.columns], valid_row("H007")[:-1]]
    path.write_bytes(csv_bytes(rows))
    result = process_file("H007", spec, tmp_path, tmp_path / "out", tmp_path / "logs")
    assert result.exit_code == 8
    assert "E802" in result.error_csv.read_text(encoding="utf-8")


# CLIによる全件処理と不正な対象指定の終了コードを確認する。
def test_cli_all_processes_every_file(tmp_path):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    for file_id, spec in SPEC.files.items():
        write_valid(input_dir / spec.filename, file_id)
    code = main([
        "ALL",
        "--spec", str(ROOT / "specs" / "positive_spec.yaml"),
        "--input-dir", str(input_dir),
        "--output-dir", str(tmp_path / "output"),
        "--log-dir", str(tmp_path / "logs"),
    ])
    assert code == 0
    assert len(list((tmp_path / "output").glob("Err_log_*.csv"))) == 10
    assert len(list((tmp_path / "logs").glob("Run_log_*.log"))) == 10
    reports = list((tmp_path / "logs").glob("Report_log_*.csv"))
    assert len(reports) == 1
    with reports[0].open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == REPORT_HEADER
    assert [row[0] for row in rows[1:]] == list(EXPECTED_COUNTS)
    assert all(len(row) == 7 and re.fullmatch(r"\d+\.\d{3}", row[6]) for row in rows[1:])


def test_invalid_target_returns_eight(capsys):
    assert main(["INVALID", "--spec", str(ROOT / "specs" / "positive_spec.yaml")]) == 8
    assert "E804" in capsys.readouterr().err
