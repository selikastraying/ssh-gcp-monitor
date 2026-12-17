# AGENTS.md — AI エージェント向けの手順

**日本語** | [繁體中文](AGENTS.zh-TW.md) | [English](AGENTS.en.md)

このファイルは、Claude Code などの AI エージェントが **このリポジトリをインストールし、ユーザーの VM を読めるようにし、その後の質問に答える** ための手順です。
人向けの説明は [README.ja.md](README.ja.md) にあります。

ユーザーへの返事は、ユーザーが使っている言語で書いてください。

## 0. 守ること（最初に読む）

1. **このツールは読み取り専用です。** VM を変更する機能はありません。再起動・停止・設定変更・ポートを閉じるなど、VM を変える作業をユーザーに頼まれたときは、
   このツールの外の作業として扱い、**変更する行と実行するコマンドを先に示し、ユーザーの明確な承認を得てから** 1 台ずつ行います。
   変更前のファイルはバックアップし、変更後は影響（例: ルートの応答）を確かめて報告します。
2. **秘密鍵の中身を尋ねない・表示しない・コピーしない。** ユーザーに聞くのは「鍵ファイルのパス」だけです。
3. **ホスト鍵の指紋はユーザーが確認する。** 初めての VM では `hostctl.py` が指紋を表示します。それをユーザーに見せ、
   クラウドのコンソールなどで一致を確認したと言われた場合だけ `--trust-new` を付けます。自分の判断で付けません。
4. **ログに出てきた秘密情報（パスワード・トークン・鍵・個人情報）を回答に書き写さない。** MCP 経由のログは伏せ字にしてありますが、漏れがあり得ます。HTTP API を直接呼んだ場合は伏せ字になりません。
5. パスワードの入力・推測・試行はしません（SSH は鍵認証だけを使います）。
6. **Google Cloud の起動・停止（`gcp_action`・`POST /api/gcp/action`）はユーザーのクラウドを変更します。** ユーザーが対象（プロジェクト・資源名）と操作をはっきり指示し、
   実行直前にもう一度確認したときだけ使います。指摘への対処として自分から提案するのは構いませんが、自分の判断で実行しません。
7. Google へのログインはユーザー本人がブラウザで行います。トークンや `data/gcp/`・ADC ファイルの中身を表示・コピーしません。
8. **この機械へのインストールは `bootstrap.sh` を通します。** 先に確認だけ実行して「入れるもの・実行するコマンド」をユーザーに見せ、承認を 1 回得てから `--install` します。
   パスワード（sudo・Homebrew の導入）や画面での同意が要る手順は、表示されたコマンドをユーザー本人に実行してもらいます。パスワードを尋ねたり入力したりしません。
9. **ログ画面の AI の API キー（`LV_ANTHROPIC_API_KEY`・`LV_AI_KEY`）は、利用者本人が `.env` に書きます。エージェントはキーを尋ねない・入力しない・表示しない。**
   `.env` の中身を出力せず、キーを作る・取得する操作もしません。設定を手伝うときは、書く変数名と値の形（例 `LV_AI=anthropic`）を示すだけにします。

## 1. インストール

何も入っていない機械（macOS / Linux）からでも、次の順で動くところまで進められます。
作業フォルダはユーザーに確認します（特に指定がなければホームの下の `vm-log-viewer`）。

**1-1. 取得する。** git があれば clone します。

```bash
git clone <リポジトリの URL> ~/vm-log-viewer && cd ~/vm-log-viewer
```

git が無い（macOS で開発ツールが未導入など）ときは、GitHub の tar.gz を取得して展開します（`curl -fsSL <リポジトリの URL>/archive/refs/heads/main.tar.gz | tar -xz`）。
後で更新できるよう、1-2 で git を入れたあと clone し直してもかまいません。

**1-2. 足りないものを確かめる（何も変えない）。**

```bash
./bootstrap.sh
```

Google Cloud も使うなら `--gcloud` を付けます（gcloud CLI の有無も確かめる）。終了コードは 0 不足なし / 4 不足あり / 3 本人の操作が必要。
表示された「入れるもの」と「実行するコマンド」をユーザーに見せ、承認を得ます（0-8）。

