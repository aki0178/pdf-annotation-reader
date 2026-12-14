# PDF注釈リーダー

Windows 11向け、自分専用のPDF注釈リーダー。Intel MacBookでもソースから動作確認できる構成にしている。

バージョンは `VERSION.txt` に記載する。配布用ZIPのファイル名は `pdf-annotation-reader.zip` で固定する。

## 現在の実装範囲

第0〜3段階の試作。

- PDF表示、ページ移動、ズーム
- ファイルを開いた瞬間に同じ場所へ `.bak` 作成
- テキスト／テキストボックス／長方形／楕円注釈
- クイック編集（文字サイズ、文字色、背景、枠線、枠線種類）
- 文字にフィット
- クリック選択でサイズ変更モード、再クリックで角度変更モード
- 角度変更は対象注釈の中心を軸に行う
- 基準線ミラー、点対称、基準点へ移動、基準線へ整列
- 基準線コマンドは矩形選択のようにドラッグして線を作成し、点コマンドはクリックで基準点を作成する。作成後はEnterで実行し、Enter前はドラッグ／クリックで再作成できる。Escで中止
- 「図形もミラー」チェックで、形状・向きも反転するか位置だけ反転するかを選択
- AutoCAD式矩形選択（右方向=Window、左方向=Crossing）。空白クリックまたはEscで選択解除
- Shift固定移動、Ctrlドラッグ複製
- キーボード移動・形状変更、コピー／貼り付け、複製、削除
- Undo／Redo
- 注釈一覧
- 標準注釈として保存し、Appearance Streamと日本語フォントのサブセット埋め込みを行う
- 設定ファイルによる調整値の外部化

OCR、図形検出・図形追従、レイヤー、固定版書き出しは、モジュール境界だけを用意し、後段で実装する。

## 設定ファイル

- `config/defaults.toml`: 同梱既定設定。初期段階では全項目を開放して記述
- `config/user.toml`: ユーザー上書き設定

既定フォントは「MS Pゴシック」。同フォントがない環境では、設定の代替フォント候補から使えるものを選び、保存時に警告する。

角度変更は対象注釈の中心を軸に行う。通常時の角度刻み、Shift時の角度刻み、角度表示は `config/defaults.toml` の `[rotation]` で指定できる。

設定ファイルは最終的にアプリ内格納とする。初期段階ではプロジェクト内の `config/` に分離している。

## まず試す

ZIPを展開して、Macでは `install-mac.command`、Windowsでは `install-windows.bat` を最初に1回実行する。初回は仮想環境作成と依存関係のインストールを行うため、少し時間がかかる。

Windowsではデスクトップに「PDF注釈リーダー」ショートカットができる。新しい `pdf-annotation-reader.zip` をダウンロードフォルダへ置いておけば、起動時に自動で取り込む。

Macでは、最初に1回だけ `install-mac.command` を実行する。以後は `~/Applications/PDF注釈リーダー.command` をダブルクリックして起動する。

新しい `pdf-annotation-reader.zip` をダウンロードフォルダへ置いておけば、ランチャー起動時に自動で取り込み、検疫属性も外す。展開や `xattr` の手作業は不要。

`config/update_url.txt` にZIPの固定URLを書けば、起動時に自動ダウンロードして更新する。

## Windows 11での起動

Python 3.12を用意して、プロジェクトフォルダで実行する。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
.venv\Scripts\python -m pdf_annotation_reader samples\sample-drawing.pdf
```

## Intel Macでの起動

macOS 12想定の固定版を使う。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
PYTHONPATH=src python -m pdf_annotation_reader samples/sample-drawing.pdf
```

MacにはMS Pゴシックがないため、保存時は代替フォントで埋め込む。Windows実機ではMS Pゴシックを使う。

## テスト

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Windowsでは `.venv\Scripts\python -m unittest discover -s tests -v`。

## GitHub自動更新

リポジトリ: https://github.com/aki0178/pdf-annotation-reader

`main` へ更新すると、GitHub Actionsが `scripts/release.sh` を実行し、固定名の `pdf-annotation-reader.zip` をReleaseへ公開する。Release処理の変更は通常ファイルである `scripts/release.sh` 側で行う。Mac/Windowsランチャーは起動時に最新版を自動ダウンロードする。

## ドキュメント

- [開発履歴](docs/development-history.md)
- [仕様案](docs/spec.md)
- [要件一覧](docs/requirements.md)
- [実現可能性確認](docs/feasibility.md)
- [既存アプリ比較](docs/existing-apps.md)
