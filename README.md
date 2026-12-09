# CodeVeil

C 言語のソースツリーに含まれる固有名称を、ローカルで仮名化する Python CLI です。外部で編集した結果を別のディレクトリへ復元し、差分を確認してから明示的に原本へ反映できます。通常のディレクトリ、Git 作業ツリー、SVN 作業コピーで同じ操作を使います。

## インストール

Python 3.10 以上が必要です。Windows、macOS、Linux で同じ pip コマンドを使用できます。Windows では WSL や Docker は不要です。

```sh
python -m pip install .
codeveil --help
```

開発時は `python -m pip install -e ".[test]"` の後に `python -m pytest` を実行します。uv を使う場合は `uv sync --extra test` と `uv run pytest` でも実行できます。

## 架空プロジェクトでの例

原本 `FictionalProject` に `src/FictCo.c` と `src/FictCo.h` がある例です。原本、設定用ディレクトリ、交換用ディレクトリ、復元用ディレクトリを互いに重ならない場所に置きます。次のコマンドの前に、原本の外に空の `exchange` と `restored` を作成します。

```sh
codeveil --config-dir private init
```

`private/codeveil.yaml` に原本の絶対パスと出力するファイルを設定します。Windows の例は `C:/work/FictionalProject` です。内部のファイルパスには全 OS で `/` を使います。設定例と架空の辞書を参照できます。[設定例](examples/codeveil.yaml) · [辞書例](examples/dictionary.yaml)

```sh
codeveil --config-dir private scan --format csv --output private/candidates.csv
codeveil --config-dir private export exchange
```

Scanner の頻度は構文分類と候補文字列ごとに集計します。C ソースは `.c` と `.h` が対象で、位置は 1 始まりの行番号と Unicode コードポイント単位の列番号です。構文エラーは JSON の `diagnostics` または CSV の `parse_error` に現れます。スキャン結果を見て必要な語を辞書に登録します。辞書、スキャン結果、ハッシュを含む `private` は手元に保管し、外部に渡す対象は `exchange/FictionalProject` のみにします。

外部編集後に復元し、差分を確認してから必要に応じて適用します。

```sh
codeveil --config-dir private restore exchange/FictionalProject restored
codeveil --config-dir private diff restored/FictionalProject
codeveil --config-dir private apply restored/FictionalProject
```

新規ファイルや改名後のファイルは、作業ツリー内でのパスを `restore --include src/new.c` で明示します。改名と編集を同時に行った場合は、代わりに `--rename src/old.c src/new.c` を使って旧ファイルの文字コードと保持設定を引き継げます。複数ファイルの場合はオプションを繰り返します。新規ファイルの内容を逆変換しない場合は、同じパスに `--preserve src/new.c` も指定します。消えた許可リスト上のファイルは削除として扱います。改名は差分上、追加と削除になります。

## 設定と検証

- `allow` はファイルの完全な相対パスのリストです。ワイルドカードは使いません。`exclude` は出力対象から除き、`preserve` は対象ファイルの内容をバイト単位で保持します。
- `transform` の `content`、`root_name`、`directory_names`、`file_names` は独立しています。ルート名を変換したときは、export の出力に表示されたルートを restore に渡します。
- 辞書は大文字・小文字を区別します。曖昧な辞書、既存の仮名との衝突、往復で戻らない変換はエラーになります。
- 変換が無効な場所も原語の残存を検査します。意図して許可する場合は、`approved_residuals` の `root`、`path:src/VeilCo.c`、`content:src/VeilCo.c` などに、許可する原語のリストを設定します。
- BOM 付き UTF-8 は BOM で判別します。BOM なしは UTF-8 を優先し、厳密デコードに失敗した場合は CP932 を試します。曖昧な場合は `encoding: cp932` または `encoding: utf-8` を指定します。変換できないバイト列や、同じ文字コードに戻せない文字列はエラーになります。
- 設定ディレクトリは一つのエクスポートの状態を保持します。別の作業を並行して進める場合は設定ディレクトリを分けます。
- `apply` は原本のファイル内容と構成を検証してから兄弟ディレクトリに全変更を準備します。作業ツリーの編集中や、VCS の操作中には適用しないでください。途中で中断した場合に備え、元データは入れ替えが完了するまで兄弟ディレクトリに退避されます。一時領域には原本全体を複製できる容量が必要です。

仮名化済みコードのビルドや意味的等価性は保証されません。パス変換と include 参照、HEW 固有の管理情報の整合性は利用者が確認してください。既知の辞書原語の残存検査は、未知の機密情報やコードの機密性を保証するものではありません。

[初期版仕様](SPEC.md)
