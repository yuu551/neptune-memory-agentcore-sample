# Strands Harness と NeptuneMemory を AgentCore Runtime で使う

手元で Claude Haiku 5.5 に注文 CSV のルールを伝え、同じ [agent.py](agent.py) を Amazon Bedrock AgentCore Runtime にデプロイします。デプロイ先に送るのは質問だけです。登録したルールと発言を同じ Neptune Analytics のグラフから取得できるか試します。

[Strands Harness](https://github.com/strands-agents/harness-sdk/tree/main/harness-py) の `create_harness` で、呼び出しごとに新しいエージェントを作ります。`session=False` と `memory=False` を指定し、組み込みの履歴保存と長期記憶は無効にしています。NeptuneMemory は標準入出力で接続する MCP サーバーです。

## 準備

**AWS の利用料金が発生します。** バージニア北部にパブリック接続を有効にした検証用のグラフを作成します。検証用の AWS アカウントでサンプルデータだけを使ってください。グラフの自動停止後もストレージ料金がかかります。

- Git、uv、AWS の認証情報を用意します。デプロイには Linux ARM64 イメージをビルドできる Docker も必要です。
- [Claude Haiku 5.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html) の米国推論プロファイル `us.anthropic.claude-haiku-5-5` と Amazon Titan Text Embeddings V2 を呼び出せる環境を使います。モデル一覧に表示されてもアカウントによっては利用できません。
- Neptune Analytics のグラフの作成、取得、起動、クエリの実行、削除が必要です。Graph Sessions では `neptune-graph:StartGraph` も許可してください。
- Runtime のデプロイと削除には、ECR、実行ロールの作成とポリシー設定、`iam:PassRole`、`bedrock:GetInferenceProfile`、AgentCore Runtime の管理・呼び出し・セッション停止、関連するワークロード ID とロググループの削除権限などを使います。実行ロールの設定は [runtime.py](runtime.py#L50-L118) にあります。

```bash
git clone https://github.com/yuu551/neptune-memory-agentcore-sample.git
cd neptune-memory-agentcore-sample
uv sync --frozen
export AWS_DEFAULT_REGION=us-east-1
export NEPTUNE_GRAPH_REGION=us-east-1
uv run --frozen graph.py create
```

必要に応じて事前に `AWS_PROFILE` を設定します。Python 3.13、strands-harness 0.7.0、strands-agents 1.69.0、[NeptuneMemory 2.45.2](https://github.com/aws/neptune-memory/tree/f559f08509266b33216d00b9970b1b212cd6e0d9) を使用しています。

## 1. 手元で決定とルールを登録する

`--record` を付けると登録用の MCP ツールもエージェントに渡します。登録は一度だけ実行します。コマンドを繰り返すと決定やルールが重複する場合があります。

```bash
uv run --frozen agent.py --record '注文プロジェクトの決定とルールを登録して。発言は「経理で注文CSVをExcelで開くと商品名が文字化けしたので、BOM付きUTF-8にします。」です。ルールは「注文CSVの先頭にBOMを付ける」です。'
```

実行結果の「ツール」に `DecisionRecord` と `ConstraintAdd` が含まれるか確認します。表示される文章やツールの順序は実行ごとに変わります。

## 2. 手元の別セッションから確認する

```bash
uv run --frozen agent.py '注文CSVのBOMって外してもいいんでしたっけ？ 決めたときの発言も教えてください。'
```

`ConstraintList` でルールを取得します。[decision_evidence](agent.py#L64-L81) はサンプルで定義した Strands ツールです。モデルに自由なクエリを実行させず、ルール ID だけを受け取って NeptuneMemory の `GraphQuery` に固定の openCypher クエリを渡します。元の発言にある Excel での文字化けまで取得できるか確認してください。

注文と在庫でスコープを分ける例も試せます。スコープは記憶を整理する単位です。アクセス制御には別途認可が必要です。

```bash
uv run --frozen agent.py --record '在庫プロジェクト（inventory）を作成してください。ルールや決定は登録しないでください。'
uv run --frozen agent.py '在庫プロジェクトに登録済みのCSVのルールはありますか？'
```

## 3. 同じエージェントをデプロイする

**グラフはそのまま残します。** [app.py](app.py) が `/invocations` で受け取った質問を手元と同じ `run_agent` に渡します。

```bash
docker build --platform linux/arm64 --provenance=false -t nm-rt-demo .
uv run --frozen runtime.py deploy
```

`READY` が表示されたら手元と同じ質問をします。

```bash
uv run --frozen runtime.py ask '注文CSVのBOMって外してもいいんでしたっけ？ 決めたときの発言も教えてください。'
```

`ask` は呼び出すたびに新しい `runtimeSessionId` を指定し、終了時に `stop_runtime_session` を呼びます。実行結果の `session/s-` で始まる行は NeptuneMemory 側のセッション ID です。

## 4. デプロイ先で確認手順を登録し、別の表現で検索する

```bash
uv run --frozen runtime.py ask --record '注文プロジェクトに「注文CSVの確認」という手順を登録して。本文は「CSVの先頭3バイトが EF BB BF か確認する。」です。'
uv run --frozen runtime.py ask '注文ファイルの検査方法を教えてください。'
```

`GraphSearch` と `ProcedureGet` を使い、先頭 3 バイトの `EF BB BF` まで回答できるかを確認します。

## 後片付け

```bash
uv run --frozen runtime.py cleanup
uv run --frozen graph.py delete
```

手元だけで試した場合は `graph.py delete` のみ実行します。削除用の `.nm-runtime.json` と `.nm-demo-graph` は後片付けが済むまで保持してください。グラフのスナップショットは取得しません。`DELETING` は削除中を示します。作成や削除を途中で中断した場合は AWS 側でも残っているリソースを確認してください。
