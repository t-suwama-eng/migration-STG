# 案件名: 楽天カード様ID権限管理システム更改プロジェクト
# プロジェクト名: ポジティブ連携クレンジング
# ファイル名: tests/test_jinja_template.py
# 概要: Jinja2テンプレートから生成したH001 CSVが検査処理を通過することを確認する。
# テストに必要なパス操作、テンプレート処理および検査処理を読み込む。
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from src.positive_data_cleansing import load_spec, process_file


# テスト対象プロジェクトのルートディレクトリを特定する。
ROOT = Path(__file__).resolve().parents[1]


# H001テンプレートの描画、CSV保存および検査結果を確認する（入社年月日は必須のため指定する）。
def test_h001_jinja_template_generates_valid_csv(tmp_path):
    environment = Environment(
        loader=FileSystemLoader(ROOT / "templates"),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )
    rendered = environment.get_template("H001_KIHON.csv.j2").render(
        employee_no="000001",
        name="楽天　太郎",
        kana_name="ﾗｸﾃﾝ ﾀﾛｳ",
        hire_date="2025/1/1",
    )
    rendered = rendered.replace("\r\n", "\n").replace("\n", "\r\n")
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    path = input_dir / "H001_KIHON.csv"
    path.write_bytes(rendered.encode("utf-8"))

    spec = load_spec(ROOT / "specs" / "positive_spec.yaml").files["H001"]
    result = process_file("H001", spec, input_dir, tmp_path / "output", tmp_path / "logs")
    assert result.exit_code == 0