**1-3. 入れて起動する。**

```bash
./bootstrap.sh --install
```

- macOS: Homebrew で git・Python・Docker を入れます。Docker は Docker Desktop があればそれを起動し、無ければ colima（画面なし・ライセンス不要）を入れて起動します。
  Homebrew が無いときは終了コード 3 で止まり、Homebrew の導入コマンドを表示します。Mac のパスワードが要るので、ユーザー本人にターミナルで実行してもらい、終わったら同じコマンドを再実行します。
- Linux（apt / dnf / yum）: パッケージと Docker 公式のインストーラ（get.docker.com）で入れ、Docker を起動し、ユーザーを docker グループに入れます。
  パスワードなしの sudo が使えないときは終了コード 3 で止まり、`sudo ./bootstrap.sh --install` をユーザー本人に実行してもらいます。そのあと sudo なしで再実行します。
  docker グループはログインし直すまで効きませんが、`hostctl.py` が自動で `sg docker` を通すので、そのまま続けられます。
- 最後に `python3 hostctl.py setup`（ビルドと起動）まで行います。時間がかかるので、タイムアウトを長く（10 分）して実行します。
- Docker が止まっているだけ（再起動後など）のときも `./bootstrap.sh --install` で起動できます。
- 成功すると `http://127.0.0.1:8765` で画面が開きます。ポート 8765 が使用中なら `.env` に `LV_PORT=<別の番号>` を書き、以後のコマンドにも `LV_PORT=<番号>` を付けます。

## 2. VM を追加する

ユーザーに次を聞きます（まとめて 1 回で）:
- VM の **IP（またはホスト名）**
- **SSH のユーザー名**（例: OCI の Ubuntu は `ubuntu`、AWS の Amazon Linux は `ec2-user`）
- **秘密鍵ファイルのパス**（例 `~/.ssh/id_ed25519`。中身は不要）

1 台ずつ、まず確認だけ行います。

```bash
python3 hostctl.py check <IP> --key <鍵のパス> --user <ユーザー>
```

- 初めての VM なら、指紋が表示されて止まります（非対話のため）。**指紋をユーザーに見せて確認を求めます。** 確認できたら同じコマンドに `--trust-new` を付けて再実行します。
- `python3` が無い VM は追加できません（ユーザーに伝える）。`docker: 権限なし` は警告です（そのユーザーを docker グループに入れるかはユーザーの判断。入れるのは VM の変更なので 0-1 に従う）。

問題がなければ追加します（`add` は調査まで行います）。

```bash
python3 hostctl.py add <IP> --key <鍵のパス> --user <ユーザー> [--label <表示名>]
```

- 複数台は 1 台ずつ `add` します。終わったら `python3 hostctl.py list` で一覧を見せます。
- 健康診断と利用状況は毎日の定期実行で集まります。すぐ必要なら MCP の `refresh`（または下の HTTP API）で実行します。

## 3. MCP を登録する

Claude Code の場合:

```bash
python3 hostctl.py mcp --register claude
```

ほかの AI ツール（Claude Desktop・Cursor・Gemini CLI・Codex CLI）は `python3 hostctl.py mcp` が設定例を表示するので、ユーザーに見せて、どのツールに登録するかを確認してから設定ファイルに追記します。

MCP の説明文と結果は `LV_LANG`（`ja` / `zh-TW` / `en`。未設定なら `LANG` から判断）の言語になります。ユーザーが日本語以外を使うなら、登録するときにサーバーの環境変数に `LV_LANG` を足します（Claude Code なら `LV_LANG=en python3 hostctl.py mcp --register claude` で `-e LV_LANG=en` 付きで登録されます）。

**登録した MCP は、いま開いているセッションには読み込まれません。** ユーザーには「新しいセッションから使える」と伝えます。
同じセッションで続けて調べる必要があるときは、下の HTTP API を `curl` で使います。

## 4. Google Cloud（任意）

ユーザーが Google Cloud の資源（VM・Cloud Run・Cloud SQL・Cloud Storage）も見たいと言った場合:

```bash
python3 hostctl.py gcp login
```

