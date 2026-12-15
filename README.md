# NeptuneMemory を手元と AgentCore Runtime で試す

「注文 CSV の先頭に BOM を付ける」というルールを登録し、別のセッションから決定の理由までたどるサンプルです。[NeptuneMemory](https://github.com/aws/neptune-memory/tree/f559f08509266b33216d00b9970b1b212cd6e0d9) の MCP サーバーを Python から標準入出力で呼び出します。

| 試すこと | 実装 | 確認する結果 |
| --- | --- | --- |
| 決定とルールを登録 | [DecisionRecord と ConstraintAdd](demo.py#L36-L68) | 注文のルールが 0 件から 1 件に増える |
| 別セッションで取得 | [ConstraintList と GraphQuery](demo.py#L70-L104) | 注文は 1 件、在庫は 0 件。Excel で商品名が文字化けしたという発言まで取得できる |
| 表現を変えて検索 | [GraphSearch と ProcedureGet](demo.py#L106-L137) | 「注文ファイルの検査方法」で「注文CSVの確認」が見つかる |

## 準備

**AWS の利用料金が発生します。** バージニア北部にパブリック接続を有効にした検証用グラフを作成します。検証用の AWS アカウントとサンプルデータを使ってください。グラフの自動停止後もストレージ料金がかかります。

Git、[uv](https://docs.astral.sh/uv/) と AWS 認証情報を用意します。AgentCore Runtime まで試す場合は Linux ARM64 イメージをビルドできる Docker も必要です。

```bash
git clone https://github.com/yuu551/neptune-memory-agentcore-sample.git
cd neptune-memory-agentcore-sample
uv sync --frozen
export AWS_DEFAULT_REGION=us-east-1
export NEPTUNE_GRAPH_REGION=us-east-1
```

Python 3.13、NeptuneMemory 2.45.2、MCP Python SDK 1.30.0、Boto3 1.44.23 を使用します。NeptuneMemory の取得元は [pyproject.toml](pyproject.toml) に固定しています。名前付きプロファイルを使う場合は `AWS_PROFILE` を設定してください。

## 手元で試す

Neptune Analytics のグラフの作成・取得・起動・読み書き・削除と、Amazon Bedrock の Titan Text Embeddings V2 の呼び出し権限が必要です。

```bash
uv run --frozen demo.py create
uv run --frozen demo.py write
uv run --frozen demo.py read
uv run --frozen demo.py procedure
```

`write` と `read` の `session/s-` で始まる ID を見比べてください。`read` では次の結果を確認できます。

```text
orders 1 ['注文CSVの先頭にBOMを付ける']
inventory 0 []
決定 BOM付きUTF-8
発言 経理で注文CSVをExcelで開くと商品名が文字化けしたので、BOM付きUTF-8にします。
```

手元での検証が終わったらグラフを削除します。スナップショットは取得しません。

```bash
uv run --frozen demo.py delete
```

## AgentCore Runtime でも試す

[app.py](app.py) が HTTP の `/invocations` で処理名を受け取り、同じコンテナで NeptuneMemory を起動します。生成 AI がツールを選択する処理は含みません。各コマンドを順番に実行してください。

[runtime.py](runtime.py) は検証用の ECR リポジトリ、IAM ロール、AgentCore Runtime を作成します。実行するユーザーにはこれらの作成・参照・削除、イメージのプッシュ、IAM ロールへのポリシー設定と `iam:PassRole`、Runtime の呼び出しとセッション停止、関連するロググループやワークロード ID の削除などの権限が必要です。

```bash
docker build --platform linux/arm64 --provenance=false -t nm-rt-demo .
uv run --frozen demo.py create
uv run --frozen runtime.py deploy
```

`READY` が表示されたら実行します。呼び出すたびに新しい `runtimeSessionId` を指定し、処理後にセッションを終了します。

```bash
uv run --frozen runtime.py write
uv run --frozen runtime.py read
uv run --frozen runtime.py procedure
```

`ScopeCreate` でアクセス拒否になった場合は、実行ロールに `neptune-graph:StartGraph` があるか確認してください。[Neptune Graph Sessions の自動起動](https://docs.aws.amazon.com/neptune-analytics/latest/userguide/managing-sessions-auto-stop-start.html)に必要な権限です。サンプルの実行ロールには付与済みです。

### 後片付け

```bash
uv run --frozen runtime.py cleanup
uv run --frozen demo.py delete
```

途中で中断した場合も作成したリソースを削除してください。`.nm-runtime.json` と `.nm-demo-graph` は削除に使うため、後片付けが終わるまで同じディレクトリに残してください。`DELETING` は削除処理中を示します。作成中に中断した場合は AWS 側でもリソースの有無を確認してください。
