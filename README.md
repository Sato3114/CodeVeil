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

Scanner の頻度は構文分類と候補文字列ごとに集計します。C ソースは `.c` と `.h` が対象で、位置は 1 始まりの行番号と Unicode コードポイント単位の列番号です。構文エラーは JSON の `diagnostics` または CSV の `parse_error` に現れます。複数行コメントの部分候補も実際の行・列を記録します。マクロ分類は選択済みの C ソースとヘッダーで検出した定義名に基づく推定です。Makefile なども調べる場合は `scan --text` を追加します。CSV は数式として解釈されやすいセルにアポストロフィを付けます。元の値が必要な場合は JSON を使用してください。スキャン結果を見て必要な語を辞書に登録します。辞書、スキャン結果、ハッシュを含む `private` は手元に保管し、外部に渡す対象は `exchange/FictionalProject` のみにします。外部エージェントから原本と設定ディレクトリへの読み取りも隔離してください。仮名化済みツリーは独立した Git リポジトリとして利用できます。`.git`、`.svn` と `.gitignore`、`.gitattributes`、`.gitmodules` などはエクスポート・復元から除外されます。

外部編集後に復元し、差分を確認してから必要に応じて適用します。

```sh
codeveil --config-dir private restore exchange/FictionalProject restored
codeveil --config-dir private diff restored/FictionalProject
codeveil --config-dir private apply restored/FictionalProject
```

新規ファイルは逆変換後の原本相対パスが `allow` に一致し、`exclude` に一致しなければ復元候補になります。許可リスト外のファイルを意図的に追加するには、作業ツリー内でのパスを `restore --include src/new.c` で指定します。除外設定が優先されます。改名と編集を同時に行った場合は、`--rename src/old.c src/new.c` で旧ファイルの文字コードと保持設定を引き継げます。`--include` で加えたファイルの内容を逆変換しない場合は `--preserve src/new.c` も指定します。

`restore` は追加・変更・削除の一覧を表示します。作業ツリーから消えたエクスポート済みファイルは削除候補です。改名の旧パスも削除に含まれます。`diff` を確認して削除を適用する場合のみ、`codeveil --config-dir private apply --allow-delete restored/FictionalProject` を実行します。

## 設定と検証

- `allow`、`exclude`、`preserve` は完全一致パスまたは glob を受け付けます。`*` は同一階層でゼロ文字以上、`?` は同一階層の1文字、階層全体を表す `**` はゼロ階層以上に一致します。`**/*.c` はルート直下にも一致します。区切りは `/` で、すべての OS で大文字・小文字を区別します。`exclude` が優先され、`preserve` は選択済みファイルの内容変換を省きます。
- `transform` の `content`、`root_name`、`directory_names`、`file_names` は独立しています。ルート名を変換した場合は、export が表示したルートを restore に渡します。名前変換が無効な状態で C の include パスが内容変換で変わる場合、export は警告します。
- 辞書は大文字・小文字を区別します。曖昧な辞書、既存の仮名との衝突、往復で戻らない変換はエラーになります。変換を無効にした場所も原語の残存を検査します。意図して許可する場合は `approved_residuals` の `root`、`path:src/VeilCo.c`、`content:src/VeilCo.c` などに許可する原語を指定します。
- BOM 付き UTF-8 は BOM で判別します。BOM なしは既定で UTF-8 を優先し、厳密デコードに失敗した場合は CP932 を試します。`encoding_overrides` には原本相対パスか glob と、`utf-8`、`utf-8-sig` または `cp932` を指定できます。完全一致が優先され、複数の glob が異なる文字コードを指定する場合はエラーです。既存ファイルの復元先には記録済みの文字コードを使います。編集側で文字コードが変わった場合や判定が曖昧な場合は、`restore --input-encoding src/example.c utf-8` のように編集側の文字コードを指定します。
- 設定ディレクトリは1件のエクスポート状態を保持します。別の作業には別の設定ディレクトリを使います。既存セッションを置き換える場合は `export --replace-session` を指定し、新しい出力先を使います。旧版の状態ファイルを利用中の場合も、新しいセッションでエクスポートし直してください。

## 適用と復旧

`apply` はエクスポート時に選択された原本ファイルの内容と、適用先のパス衝突を検証します。対象外のビルド成果物やログの更新は、適用先と衝突しない限り妨げになりません。原本ルートや未変更ファイルは置き換えず、変更ファイルは同じディレクトリ内の一時ファイルから置換します。既存ファイルを上書きしないよう、新規ファイルは排他的に作成します。通常の削除で空になったディレクトリは保持し、改名などを妨げる場合に限って、削除予定ファイルだけを含むディレクトリを取り除きます。

変更・削除の前に、設定ディレクトリの `.codeveil-recovery` 内に元ファイルをバックアップします。通常の I/O 失敗時は実行済みの操作を巻き戻します。巻き戻しに失敗した場合は、エラーに表示されたバックアップの `plan.json` で対象を確認し、`files/` から原本へ戻してください。追加予定ファイルが残った場合は、事前から存在したファイルでないことを確認してから取り除きます。強制終了や電源断からの自動復旧には対応していません。強制終了後の `state.lock` は、実行中の処理がないことを確認し、残っているバックアップを確認したうえで削除できます。適用中は、エディタ、ビルド、VCS などから原本を同時に変更しないでください。

仮名化済みコードのビルドや意味的等価性は保証されません。パス変換と include 参照、HEW 固有の管理情報の整合性は利用者が確認してください。既知の辞書原語の残存検査は、未知の機密情報やコードの機密性を保証するものではありません。

[初期版仕様](SPEC.md)