- gcloud CLI が無ければ `./bootstrap.sh --install --gcloud` で入れます（0-8 に従う）。
- `gcp login` を実行するとブラウザが開くので、**ユーザー本人にログインしてもらいます。** ログインが終わるまで戻らないので、タイムアウトを長く（10 分）して実行します。
- ブラウザの無い機械（SSH 先のサーバーなど）では、URL を手元のブラウザで開いてコードを貼り付ける必要があります。この場合 `gcp login` は止まって案内を出すので、ユーザー本人のターミナルで実行してもらいます。
- 起動・停止を使わないなら `--readonly` を付けます（迷ったらユーザーに聞く）。
- 終わったら `python3 hostctl.py gcp status` で「ログイン済み」を確かめ、MCP の `gcp_projects` で見えるプロジェクトを示します。

## 4-2. ログ画面の AI（任意）

ユーザーが画面の「AI に質問」を使いたいと言った場合（README の「AI に質問する」）:

- `LV_AI` は `none`（既定）/ `anthropic` / `openai-compatible`。どれを使うか、外部の API にログを送ってよいかはユーザーに確認します。
- `anthropic` は API キーを使います。`ant auth login` のトークンはコンテナにコピーしないでください（対象外）。
- `openai-compatible` で同じ機械の LLM（Ollama など）を使うときは `LV_AI_BASE_URL=http://host.docker.internal:<ポート>/v1`。
- キーは 0-9 に従い、ユーザー本人が `.env` に書きます。書いたら `docker compose up -d` を実行し、`GET /api/ai/status` の `enabled` が true か確かめます（キーは返りません）。
- AI には道具を渡していません。VM や Google Cloud を変える機能を足さないでください（7 を参照）。

## 4-3. 表示言語

- 画面の言語（日本語 / 繁體中文 / English）は、ユーザーが画面の右上で選びます（ブラウザごとに保存）。サーバーからの文も同じ言語に訳されます。
- `hostctl.py`・`mcp_server.py`・通知は `LV_LANG`（`ja` / `zh-TW` / `en`）に従います。通知の言語は `.env` に `LV_LANG` を書いて `docker compose up -d` します。

## 5. 使い方（質問への答え方）

| ユーザーの質問 | 使うツール |
|---|---|
| どの VM・どのコンテナがあるか | `list_vms`（`vm` を付けると詳細） |
| 〇〇のエラーを見て／最近おかしくないか | `read_logs`（`errors_only=true` や `grep` で絞る。`since`・`until` で期間を指定） |
| 全体の健康状態・問題点 | `health_report`（`include_acked=true` で「既知」も） |
| どのシステムが使われているか／使われていないか | `usage_summary` → 気になるものを `container_access` |
| メモリ・ディスクが増えていないか | `metrics`（`container` を付けるとコンテナ別） |
| 証明書の期限・ドメインが生きているか | `domains` |
| 攻撃・探査されていないか | `probers`、`health_report` の侵入・ログイン失敗の指摘 |
| Google Cloud の資源・問題点 | `gcp_projects` → `gcp_inventory` → 必要なら `gcp_logs` |
| Google Cloud の VM・SQL を止めて／起こして | `gcp_action`（0-6 に従う） |
| このシステムは何をしているか | `code_doc`（生成済みの場合）、無ければ `list_vms` のイメージ名とログから推測していると明示 |
| 最新の状態に更新して | `refresh`（`health` / `usage` / `metrics` / `discover`） |

- VM は IP で呼びます（ツールは id や hostname も受け付けます）。
- 推測で答えるときは、推測であることと根拠（どのログのどの行か）を示します。
- 健康診断の指摘に対処する（ポートを閉じる、コンテナを止めるなど）のは VM の変更です。0-1 に従ってください。

### HTTP API（MCP が使えないとき）

ビューアは `http://127.0.0.1:8765` で次を受け付けます（`<id>` は `hostctl.py list` の id）。
サーバーの文は Cookie `lv_lang`（`ja` / `zh-TW` / `en`）の言語になります（無ければ `LV_LANG`、それも無ければ日本語）。

