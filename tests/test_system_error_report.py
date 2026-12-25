# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: tests/test_system_error_report.py
# 概要: E8xx/E900時のヘッダーのみレポートとE805のCSV出力抑止・実行結果記録を検証する。
"""システム系エラーとタイムアウトの結合回帰テスト。"""

import ast
import csv
import multiprocessing
import time
from datetime import datetime
from pathlib import Path

import pytest

import src.positive_data_cleansing as cleansing
from src.positive_data_cleansing import EXECUTION_HEADER, REPORT_HEADER, JST, main


ROOT = Path(__file__).resolve().parents[1]


# CSVを読み込み、ヘッダーとデータ行を比較する。
def _rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def _params(tmp_path, target):
    return [target, "--input-dir", str(tmp_path / "input"),
            "--output-dir", str(tmp_path / "output"),
            "--log-dir", str(tmp_path / "logs")]


def _reports(tmp_path):
    return sorted((tmp_path / "logs").glob("Report_log_*.csv"))


# 異常コードをE801～E805とE900で分類し、過去履歴があっても空レポートにする。
@pytest.mark.parametrize("code", ["E801", "E802", "E803", "E804", "E805", "E900"])
def test_system_error_writes_header_only_even_with_history(tmp_path, monkeypatch, code):
    logs = tmp_path / "logs"
    logs.mkdir()
    previous = logs / "Report_log_20261201000000.csv"
    previous.write_text(",".join(REPORT_HEADER) + "\r\nH001,2026/12/01,00:00:00,1,1,0,0.001", encoding="utf-8")

    def simulate(file_id, spec, input_dir, output_dir, log_dir, timeout_seconds):
        return cleansing.FileResult(file_id, spec.filename, 0, 0, 1, 1, 8, None, None,
                                    datetime(2026, 12, 16, tzinfo=JST), 1.0, code, code + " テスト異常")

    monkeypatch.setattr(cleansing, "process_file", simulate)
    assert main(_params(tmp_path, "H007")) == 8
    reports = _reports(tmp_path)
    assert len(reports) == 2
    assert _rows(reports[-1]) == [REPORT_HEADER]
    assert len(_rows(previous)) == 2
    if code == "E805":
        assert _rows(logs / "execution_results.csv")[1][3] == "E805"
    else:
        assert not (logs / "execution_results.csv").exists()


# 異常な入力ファイルと不正設定でレポートのみ出力、通常のログ規則を維持する。
def test_real_missing_input_generates_header_only(tmp_path):
    assert main(_params(tmp_path, "H007")) == 8
    assert _rows(_reports(tmp_path)[0]) == [REPORT_HEADER]
    assert len(list((tmp_path / "logs").glob("Run_log_*.log"))) == 1
    assert len(list((tmp_path / "output").glob("Err_log_*.csv"))) == 1


def test_invalid_config_generates_header_only(tmp_path):
    invalid = tmp_path / "invalid.ini"
    invalid.write_text("[execution]\nfile_timeout_seconds=0\n", encoding="utf-8")
    assert main(_params(tmp_path, "H007") + ["--config", str(invalid)]) == 8
    assert _rows(_reports(tmp_path)[0]) == [REPORT_HEADER]
    assert not list((tmp_path / "logs").glob("Run_log_*.log"))


# フォーク子プロセスに遅延を注入し、ALLの後続処理と実行結果の追記も検証する。
def test_timeout_cli_all_writes_execution_results_and_continues(tmp_path, monkeypatch):
    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("子プロセスへの遅延注入にはforkが必要")

    import tests.test_positive_cleansing as fixture

    inputs = tmp_path / "input"
    inputs.mkdir()
    for file_id, spec in fixture.SPEC.files.items():
        fixture.write_valid(inputs / spec.filename, file_id)

    original = cleansing._process_file_core

    def slow_h007(file_id, *args):
        if file_id == "H007":
            time.sleep(3)
        return original(file_id, *args)

    monkeypatch.setattr(cleansing, "_process_file_core", slow_h007)
    config = tmp_path / "one_second.ini"
    config.write_text("[execution]\nfile_timeout_seconds=1\n", encoding="utf-8")
    assert main(_params(tmp_path, "ALL") + ["--config", str(config)]) == 8
    assert _rows(_reports(tmp_path)[0]) == [REPORT_HEADER]
    assert len(list((tmp_path / "logs").glob("Run_log_*.log"))) == 9
    assert len(list((tmp_path / "output").glob("Err_log_*.csv"))) == 9
    assert not list((tmp_path / "logs").glob("Run_log_H007_*.log"))
    assert not list((tmp_path / "output").glob("Err_log_H007_*.csv"))
    results = _rows(tmp_path / "logs" / "execution_results.csv")
    assert results[0] == EXECUTION_HEADER
    assert len(results) == 2
    assert results[1][0] == fixture.SPEC.files["H007"].filename
    assert results[1][3] == "E805" and "1秒以内" in results[1][4]
    assert results[1][6] == "8"

    # 2回目も同ファイルが時間超過した場合、結果を上書きせず追記する。
    assert main(_params(tmp_path, "H007") + ["--config", str(config)]) == 8
    assert len(_rows(tmp_path / "logs" / "execution_results.csv")) == 3


# Python 3.9として構文解析できることを追加テストでも確認する。
def test_python39_compatible_module_and_new_tests():
    for filename in ("src/positive_data_cleansing.py", "tests/test_system_error_report.py"):
        ast.parse((ROOT / filename).read_text(encoding="utf-8"), feature_version=(3, 9))