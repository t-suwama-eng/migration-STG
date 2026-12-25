#!/usr/bin/env python3
# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: src/positive_data_cleansing.py
# 概要: POSITIVE連携CSVを検査し、異常時の空レポート・タイムアウト結果を含めて出力する。
"""POSITIVE連携CSVの検査（値は変更せず、検査結果だけを出力する）。"""

# 型注釈および標準ライブラリ・外部ライブラリを読み込む。
from __future__ import annotations

import argparse
import configparser
import csv
import io
import multiprocessing
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


# エラー出力に使用するヘッダーとエラーコード別メッセージを定義する。
ERROR_HEADER = ["行番号", "エラーコード", "項目名", "入力値", "エラー内容"]
REPORT_HEADER = ["ファイル名", "実施年月日", "実施時刻", "入力件数", "正常件数", "エラー件数", "所要時間"]
EXECUTION_HEADER = ["ファイル名", "実施年月日", "実施時刻", "エラーコード", "エラー内容", "所要時間", "終了コード"]
JST = timezone(timedelta(hours=9), name="JST")
ERROR_MESSAGES = {
    "E101": "ヘッダーの列数がデータ項目数と不一致",
    "E102": "ヘッダーの項目名が定義と不一致",
    "E103": "ヘッダーの列順が定義と不一致",
    "E201": "必須項目が未設定",
    "E202": "項目の桁数が仕様外",
    "E203": "項目の値が値仕様外",
    "E204": "一意となるべきデータが重複",
    "E801": "所定の配置先に入力ファイルが存在しない",
    "E802": "入力ファイルを読み込めない",
    "E803": "エラーログ（CSV）または実行ログを出力できない",
    "E804": "処理に必要な設定が未設定または不正",
    "E805": "ファイル処理が性能評価基準時間を超過",
    "E900": "想定外のシステム例外",
}


# 検査仕様ファイルの構造と整合性を表すモデルを定義する。
class ConditionalAllowed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    values: list[str]
    allowed_values: list[str]


class ConditionalPresence(BaseModel):
    """別項目の値に応じて、当該項目の入力可否と必須性を定義する。"""

    model_config = ConfigDict(extra="forbid")

    field: str
    values: list[str]
    required_when_matched: bool = False
    required_when_unmatched: bool = False
    blank_when_unmatched: bool = False


class ColumnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    checked: bool = True
    required: bool = False
    length: Optional[int] = Field(default=None, ge=1)
    length_mode: Optional[Literal["exact", "max"]] = None
    pattern: Optional[str] = None
    allowed_values: Optional[list[str]] = None
    date: bool = False
    no_four_byte: bool = False
    equals_template: Optional[str] = None
    conditional_allowed: Optional[ConditionalAllowed] = None
    conditional_presence: Optional[ConditionalPresence] = None
    date_on_or_after: Optional[str] = None

    @field_validator("pattern")
    @classmethod
    def valid_regex(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            re.compile(value)
        return value

    @model_validator(mode="after")
    def coherent_length(self) -> "ColumnSpec":
        if (self.length is None) != (self.length_mode is None):
            raise ValueError("length と length_mode は同時に指定すること")
        return self


class FileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str
    columns: list[ColumnSpec]
    duplicate_key: list[str]
    encoding: Literal["utf-8"] = "utf-8"
    bom_allowed: bool = False
    newline: Literal["CRLF"] = "CRLF"
    delimiter: Literal[","] = ","
    quotechar: Literal['"'] = '"'
    allow_leading_header_row: bool = False

    @model_validator(mode="after")
    def validate_names(self) -> "FileSpec":
        names = [column.name for column in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("項目名が重複している")
        missing = [name for name in self.duplicate_key if name not in names]
        if missing:
            raise ValueError(f"重複判定キーが項目定義にない: {missing}")
        for column in self.columns:
            conditional = column.conditional_allowed
            if conditional and conditional.field not in names:
                raise ValueError(f"条件項目が項目定義にない: {conditional.field}")
            presence = column.conditional_presence
            if presence and presence.field not in names:
                raise ValueError(f"条件項目が項目定義にない: {presence.field}")
            if column.date_on_or_after and column.date_on_or_after not in names:
                raise ValueError(f"日付比較項目が項目定義にない: {column.date_on_or_after}")
        return self


class SpecBook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: dict[str, FileSpec]

    @model_validator(mode="after")
    def validate_file_ids(self) -> "SpecBook":
        if not self.files:
            raise ValueError("files が空")
        filenames: set[str] = set()
        for file_id, spec in self.files.items():
            if not re.fullmatch(r"[HM]\d{3}", file_id):
                raise ValueError(f"不正なファイルID: {file_id}")
            if not spec.filename.startswith(file_id + "_"):
                raise ValueError(f"ファイルIDとファイル名が不一致: {file_id}")
            if spec.filename in filenames:
                raise ValueError(f"ファイル名が重複: {spec.filename}")
            filenames.add(spec.filename)
        return self


# 検査結果、ファイル処理結果および実行時設定のデータ構造を定義する。
class ErrorRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_number: Union[int, str]
    code: str
    item_name: str
    input_value: str
    message: str

    def as_row(self) -> list[Union[str, int]]:
        return [self.line_number, self.code, self.item_name, self.input_value, self.message]


@dataclass
class FileResult:
    file_id: str
    filename: str
    input_count: int
    normal_count: int
    error_row_count: int
    error_detail_count: int
    exit_code: int
    error_csv: Optional[Path]
    run_log: Optional[Path]
    started_at: datetime
    elapsed_seconds: float
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class RuntimeSettings:
    file_timeout_seconds: int


# ファイル単位で検査を中断する際に使用する例外を定義する。
class AbortFile(Exception):
    def __init__(self, record: ErrorRecord, input_count: int = 0) -> None:
        super().__init__(record.message)
        self.record = record
        self.input_count = input_count


# YAML仕様定義とINI実行設定を読み込み、設定内容を検証する。
def load_spec(path: Path) -> SpecBook:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return SpecBook.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError, TypeError) as exc:
        raise ValueError(f"E804 設定エラー: {exc}") from exc


def load_settings(path: Path) -> RuntimeSettings:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with path.open("r", encoding="utf-8") as handle:
            parser.read_file(handle)
        timeout_seconds = parser.getint("execution", "file_timeout_seconds")
        if timeout_seconds < 1:
            raise ValueError("file_timeout_seconds は1以上の整数であること")
        return RuntimeSettings(file_timeout_seconds=timeout_seconds)
    except (OSError, configparser.Error, KeyError, ValueError) as exc:
        raise ValueError(f"E804 設定エラー: {path}: {exc}") from exc


# エラーコードと詳細情報から出力用エラーレコードを組み立てる。
def _record(
    line_number: Union[int, str],
    code: str,
    item: str,
    value: str,
    detail: Optional[str] = None,
) -> ErrorRecord:
    base = ERROR_MESSAGES[code]
    return ErrorRecord(
        line_number=line_number,
        code=code,
        item_name=item,
        input_value=value,
        message=base if not detail else f"{base}: {detail}",
    )


def _now() -> datetime:
    """実行環境のタイムゾーン設定に依存せず、日本標準時の現在時刻を返す。"""

    return datetime.now(JST)


# 入力CSVの存在、文字コード、BOM、改行コードおよびCSV形式を確認して読み込む。
def _read_csv(path: Path, spec: FileSpec) -> list[list[str]]:
    if not path.exists():
        raise AbortFile(_record("－", "E801", "入力ファイル", "（ファイルなし）"))
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AbortFile(_record("－", "E802", "入力ファイル", str(path), str(exc))) from exc

    if not spec.bom_allowed and raw.startswith(b"\xef\xbb\xbf"):
        raise AbortFile(_record(1, "E802", "入力ファイル", "UTF-8 BOMあり", "BOMなしであること"))
    if re.search(br"(?<!\r)\n|\r(?!\n)", raw):
        raise AbortFile(_record("－", "E802", "入力ファイル", "改行コード不一致", "CRLFであること"))
    try:
        text = raw.decode(spec.encoding)
        reader = csv.reader(
            io.StringIO(text, newline=""),
            delimiter=spec.delimiter,
            quotechar=spec.quotechar,
            strict=True,
        )
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise AbortFile(_record("－", "E802", "入力ファイル", "（読込不可）", str(exc))) from exc
    if not rows:
        raise AbortFile(_record("－", "E802", "入力ファイル", "（空ファイル）"))
    return rows


# CSVヘッダーの列数、項目名および列順を仕様定義と照合する。
def _header_error(
    actual: list[str], expected: list[str], line_number: int = 1
) -> Optional[ErrorRecord]:
    if len(actual) != len(expected):
        return _record(line_number, "E101", "ヘッダー", f"{len(actual)}列", f"定義は{len(expected)}列")
    if actual == expected:
        return None
    if sorted(actual) == sorted(expected):
        return _record(line_number, "E103", "ヘッダー", ",".join(actual), "列順が定義と不一致")
    mismatches = [f"{i + 1}:{a!r}→{e!r}" for i, (a, e) in enumerate(zip(actual, expected)) if a != e]
    return _record(line_number, "E102", "ヘッダー", ",".join(actual), "; ".join(mismatches[:10]))


def _header_similarity(actual: list[str], expected: list[str]) -> int:
    """期待項目名をいくつ含むかを数え、M001の2行ヘッダー判定に使用する。"""

    return len(set(actual) & set(expected))


# 4バイト文字と日付形式を判定する補助処理を定義する。
def _is_four_byte_character_present(value: str) -> bool:
    return any(ord(char) > 0xFFFF for char in value)


def _valid_date(value: str) -> bool:
    if re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}", value) is None:
        return False
    try:
        datetime.strptime(value, "%Y/%m/%d")
        return True
    except ValueError:
        return False


