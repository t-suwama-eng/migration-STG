# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: SYSTEM_ERROR_TIMEOUT_CHANGELOG.md
# 概要: E8xx/E900時Report_logとE805タイムアウトの改訂仕様・試験・資料影響箇所。

## 今回の解釈と実装

- E800は新しい単独コードではなく、E801/E802/E803/E804/**E805** の全体を指す総称とした。これらまたはE900が一つでも発生したCLI実行のReport_logは**ヘッダーのみ**。E101～E103/E201～E204だけであれば過去Report_logとRun_logを従来どおり累積する。今回の異常レポート生成のために過去履歴は読み込まないが、旧レポートは削除しない。
- E804のCLI対象指定不正／設定ファイル不正でも、Report_logをlogsへヘッダーのみ生成する。argparse自体による入力形式エラーは対象外。
- タイムアウトはE805。設定値は `config/settings.ini [execution] file_timeout_seconds`（初期値300、1以上の整数）。子プロセス停止後、該当ファイルのRun_logとErr_log CSVは作らない。検査実行中のログは一時領域に保持し、子プロセスの正常終了を確認してから公開する。`ALL`では後続ファイルを継続し、最終終了8。
- `execution_results.csv` は**ツール本体**が `--log-dir`（既定 `logs/`）に出力する方式を採用。UTF-8/CRLF、7列 `ファイル名,実施年月日,実施時刻,エラーコード,エラー内容,所要時間,終了コード`、E805発生ごとに追記。既存同名ファイルのヘッダー不整合はE803。標準エラーにもE805を表示する。テストキットの `runtime_results/execution_results.csv`（case_id/title/result等14列）とは別物として同名でも格納先とスキーマを区別。
- 出力先の書込失敗（E803）で成果物が作れないケースについては、標準エラーにE803を出す。既存ファイルの破損を新レポートに波及させないため、異常時はヘッダーだけで書く。

## コード・テストへの影響

- `src/positive_data_cleansing.py`: `ERROR_MESSAGES` にE805、`FileResult` に `error_code/error_message` を追加。`process_file` の監視・一時出力、`write_timeout_result`、`write_report` のヘッダーのみモード、`main` のE8xx/E900判定とE804早期終了処理を変更。
- `tests/test_positive_cleansing.py`: 既存タイムアウト期待値をE900＋Err_logからE805＋Err_log/Run_logなしへ改訂。
- `tests/test_report_history.py`: 不正対象指定時のヘッダーのみReport_logに改訂。
- `tests/test_system_error_report.py`: 全E801～E805/E900の履歴抑制、実入力なしE801、不正設定E804、子プロセスを停止するALL実行とE805のみCSV除外・次ファイル継続・execution_results追記、Python 3.9構文を検証。

## 既存単体テストキットへの影響（原本ZIPは未変更）

対象: `positive_cleansing_unit_test_kit_timeout_revised_h005_0-9_00-15_h001_m001_m011_m012.zip`

- **T001**: H007タイムアウトでE900＋Err_log 1・Run_log 1から**E805＋Err_log 0・Run_log 0・Report_logはヘッダーのみ・logs/execution_resultsにE805 1行**へ変更。終了8は維持。
- **T002**: ALL実行でH007のみE805、H007にErr_log/Run_logを作らず、正常な他9ファイルは従来どおり出力。Report_logはヘッダーのみ。`logs/execution_results.csv` にH007のE805が1行。終了8と後続実行継続は維持。
- **T003**: 300秒のデフォルト設定確認は変更なし。
- **T004～T006**: 不正設定は引き続きE804／終了8だが、今回からReport_logをヘッダーのみで作成する。
- `machine_manifest.json`: T001/T002のexpected_errors（E900→E805）と、expected_output_csvs、集計件数、T004～T006のヘッダーのみReport_logの期待値を改訂する必要あり。
- `run_all_cases.py`: `validate_revised_logs` の「Run_log件数=parsed件数」「Report_log行数=parsed件数＋1」をタイムアウト時に適用できない。さらにT001/T002だけでなく、既存のE801/E802/E803/E804/E900が発生する他ケースでも**Report_logの期待行数をヘッダー1行に変更**する必要がある。E805の異常ファイルをRun_log/Err_logの照合から除外し、ヘッダーのみReport_logと `--log-dir/execution_results.csv` のE805詳細を照合する。キットの結果集計CSV（14列）は従来どおり別場所へ出力。旧実行証跡は新仕様の合否判定に使用しない。

## レポート個別試験RP01～RP04への影響（原本XLSXは未変更）

- **RP01**: ALL正常、ヘッダー＋10行、累積履歴昇順。変更なし。
- **RP02**: 二世代目の履歴累積（前回10＋今回10でヘッダー＋20行、実施時刻の衝突なしを前提）維持。従来の「今回だけ10行」は不可。
- **RP03**: INVALIDでE804／終了8。**従来のReport_logなしからヘッダーのみ1ファイルへ変更**。Err_log/Run_logはなし。
- **RP04**: 単体H001正常、ヘッダー＋1行。変更なし。
- **追加試験候補**: 過去レポートが存在した状態でE801/E802/E803/E804/E805/E900を起こし、各回の新Report_logがヘッダーのみか、旧レポート不変か確認。E805の実行結果CSVと通常ログ抑止を独立に確認する。

## 実行手順書への影響（原本XLSXは未変更）

対象: `POSITIVE連携データクレンジング_実行手順書_20261216修正版.xlsx`

- 実行時の異常判定・復旧／ログ回収手順: タイムアウトのE900表記をE805へ変更し、E805時は`Err_log`/`Run_log`なし、`logs/execution_results.csv`でエラーを確認・回収するよう改訂。
- `Report_log`の回収・行数チェック: E8xx/E900時は入力の有無や過去履歴に関係なくヘッダー1行のみを正常な異常時出力として扱い、E804（CLI不正、設定不正）も回収対象に追加。
- ALL実行で異常ファイルを後続に波及させない継続運用、終了8のジョブ監視は変更なし。CSVの書込み不可はE803として標準エラーを確認。

## PG設計書v0.4への影響（原本XLSXは未変更）

対象: `POSITIVE連携データクレンジング_PG設計書_v0.4.xlsx`

- **1. 本書の全体説明／設計の要点（制御・基本原則）**: タイムアウトをE900→E805へ変更、ログ未生成・execution_results出力・終了8の扱いを追加。
- **3. 処理概要・データフロー／7～10. CSV処理・タイムアウト設計**: 子プロセス監視時の一時ログ保持と正常終了時の公開、強制停止時の破棄を追記。
- **5. モジュール・クラス・関数**: `write_timeout_result`、`write_report(header_only)`、`FileResult.error_code/error_message`、`main`分岐を追加。
- **6. CLI・実行IF**: `--log-dir/execution_results.csv` の出力先とE804の空レポートを追記。
- **11. 出力・ログ／12～13. エラー処理**: E8xx/E900の新レポートはヘッダーのみ、E805は実行ログ・エラーCSVを生成しないこと、execution_resultsの7列とキット用CSVとの差異を追加。
- **14. テスト・保守**: T001～T006・RP01～RP04の期待値変更と新pytestを追加。

## 検証

- ツール側 `pytest -q`: **107 passed**（旧97件＋新規10件、Python 3.12環境）。Python 3.9構文は`ast.parse(feature_version=(3, 9))`で検証。Python 3.9 RHEL実機試験は未実施。
- 上記の既存テストキットZIPは旧E900の期待値を固定しているため、変更せずに再実行した場合のT001/T002は新仕様に適合しない。キット改訂・証跡再取得は別作業。