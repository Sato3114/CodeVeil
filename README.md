# CodeVeil

CodeVeil は、C プロジェクトの顧客名や製品名などを別の名前に置き換え、外部で編集した変更を元の名前に戻すためのコマンドラインツールです。たとえば、外部の AI に `FictCo` という顧客名を見せずにコードの修正を依頼したいときに使えます。CodeVeil の処理は手元の端末で完結します。

```text
原本 ── export ──▶ 仮名化した作業コピー ── 外部で編集
                          │
                       restore
                          ▼
                     復元したコピー ── diff で確認 ──▶ apply で原本へ反映
```

外部に渡すのは **内容を確認した作業コピーだけ**です。原本、名前の対応表（辞書）、スキャン・レビュー結果、復元したコピーには元の名前が含まれる可能性があります。外部ツールにそれらの読み取り権限を与えないでください。仮名化は指定した名前を隠すための処理です。共有してよいソースコードかどうかは利用者が判断します。

## インストール

Python 3.10 以上が必要です。Windows、macOS、Linux に対応し、Windows では WSL や Docker は不要です。

1. このリポジトリをクローンするか、GitHub の **Code → Download ZIP** から取得して展開します。
2. ターミナルで、ダウンロードした `pyproject.toml` があるフォルダーを開きます。
3. 仮想環境を作り、使用する端末に合ったコマンドで有効にします。仮想環境に入れたライブラリは、ほかの Python プロジェクトと分けて管理できます。

```sh
python -m venv .venv
```

| 端末 | 有効化コマンド |
| --- | --- |
| Windows PowerShell | `.\.venv\Scripts\Activate.ps1` |
| Windows コマンドプロンプト | `.venv\Scripts\activate.bat` |
| macOS / Linux の bash・zsh | `source .venv/bin/activate` |

```sh
python -m pip install .
codeveil --help
```

`python` が見つからない場合、Windows では最初のコマンドに `py -3`、macOS / Linux では `python3` を試してください。仮想環境を有効にできない場合の実行方法もあります。 [使い方ガイド](docs/USAGE.md#仮想環境を有効にできないとき)

## まず架空のプロジェクトで試す

### 1. サンプルと作業場所を用意する

仮想環境を有効にした端末で、リポジトリの外に空のフォルダーを作り、そのフォルダーに移動します。以下のコマンドはすべてそこから実行します。

```sh
mkdir FictionalProject
mkdir exchange
mkdir restored
codeveil --config-dir private init
```

`FictionalProject/main.c` をテキストエディターで作り、次の内容を UTF-8（BOM なしでも可）で保存します。Windows でファイル名に `.txt` が付かないように確認してください。

```c
int FictCo_limit = 10;
```

### 2. どのファイルを渡し、どの名前を隠すか指定する

`private/codeveil.yaml` の内容を以下に置き換えます。`original` には、手順1で作った `FictionalProject` の絶対パスを入力してください。サンプルの `/path/to/...` は各自の実際のパスに置き換えます。Windows でも `C:/work/demo/FictionalProject` のように `/` を使えます。

```yaml
original: "/path/to/demo/FictionalProject"
allow:
  - main.c
match_mode: words
```

次のコマンドで、選んだファイルから名前の候補を探せます。出力の中に `FictCo` が見つかるはずです。候補のうち、実際に隠す名前は利用者が選びます。

```sh
codeveil --config-dir private scan --format csv --output private/candidates.csv
```

`private/dictionary.yaml` の内容を以下に置き換えます。`FictCo` が原本にある名前、`VeilCo` が外部向けの名前です。

```yaml
FictCo: VeilCo
```

### 3. 作業コピーを作り、編集する

`match_mode: words` では、単語として区切れる辞書語を自動置換します。先に `review` を実行すると、置換予定と、大文字・小文字の違いや単語の途中の一致など確認が必要な候補をまとめて見られます。判断の保存方法は [使い方ガイド](docs/USAGE.md#曖昧な一致を確認する)を参照してください。

```sh
codeveil --config-dir private review
codeveil --config-dir private export exchange
```

`exchange/FictionalProject/main.c` を開き、`int VeilCo_limit = 10;` になっていることを確認します。外部での編集を試すため、**こちらのファイル**の `10` を `20` に変えて保存してください。

実際の利用でも、外部に渡す前に作業コピーの中身を確認します。別の端末やフォルダーへコピーする場合は、作業コピーのルートにある隠しファイル `.codeveil-session.json` も一緒に渡します。これは同じエクスポートから作られたコピーかを確認するための識別ファイルです。

### 4. 元の名前に戻し、差分を確認する

```sh
codeveil --config-dir private restore exchange/FictionalProject restored
codeveil --config-dir private diff restored/FictionalProject
```

`restore` は `restored/FictionalProject` に新しいコピーを作ります。差分の `-` は原本の行、`+` は復元後の行です。表示例では名前が `FictCo` に戻り、値だけが変わっています。

```diff
-int FictCo_limit = 10;
+int FictCo_limit = 20;
```

この時点で原本にはまだ `10` が残っています。反映する場合だけ、以下を実行します。

```sh
codeveil --config-dir private apply restored/FictionalProject
```

## 実際のプロジェクトで使うとき

- `allow` に共有するファイルを指定します。たとえば `"**/*.c"` は階層を問わず C ソースを選びます。`exclude` には共有対象から外すパスを指定できます。
- 対応表は大文字・小文字を区別します。原本名に `FictCo` と `FICTCO` があれば、それぞれの扱いを決めてください。
- 既知の名前が未承認のまま残っていれば、エクスポートは止まります。初期設定ではファイルの中身だけを変換するので、ファイル名やフォルダー名に顧客名を使っている場合も報告されます。
- 削除や改名が差分に含まれる場合は、内容を確認して `apply --allow-delete` を使います。エクスポートした原本ファイルに別の変更を加えた場合は、そのまま適用できません。

| 読みたいこと | 参照先 |
| --- | --- |
| 実際の設定、よくあるエラー、手動復旧 | [使い方ガイド](docs/USAGE.md) |
| 設計の意図、コマンドごとの処理、データの扱い | [設計・動作仕様](SPEC.md) |
| 設定ファイルと辞書の全体例 | [設定例](examples/codeveil.yaml) ・ [辞書例](examples/dictionary.yaml) |

開発用のテストは `python -m pip install -e ".[test]"` の後、`python -m pytest` で実行できます。

## ライセンス

CodeVeil は MIT ライセンスで公開しています。 [LICENSE](LICENSE)

実行時ライブラリの PyYAML、py-tree-sitter、tree-sitter-c は pip が個別の依存パッケージとしてインストールします。各パッケージには上流のライセンスが適用されます。 [PyYAML](https://github.com/yaml/pyyaml) · [py-tree-sitter](https://github.com/tree-sitter/py-tree-sitter) · [tree-sitter-c](https://github.com/tree-sitter/tree-sitter-c)