# 項目ごとに必須、桁数、形式、許容値、日付および条件付き許容値を検査する。
def _validate_value(column: ColumnSpec, value: str, row: dict[str, str], line_number: int) -> list[ErrorRecord]:
    if not column.checked:
        return []
    presence = column.conditional_presence
    condition_matched = presence is not None and row.get(presence.field) in presence.values
    if presence and presence.blank_when_unmatched and not condition_matched and value != "":
        return [
            _record(
                line_number,
                "E203",
                column.name,
                value,
                f"{presence.field}={row.get(presence.field, '')!r}の場合は未設定であること",
            )
        ]
    conditional = column.conditional_allowed
    if value == "":
        conditionally_required = bool(
            presence
            and (
                (condition_matched and presence.required_when_matched)
                or (not condition_matched and presence.required_when_unmatched)
            )
        )
        if column.required or conditionally_required:
            return [_record(line_number, "E201", column.name, value)]
        return []

    if column.length is not None:
        invalid = len(value) != column.length if column.length_mode == "exact" else len(value) > column.length
        if invalid:
            qualifier = "固定" if column.length_mode == "exact" else "以下"
            return [_record(line_number, "E202", column.name, value, f"{column.length}文字{qualifier}")]

    if column.pattern is not None and re.fullmatch(column.pattern, value) is None:
        return [_record(line_number, "E203", column.name, value, "正規表現に不一致")]
    if column.allowed_values is not None and value not in column.allowed_values:
        return [_record(line_number, "E203", column.name, value, f"許容値={column.allowed_values}")]
    if column.date and not _valid_date(value):
        return [_record(line_number, "E203", column.name, value, "yyyy/M/d形式の実在日付であること")]
    # 日付の前後関係は比較対象日を含む（同日は正常、対象日より前のみエラー）。
    # H001の入社年月日は必須項目のため、退職年月日は入力有無の前提なく常に入社年月日と比較する。
    if column.date_on_or_after is not None:
        other_value = row.get(column.date_on_or_after, "")
        if not _valid_date(other_value):
            return [
                _record(
                    line_number,
                    "E203",
                    column.name,
                    value,
                    f"比較対象の{column.date_on_or_after}が実在日付であること",
                )
            ]
        if datetime.strptime(value, "%Y/%m/%d") < datetime.strptime(other_value, "%Y/%m/%d"):
            return [
                _record(
                    line_number,
                    "E203",
                    column.name,
                    value,
                    f"{column.date_on_or_after}={other_value}以降の日付であること",
                )
            ]
    if column.no_four_byte and _is_four_byte_character_present(value):
        return [_record(line_number, "E203", column.name, value, "4バイト文字を含めないこと")]
    if column.equals_template is not None:
        try:
            expected = column.equals_template.format(**row)
        except KeyError as exc:
            return [_record(line_number, "E203", column.name, value, f"比較対象がない: {exc}")]
        if value != expected:
            return [_record(line_number, "E203", column.name, value, f"期待値={expected}")]
    conditional = column.conditional_allowed
    if conditional and row.get(conditional.field) in conditional.values and value not in conditional.allowed_values:
        return [_record(line_number, "E203", column.name, value, f"{conditional.field}条件時の許容値={conditional.allowed_values}")]
    return []


