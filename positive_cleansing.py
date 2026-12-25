#!/usr/bin/env python3
# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: positive_cleansing.py
# 概要: POSITIVE連携データクレンジング本体のmain関数を呼び出す互換ランチャー。
"""Compatibility launcher for the POSITIVE cleansing validator."""

# メイン処理を本体モジュールから読み込む。
from src.positive_data_cleansing import main


# コマンドラインから直接実行された場合にメイン処理を開始する。
if __name__ == "__main__":
    raise SystemExit(main())
