# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: tests/test_report_history.py
# 概要: Report_logの履歴集約、二重計上防止、昇順、実行回数および空ログ時を確認する。
"""履歴レポートの回帰テスト。"""

# 標準ライブラリ・pytest・実装のレポートAPIを読み込む。
import ast
import csv
from datetime import datetime
from pathlib import Path

import pytest

import src.positive_data_cleansing as cleansing
from src.positive_data_cleansing import FileResult, JST, REPORT_HEADER, main, write_report


ROOT = Path(__file__).resolve().parents[1]


# Run_logの形式と同じ過去ログを作成する。
def run_log(log_dir: Path, file_id: str, stamp: str, counts=(11, 3, 8), elapsed="0.004") -> None:
    start = datetime.strptime(stamp, "%Y%m%d%H%M%S")
    date_time = start.strftime("%Y/%m/%d %H:%M:%S")
    text = "\n".join([
        date_time + ".000 INFO 処理開始 ファイル名=" + file_id + "_SAMPLE.csv",
        date_time + ".010 INFO 入力件数=" + str(counts[0]),
        date_time + ".011 INFO 正常件数=" + str(counts[1]),
        date_time + ".012 ERROR エラー件数=" + str(counts[2]),
        date_time + ".013 INFO エラーLOG=Err_log.csv",
        date_time + ".014 INFO 処理終了 所要時間=" + elapsed + "秒",
    ])
    (log_dir / ("Run_log_" + file_id + "_" + stamp + ".log")).write_text(text + "\n", encoding="utf-8")


def report_rows(path: Path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def result(file_id: str, stamp: str, counts=(11, 3, 8), elapsed=0.004):
    return FileResult(file_id, file_id + "_SAMPLE.csv", counts[0], counts[1], counts[2],
                      counts[2], 0, None, None,
                      datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=JST), elapsed)


# ログのない状態はヘッダーのみ、実行1回は1行になることを確認する。
def test_no_logs_writes_header_only(tmp_path):
    out = tmp_path / "Report_log_20261201000000.csv"
    write_report(out, [])
    assert report_rows(out) == [REPORT_HEADER]


def test_first_execution_uses_current_result(tmp_path):
    out = tmp_path / "Report_log_20261201000000.csv"
    write_report(out, [result("H001", "20261203182226")])
    assert report_rows(out) == [REPORT_HEADER, ["H001", "2026/12/03", "18:22:26", "11", "3", "8", "0.004"]]


# Run_logと既存Report_logの両方を読み込み、重複を避け、ファイルID・日付・時刻で並べる。
def test_collects_reports_and_runs_sorted_and_deduplicated(tmp_path):
    old = tmp_path / "Report_log_20261202000000.csv"
    old.write_text("\r\n".join([
        ",".join(REPORT_HEADER),
        "M001,2026/12/01,10:00:00,4,4,0,0.021",
        "H001,2026/12/03,18:22:26,0,0,0,9.999",  # Run_log優先
        "H001,2026/12/01,09:00:00,1,1,0,0.001",
    ]), encoding="utf-8")
    run_log(tmp_path, "H001", "20261203182226")
    run_log(tmp_path, "H001", "20261202100102", (7, 7, 0), "0.200")
    out = tmp_path / "Report_log_20261204140000.csv"
    write_report(out, [result("H001", "20261203182226", (99, 99, 0)),
                       result("M011", "20261203100000", (2, 2, 0))])
    rows = report_rows(out)
    assert rows[0] == REPORT_HEADER
    assert [(r[0], r[1], r[2]) for r in rows[1:]] == [
        ("H001", "2026/12/01", "09:00:00"),
        ("H001", "2026/12/02", "10:01:02"),
        ("H001", "2026/12/03", "18:22:26"),
        ("M001", "2026/12/01", "10:00:00"),
        ("M011", "2026/12/03", "10:00:00"),
    ]
    assert rows[3] == ["H001", "2026/12/03", "18:22:26", "11", "3", "8", "0.004"]
    assert len({tuple(row[:3]) for row in rows[1:]}) == len(rows) - 1
    # 次回も全Reportを再読込するが累積行が増殖しない。
    write_report(tmp_path / "Report_log_20261205000000.csv", [])
    assert report_rows(tmp_path / "Report_log_20261205000000.csv") == rows
    assert old.read_text(encoding="utf-8").startswith(",".join(REPORT_HEADER))


# 実ツールを2回実行すると新レポートに両世代が含まれることを確認する。
def test_two_cli_executions_carry_history(tmp_path, monkeypatch):
    import tests.test_positive_cleansing as fixture

    input_dir = tmp_path / "input"
    input_dir.mkdir()
    file_id = "H001"
    fixture.write_valid(input_dir / fixture.SPEC.files[file_id].filename, file_id)
    times = [datetime(2026, 12, 3, 18, 22, 25, tzinfo=JST),
             datetime(2026, 12, 3, 18, 22, 27, tzinfo=JST)]
    generation = [0]
    # 親・fork子プロセスのJST現在時刻を各実行ごとに固定する。
    monkeypatch.setattr(cleansing, "_now", lambda: times[generation[0]])
    params = ["H001", "--input-dir", str(input_dir), "--output-dir", str(tmp_path / "output"),
              "--log-dir", str(tmp_path / "logs")]
    assert main(params) == 0
    first = tmp_path / "logs" / "Report_log_20261203182225.csv"
    first_bytes = first.read_bytes()
    generation[0] = 1
    assert main(params) == 0
    second = tmp_path / "logs" / "Report_log_20261203182227.csv"
    assert first.read_bytes() == first_bytes
    assert second.is_file()
    assert len(report_rows(first)) == 2
    assert [row[2] for row in report_rows(second)[1:]] == ["18:22:25", "18:22:27"]
    assert len(list((tmp_path / "logs").glob("Report_log_*.csv"))) == 2


def test_invalid_cli_does_not_generate_report(tmp_path, capsys):
    assert main(["INVALID", "--log-dir", str(tmp_path)]) == 8
    reports = list(tmp_path.glob("Report_log_*.csv"))
    assert len(reports) == 1
    assert report_rows(reports[0]) == [REPORT_HEADER]
    assert "E804" in capsys.readouterr().err


def test_old_report_only_and_bad_run_log_failure(tmp_path):
    (tmp_path / "Report_log_20261201000000.csv").write_text(
        ",".join(REPORT_HEADER) + "\r\nH005,2026/12/01,12:00:00,1,1,0,0.003", encoding="utf-8")
    write_report(tmp_path / "Report_log_20261202000000.csv", [])
    assert report_rows(tmp_path / "Report_log_20261202000000.csv")[1][0] == "H005"
    (tmp_path / "Run_log_H001_20261202000000.log").write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError, match="Run_log_H001"):
        write_report(tmp_path / "Report_log_20261203000000.csv", [])
    assert not (tmp_path / "Report_log_20261203000000.csv").exists()


# Python 3.9で読み取れない構文が本体・追加テストに含まれないことを確認する。
def test_python39_syntax():
    for name in ("src/positive_data_cleansing.py", "tests/test_report_history.py"):
        source = (ROOT / name).read_text(encoding="utf-8")
        ast.parse(source, filename=name, feature_version=(3, 9))