# CSV全行を検査し、項目エラーと重複キーエラーを集計する。
def validate_rows(rows: list[list[str]], spec: FileSpec) -> tuple[list[ErrorRecord], int, int]:
    expected = [column.name for column in spec.columns]
    header_index = 0
    if spec.allow_leading_header_row and len(rows) >= 2 and rows[0] != expected:
        first_similarity = _header_similarity(rows[0], expected)
        second_similarity = _header_similarity(rows[1], expected)
        if second_similarity >= max(1, len(expected) // 2) and second_similarity > first_similarity:
            header_index = 1

    header_error = _header_error(rows[header_index], expected, header_index + 1)
    if header_error:
        raise AbortFile(header_error)

    errors: list[ErrorRecord] = []
    seen: set[tuple[str, ...]] = set()
    error_lines: set[int] = set()
    input_count = 0
    for line_number, values in enumerate(rows[header_index + 1 :], start=header_index + 2):
        input_count += 1
        if len(values) != len(expected):
            raise AbortFile(
                _record(line_number, "E802", "データ行", f"{len(values)}列", f"定義は{len(expected)}列"),
                input_count=input_count,
            )
        row = dict(zip(expected, values))
        row_errors: list[ErrorRecord] = []
        for column, value in zip(spec.columns, values):
            row_errors.extend(_validate_value(column, value, row, line_number))

        key = tuple(row[name] for name in spec.duplicate_key)
        if all(part != "" for part in key):
            if key in seen:
                row_errors.append(
                    _record(line_number, "E204", "＋".join(spec.duplicate_key), "＋".join(key))
                )
            else:
                seen.add(key)

        if row_errors:
            errors.extend(row_errors)
            error_lines.add(line_number)

    return errors, input_count, len(error_lines)


# エラーCSVの出力と実行ログの1行分の整形を行う。
def _write_error_csv(path: Path, errors: list[ErrorRecord]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
        writer.writerow(ERROR_HEADER)
        writer.writerows(error.as_row() for error in errors)


def _report_key(row: list[str]) -> tuple[str, str, str]:
    """同一実施の判定キーはファイルID・JST実施年月日・JST実施時刻とする。"""
    return row[0], row[1], row[2]


def _report_row_from_run_log(path: Path) -> list[str]:
    """Run_logの処理開始時刻・件数・終了時の所要時間をCSVの7列に復元する。"""
    name_match = re.fullmatch(r"Run_log_([HM]\d{3})_(\d{14})\.log", path.name)
    if name_match is None:
        raise ValueError("Run_logのファイル名が不正")
    lines = path.read_text(encoding="utf-8").splitlines()
    start = re.search(
        r"^(\d{4}/\d{2}/\d{2}) (\d{2}:\d{2}:\d{2})\.\d{3} INFO 処理開始 ファイル名=([HM]\d{3})_[^\s]+\.csv$",
        "\n".join(lines), flags=re.MULTILINE,
    )
    if start is None or start.group(3) != name_match.group(1):
        raise ValueError("処理開始行が不正")
    # Run_logのファイル名は親プロセス開始秒、本文の実施時刻は子プロセス開始秒。
    # 秒境界をまたぐ起動を許容し、レポートには本文の実施時刻を採用する。
    try:
        datetime.strptime(start.group(1) + " " + start.group(2), "%Y/%m/%d %H:%M:%S")
    except ValueError as exc:
        raise ValueError("処理開始日時が不正") from exc
    text = "\n".join(lines)
    values = []
    for label in ("入力件数", "正常件数", "エラー件数"):
        match = re.search(r"^[^\n]*\s" + label + r"=(\d+)\s*$", text, flags=re.MULTILINE)
        if match is None:
            raise ValueError(label + "の行が不正")
        values.append(match.group(1))
    elapsed = re.search(r"^[^\n]*処理終了 所要時間=(\d+\.\d{3})秒\s*$", text, flags=re.MULTILINE)
    if elapsed is None:
        raise ValueError("処理終了・所要時間の行が不正")
    return [name_match.group(1), start.group(1), start.group(2), *values, elapsed.group(1)]


def _report_row_from_result(result: FileResult) -> list[str]:
    return [
        result.file_id,
        result.started_at.strftime("%Y/%m/%d"),
        result.started_at.strftime("%H:%M:%S"),
        str(result.input_count),
        str(result.normal_count),
        str(result.error_row_count),
        f"{result.elapsed_seconds:.3f}",
    ]


# --log-dirの過去Report_log（補完）とRun_log（優先）を読み、今回実行も含めて集約する。
def collect_report_rows(log_dir: Path, results: list[FileResult]) -> list[list[str]]:
    """同一キーは1行とし、Run_log > 今回結果 > 過去Report_logの優先順位で採用する。"""
    rows: dict[tuple[str, str, str], list[str]] = {}
    for report in sorted(log_dir.glob("Report_log_*.csv")):
        with report.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            if next(reader, None) != REPORT_HEADER:
                raise ValueError(f"{report.name}: レポートヘッダーが不正")
            for line_number, row in enumerate(reader, 2):
                if len(row) != 7:
                    raise ValueError(f"{report.name}:{line_number}: 列数が不正")
                rows.setdefault(_report_key(row), row)
    for result in results:
        row = _report_row_from_result(result)
        rows[_report_key(row)] = row
    for log in sorted(log_dir.glob("Run_log_*.log")):
        if not re.fullmatch(r"Run_log_[HM]\d{3}_\d{14}\.log", log.name):
            continue
        try:
            row = _report_row_from_run_log(log)
        except ValueError as exc:
            raise ValueError(f"{log.name}: {exc}") from exc
        rows[_report_key(row)] = row
    # yyyy/mm/ddとHH:MM:SSはゼロ埋めのため文字列昇順が日時の昇順になる。
    return [rows[key] for key in sorted(rows)]


def write_report(path: Path, results: list[FileResult], header_only: bool = False) -> None:
    """E8xx/E900発生時は履歴を読まずヘッダーのみ、通常は全履歴を出力する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [] if header_only else collect_report_rows(path.parent, results)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow(REPORT_HEADER)
    writer.writerows(rows)
    # レポート作成途中の失敗で既存CSVが壊れないよう、一時ファイルから置換する。
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=str(path.parent),
            prefix=".Report_log_", suffix=".tmp", delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(stream.getvalue().rstrip("\r\n"))
        os.replace(str(temporary_path), str(path))
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _new_report_path(log_dir: Path, stamp: str) -> Path:
    """同秒の再実行で旧レポートを上書きしないよう、衝突時のみ連番を付ける。"""
    path = log_dir / f"Report_log_{stamp}.csv"
    suffix = 2
    while path.exists():
        path = log_dir / f"Report_log_{stamp}_{suffix}.csv"
        suffix += 1
    return path


# E805のみをログフォルダの実行結果CSVへ保存する（テストキット側の同名CSVとは別物）。
def write_timeout_result(log_dir: Path, result: FileResult) -> None:
    """タイムアウトをファイル単位で累積。Run_log/Err_logは作成しない。"""
    path = log_dir / "execution_results.csv"
    log_dir.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            if next(csv.reader(handle), None) != EXECUTION_HEADER:
                raise ValueError(f"{path}: ヘッダーが不正")
    row = [
        result.filename, result.started_at.strftime("%Y/%m/%d"),
        result.started_at.strftime("%H:%M:%S"), "E805",
        result.error_message or ERROR_MESSAGES["E805"],
        f"{result.elapsed_seconds:.3f}", str(result.exit_code),
    ]
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")
        if path.stat().st_size == 0:
            writer.writerow(EXECUTION_HEADER)
        writer.writerow(row)


def _format_log_line(level: str, message: str, occurred_at: Optional[datetime] = None) -> str:
    timestamp = occurred_at if occurred_at is not None else _now()
    formatted = timestamp.strftime("%Y/%m/%d %H:%M:%S.%f")[:-3]
    return f"{formatted} {level} {message}"


# ファイル単位の検査結果を集計し、エラーCSVと実行ログを出力する。
def _finish_file(
    file_id: str,
    spec: FileSpec,
    output_dir: Path,
    log_dir: Path,
    stamp: str,
    started_monotonic: float,
    started_at: datetime,
    errors: list[ErrorRecord],
    input_count: int,
    error_row_count: int,
) -> FileResult:
    error_csv = output_dir / f"Err_log_{file_id}_{stamp}.csv"
    run_log = log_dir / f"Run_log_{file_id}_{stamp}.log"
    exit_code = 8 if errors else 0
    normal_count = max(0, input_count - error_row_count)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        _write_error_csv(error_csv, errors)
        lines = [_format_log_line("INFO", f"処理開始 ファイル名={spec.filename}", started_at)]
        lines.append(_format_log_line("INFO", f"入力件数={input_count}"))
        lines.append(_format_log_line("INFO", f"正常件数={normal_count}"))
        lines.append(_format_log_line("ERROR" if errors else "INFO", f"エラー件数={error_row_count}"))
        lines.append(_format_log_line("INFO", f"エラーLOG={error_csv.name}"))
        lines.append(_format_log_line("ERROR" if errors else "INFO", f"終了コード={exit_code}"))
        finished_at = _now()
        elapsed = time.perf_counter() - started_monotonic
        lines.append(_format_log_line("INFO", f"処理終了 所要時間={elapsed:.3f}秒", finished_at))
        with run_log.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        print(f"E803 出力エラー: {exc}", file=sys.stderr)
        elapsed = time.perf_counter() - started_monotonic
        return FileResult(
            file_id,
            spec.filename,
            input_count,
            normal_count,
            error_row_count,
            len(errors),
            8,
            None,
            None,
            started_at,
            elapsed,
            "E803",
            f"E803 出力エラー: {exc}",
        )

    return FileResult(
        file_id=file_id,
        filename=spec.filename,
        input_count=input_count,
        normal_count=normal_count,
        error_row_count=error_row_count,
        error_detail_count=len(errors),
        exit_code=exit_code,
        error_csv=error_csv,
        run_log=run_log,
        started_at=started_at,
        elapsed_seconds=elapsed,
        error_code=errors[0].code if errors else None,
        error_message=errors[0].message if errors else None,
    )


# 1ファイルの読込・検査を実行し、例外を結果情報へ変換する。
def _process_file_core(
    file_id: str,
    spec: FileSpec,
    input_dir: Path,
    output_dir: Path,
    log_dir: Path,
    stamp: str,
) -> FileResult:
    started_at = _now()
    started_monotonic = time.perf_counter()
    errors: list[ErrorRecord] = []
    input_count = 0
    error_row_count = 0

    try:
        rows = _read_csv(input_dir / spec.filename, spec)
        errors, input_count, error_row_count = validate_rows(rows, spec)
    except AbortFile as exc:
        errors = [exc.record]
        input_count = exc.input_count
        error_row_count = 1
    except Exception as exc:  # 最終防御。スタックトレースは標準エラーにも出す。
        print(f"{file_id}: {exc!r}", file=sys.stderr)
        errors = [_record("－", "E900", "システム", "（例外）", repr(exc))]
        error_row_count = 1

    return _finish_file(
        file_id,
        spec,
        output_dir,
        log_dir,
        stamp,
        started_monotonic,
        started_at,
        errors,
        input_count,
        error_row_count,
    )


# 子プロセスでファイル処理を実行し、親プロセスへ結果を返す。
def _process_file_worker(
    connection,
    file_id: str,
    spec: FileSpec,
    input_dir: Path,
    output_dir: Path,
    log_dir: Path,
    stamp: str,
) -> None:
    try:
        connection.send(("result", _process_file_core(file_id, spec, input_dir, output_dir, log_dir, stamp)))
    except BaseException as exc:
        connection.send(("error", repr(exc)))
    finally:
        connection.close()


# ファイル処理を別プロセスで監視し、設定時間を超えた場合は停止する。
def process_file(
    file_id: str,
    spec: FileSpec,
    input_dir: Path,
    output_dir: Path,
    log_dir: Path,
    timeout_seconds: int = 300,
) -> FileResult:
    """1ファイルを別プロセスで検査し、制限時間を超えたプロセスを停止する。"""
    if timeout_seconds < 1:
        raise ValueError("timeout_seconds は1以上であること")

    started_at = _now()
    started_monotonic = time.perf_counter()
    stamp = started_at.strftime("%Y%m%d%H%M%S")
    methods = multiprocessing.get_all_start_methods()
    context = multiprocessing.get_context("fork" if "fork" in methods else "spawn")
    receive_connection, send_connection = context.Pipe(duplex=False)
    # 子プロセスは一時領域だけに書き込む。時間超過時は成果物を公開しない。
    staging = tempfile.TemporaryDirectory(prefix="positive_cleansing_")
    staging_output = Path(staging.name) / "output"
    staging_logs = Path(staging.name) / "logs"
    worker = context.Process(
        target=_process_file_worker,
        args=(send_connection, file_id, spec, input_dir, staging_output, staging_logs, stamp),
        name=f"positive-cleansing-{file_id}",
    )
    worker_started = False

    try:
        worker.start()
        worker_started = True
        send_connection.close()
        worker.join(timeout_seconds)
        if worker.is_alive():
            worker.terminate()
            worker.join(5)
            if worker.is_alive() and hasattr(worker, "kill"):
                worker.kill()
                worker.join(5)
            # E805は子プロセスを強制停止し、通常の実行ログ・エラーCSVを生成しない。
            # 停止時に子が残した今回の部分出力だけを除去（開始前の同名ファイルは削除しない）。
            return FileResult(
                file_id, spec.filename, 0, 0, 1, 1, 8, None, None,
                started_at, time.perf_counter() - started_monotonic,
                "E805", f"{ERROR_MESSAGES['E805']}: ファイル処理が{timeout_seconds}秒以内に完了しなかったため停止",
            )

        if receive_connection.poll(1):
            kind, payload = receive_connection.recv()
            if kind == "result":
                # 正常完了が監視時間内と確定した場合に限りログを公開する。
                try:
                    if payload.error_csv is not None and payload.run_log is not None:
                        output_dir.mkdir(parents=True, exist_ok=True)
                        log_dir.mkdir(parents=True, exist_ok=True)
                        final_error = output_dir / payload.error_csv.name
                        final_log = log_dir / payload.run_log.name
                        shutil.copy2(str(payload.error_csv), str(final_error))
                        try:
                            shutil.copy2(str(payload.run_log), str(final_log))
                        except OSError:
                            final_error.unlink()
                            raise
                        payload.error_csv = final_error
                        payload.run_log = final_log
                except (OSError, ValueError) as exc:
                    print(f"E803 出力エラー: {exc}", file=sys.stderr)
                    return FileResult(file_id, spec.filename, 0, 0, 1, 1, 8, None, None,
                                      started_at, time.perf_counter() - started_monotonic,
                                      "E803", f"E803 出力エラー: {exc}")
                return payload
            detail = payload
        else:
            detail = f"子プロセスが結果を返さず終了（終了コード={worker.exitcode}）"
        errors = [_record("－", "E900", "システム", "（子プロセス異常）", detail)]
        return _finish_file(
            file_id, spec, output_dir, log_dir, stamp, started_monotonic, started_at, errors, 0, 1
        )
    except Exception as exc:
        if worker_started and worker.is_alive():
            worker.terminate()
            worker.join(5)
        errors = [_record("－", "E900", "システム", "（例外）", repr(exc))]
        return _finish_file(
            file_id, spec, output_dir, log_dir, stamp, started_monotonic, started_at, errors, 0, 1
        )
    finally:
        receive_connection.close()
        if worker_started and worker.exitcode is not None:
            worker.close()
        staging.cleanup()


# コマンドライン引数と各入出力パスの既定値を定義する。
def build_parser() -> argparse.ArgumentParser:
    package_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="POSITIVE連携CSV検査")
    parser.add_argument("target", help="ALL または H001/H005/H007/H008/H009/H034/M001/M011/M012/M014")
    parser.add_argument("--config", type=Path, default=package_root / "config" / "settings.ini")
    parser.add_argument("--spec", type=Path, default=package_root / "specs" / "positive_spec.yaml")
    parser.add_argument("--input-dir", type=Path, default=package_root / "input")
    parser.add_argument("--output-dir", "--out-dir", dest="output_dir", type=Path, default=package_root / "output")
    parser.add_argument("--log-dir", type=Path, default=package_root / "logs")
    return parser


# 設定読込、対象選択、ファイル検査、結果表示を順に実行する。
def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    report_stamp = _now().strftime("%Y%m%d%H%M%S")
    report_path = _new_report_path(args.log_dir, report_stamp)
    try:
        settings = load_settings(args.config)
        book = load_spec(args.spec)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        try:
            write_report(report_path, [], header_only=True)
        except (OSError, ValueError, UnicodeError, csv.Error) as report_exc:
            print(f"E803 レポート出力エラー: {report_exc}", file=sys.stderr)
        return 8

    target = args.target.upper()
    if target == "ALL":
        file_ids = list(book.files)
    elif target in book.files:
        file_ids = [target]
    else:
        print(f"E804 設定エラー: 不正な引数1={args.target}", file=sys.stderr)
        try:
            write_report(report_path, [], header_only=True)
        except (OSError, ValueError, UnicodeError, csv.Error) as report_exc:
            print(f"E803 レポート出力エラー: {report_exc}", file=sys.stderr)
        return 8

    results = []
    timeout_record_failed = False
    for file_id in file_ids:
        result = process_file(
            file_id,
            book.files[file_id],
            args.input_dir,
            args.output_dir,
            args.log_dir,
            settings.file_timeout_seconds,
        )
        results.append(result)
        if result.error_code == "E805":
            try:
                write_timeout_result(args.log_dir, result)
            except (OSError, ValueError, UnicodeError, csv.Error) as exc:
                print(f"E803 execution_results.csv出力エラー: {exc}", file=sys.stderr)
                timeout_record_failed = True
            print(f"E805 {result.filename}: {result.error_message}", file=sys.stderr)
    try:
        # E800は独立したエラーコードでなくE801～E805の総称と解釈する。
        # いずれか1ファイルでE8xx/E900なら過去履歴があっても今回のレポートはヘッダーのみ。
        system_error = any(
            result.error_code is not None and
            (re.fullmatch(r"E8\d{2}", result.error_code) or result.error_code == "E900")
            for result in results
        )
        write_report(report_path, results, header_only=bool(system_error))
    except (OSError, ValueError, UnicodeError, csv.Error) as exc:
        print(f"E803 レポート出力エラー: {exc}", file=sys.stderr)
        # 入力ログ破損時もE803としてヘッダーだけを記録する。出力先自体が
        # 使用できない場合は同じエラーを繰り返さない。
        try:
            write_report(report_path, [], header_only=True)
        except (OSError, ValueError, UnicodeError, csv.Error):
            pass
        return 8
    for result in results:
        print(
            f"{result.file_id} input={result.input_count} normal={result.normal_count} "
            f"error_rows={result.error_row_count} error_details={result.error_detail_count} "
            f"exit={result.exit_code}"
        )
    return 8 if timeout_record_failed or any(result.exit_code != 0 for result in results) else 0


# スクリプトとして直接実行された場合にメイン処理を開始する。
if __name__ == "__main__":
    raise SystemExit(main())