| メソッドとパス | 内容 |
|---|---|
| `GET /api/hosts` | VM と、ログを読める対象（groups → items の `kind` と `target`） |
| `GET /api/logs?host=<id>&kind=<docker\|journal\|file>&target=<名前>&lines=<100\|500\|2000\|5000>[&since=&until=]` | ログ（伏せ字なし。期間は `2h`・`3d`・ISO 8601） |
| `GET /api/health` | 最新の健康診断 |
| `GET /api/access/summary` | 利用状況 |
| `GET /api/access?host=<id>&target=<コンテナ名>` | コンテナ別のアクセス |
| `POST /api/discover?host=<id または all>` | 再調査（終わるまで待つ） |
| `POST /api/health/run` → `GET /api/health/status` | 健康診断を実行し、`running` が false になるまで待つ |
| `POST /api/access/run` → `GET /api/access/status` | 利用状況の集計 |
| `GET /api/metrics?host=<id>[&container=<名前>][&days=7]` | 資源の推移と見通し |
| `GET /api/probers` | 複数の VM を探っている IP |
| `GET /api/overview` | 概要画面のデータ |
| `GET /api/gcp/status` `projects` `inventory?project=` `logs?project=&kind=&name=` | Google Cloud（読み取り） |
| `POST /api/gcp/action`（JSON: project・kind・action・name・zone・confirm） | Google Cloud の起動・停止（0-6） |
| `GET /api/ai/status` | 画面の AI の設定（プロバイダ・モデル・送り先のホスト。キーは含まない） |
| `POST /api/ai/chat`（JSON: host・kind・target・question・lines・selected・history） | AI への質問（SSE: `meta`・`text`・`done`・`fail`。費用がかかるので、ユーザーに頼まれたときだけ） |

## 6. 更新・削除

```bash
git pull && python3 hostctl.py setup
```

アンインストール（ユーザーに確認してから）:
- `claude mcp remove --scope user vm-log-viewer`
- `python3 hostctl.py gcp off`（Google Cloud を使っていた場合）
- `docker compose down`
- フォルダの削除（`config/`・`data/` の結果も消えることを伝える）

`~/.ssh/known_hosts` に追記した行は残ります（消す場合は `ssh-keygen -R <IP>`）。

## 7. 開発するとき

- サーバーは Python 標準ライブラリだけで書かれています（依存を増やさない）。VM で動くスクリプト（`app/*_remote.py`）は VM の `python3` で動くので、古い Python（3.8）でも動く書き方にします。
- VM に送るコマンドは読み取りだけにします。書き込み・起動・停止を加えないでください。Google Cloud の操作を増やすときは、`gcp.ACTIONS` に加え、名前の確認と監査記録を必ず通します。
- 画面は `app/static/` の ES モジュールです（ビルドなし・外部ライブラリなし。CSP で外部スクリプトは読み込めません）。
- 表示する文字列は日本語の原文で書き、同じ原文をキーにした訳を `app/static/i18n/zh-TW.json`・`en.json` に足します（値の差し込みは `{0}` `{1}`）。
  画面は `T("…{0}…", 値)`（`i18n.js`）、CLI・MCP は `T()`（`app/i18n.py`）で包みます。サーバーのコードは日本語のまま返し、API の応答を返すときに `i18n.localize` が辞書の原文と照合して、Cookie `lv_lang` の言語に訳します（ログの本文には触れません）。訳が無い文は日本語のまま出ます。
- AI への質問（`app/ai.py`）は標準ライブラリの `urllib` で各社の HTTP API を直接呼びます（SDK を入れない）。送るログは必ず `redact.py` を通して上限を付け、AI には道具（tool）を渡しません。
  確認は本物のキーを使わず、Anthropic 形式・OpenAI 互換形式の SSE を返す偽サーバーを手元に立てて `LV_ANTHROPIC_BASE_URL`・`LV_AI_BASE_URL` をそこに向けます。空の応答は失敗として扱います。
- 変更後は `docker compose up -d --build` で反映し、画面と MCP（`python3 mcp_server.py` に JSON-RPC を流す）で確認します。
- `config/`・`data/`・`docs/`・`.env` など `.gitignore` に載っているものは、IP・社内の名前・トークンを含むのでコミットしません。
