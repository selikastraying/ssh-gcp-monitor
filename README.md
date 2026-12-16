# VM ログビューア（読み取り専用）

自分が SSH で入れる Linux VM の **Docker コンテナ・systemd・/var/log のログ、健康診断、利用状況** を、
ブラウザと AI（MCP 対応の Claude Code など）から **読み取り専用** で見るためのツールです。
VM の IP と SSH 鍵があれば、何台でも追加できます。

> **AI エージェントへ**: このリポジトリをインストール・利用するときは、まず [AGENTS.md](AGENTS.md) を読み、その手順に従ってください。

## AI に頼んでインストールする

Claude Code などに次のように伝えるだけです。

```
https://<このリポジトリの URL> をインストールして、私の VM（IP と鍵は聞いて）を見られるようにして
```

AI は [AGENTS.md](AGENTS.md) の手順で、前提の確認、起動、VM の追加、MCP の登録までを行います。
**初めて接続する VM のホスト鍵の指紋だけは、あなたが確認します**（なりすましを防ぐため）。

## できること

| 機能 | 内容 |
|---|---|
| 🏠 概要 | VM ごとのディスク・メモリ・swap・CPU と 7 日の推移、要対応の指摘、ドメインの状態を 1 画面で |
| ログ | コンテナ・systemd ユニット・`/var/log` のファイルを表示。期間指定（直近 1 時間〜7 日・任意の日時）、追いかけ（follow）、絞り込み、エラーだけ、似た行を「型」にまとめる、JSON の整形 |
| 一覧の自動作成 | VM を調べて、動いているコンテナ・サービス・読めるログファイルを一覧にする（「再調査」で更新、変化も表示）。Ctrl+K で検索して移動 |
| 🩺 健康診断 | 毎日自動。公開ポート、侵入の跡、ログイン失敗、異常終了・再起動、unhealthy、ログの途絶・急増、ディスク・メモリ・swap、メモリの増え続け、不要イメージ、ドメインの DNS・証明書の期限・HTTPS の応答・5xx の割合・遅い応答をルールで判定（AI 不使用） |
| 📈 資源の推移 | VM とコンテナの CPU・メモリ・swap・ディスクを定期計測（既定 60 分ごと）。ディスクが満杯になるまでの見込み |
| 📊 利用状況 | ログ（アプリと traefik のアクセスログ）から、compose ごとに「利用あり / たまに / 跡なし / 判定できない / 停止中」を推定。日別グラフ（棒をクリックするとその日のログへ）、5xx・応答時間、複数の VM を探っている IP |
| 🔔 通知 | 健康診断で新しい指摘が出たら Slack・Discord・ntfy・任意の Webhook に送る（任意） |
| ☁️ Google Cloud | Google にログインすると、見えるプロジェクトの Compute Engine VM・Cloud Run・Cloud SQL・Cloud Storage の一覧とログ、公開しすぎの指摘。VM と Cloud SQL の起動・停止（名前の入力で確認し、記録を残す） |
| AI から使う | MCP サーバー（`mcp_server.py`）で、Claude などがログ・健康診断・資源・利用状況・Google Cloud を読める |
| 表示 | ダークモード（既定）／ライト |

## 安全の考え方

- **VM には何もインストールせず、何も変えません。**（Google Cloud の起動・停止だけは例外で、画面で資源の名前を入力したときだけ実行し、`data/gcp/audit.jsonl` に記録します。`--readonly` でログインすると無効になります） SSH で決まった読み取りコマンド（`docker logs`・`docker inspect`・`journalctl`・`tail`・`/proc` など）と、
  読み取りだけの調査スクリプト（`app/*_remote.py` を `python3 -` で流すだけ）を実行します。
- 画面・API・MCP から任意のコマンドは実行できません。読めるのは調査で一覧に載った対象だけです。
- **見られる範囲は、あなたの SSH 鍵で入れる範囲だけ**です。ビューアは各自の機械で動き、鍵はコピーせず、その 1 ファイルだけを読み取り専用でコンテナに渡します。
- 画面は `127.0.0.1` だけで待ち受けます（他の機械からは開けません）。Host / Origin を検査し、他サイトからの呼び出しも拒否します。
- MCP で AI に渡すログは、パスワード・トークン・鍵らしい値を伏せ字にしてから渡します（完全ではありません）。
- 健康診断は、ログ本文を VM の外に持ち出さず、値を伏せた「型」と件数だけを集めます。
- 初めての VM はホスト鍵の指紋を表示し、確認してから `~/.ssh/known_hosts` に登録します。以後は一致しないと接続しません。

## 必要なもの

- ビューアを動かす機械（macOS / Linux）: git、Docker と Docker Compose v2、Python 3.8 以上、OpenSSH クライアント。Google Cloud を使うなら gcloud CLI。
  足りないものは `./bootstrap.sh` が調べ、`--install` で入れます（下記）。
- 各 VM: SSH で入れること、`python3`（必須）、そのユーザーが `docker` を使えること（docker グループ。無ければコンテナのログは読めません）、`journalctl`

## 手でインストールする

```bash
git clone <このリポジトリの URL> vm-log-viewer
```

```bash
cd vm-log-viewer
```

足りないものを確かめます（何も変えません。Google Cloud も使うなら `--gcloud` を付ける）。

```bash
./bootstrap.sh
```

足りないものを入れ、Docker を起動し、ビューアをビルドして起動します。

```bash
./bootstrap.sh --install
```

- macOS: Homebrew で入れます。Docker は Docker Desktop があればそれを使い、無ければ colima（画面なし・ライセンス不要）を入れます。Homebrew 自体が無いときは導入コマンドを表示して止まります（パスワードが要るので本人が実行）。
- Linux（apt / dnf / yum）: パッケージと Docker 公式のインストーラで入れ、自分を docker グループに入れます。パスワードなしの sudo が無ければ `sudo ./bootstrap.sh --install` を案内して止まります。
- すでに揃っているなら `python3 hostctl.py setup` だけでも起動できます。

```bash
python3 hostctl.py add 203.0.113.10 --key ~/.ssh/id_ed25519 --user ubuntu
```

```bash
python3 hostctl.py mcp --register claude
```

ブラウザで http://127.0.0.1:8765 を開きます。Claude Code は新しいセッションから MCP のツールを使えます。

## VM の追加・削除（`hostctl.py`）

| コマンド | 内容 |
|---|---|
| `./bootstrap.sh [--install] [--gcloud]` | 足りないものの確認（`--install` で導入・Docker の起動・setup まで） |
| `python3 hostctl.py setup` | 前提の確認、フォルダの用意、ビルドと起動（初回・更新後） |
| `python3 hostctl.py check <IP> --key <鍵> [--user ubuntu]` | 接続と VM 側の前提だけ確認（何も登録しない） |
| `python3 hostctl.py add <IP> --key <鍵> [--user ubuntu] [--id 名前] [--label 表示名]` | 追加して調査まで行う |
| `python3 hostctl.py remove <id または IP>` | 削除（過去の結果ファイルは残す） |
| `python3 hostctl.py list` | 登録済みの一覧 |
| `python3 hostctl.py sync` | 鍵のマウント設定を作り直して再起動 |
| `python3 hostctl.py mcp [--register claude]` | AI ツールへの MCP 登録方法を表示（Claude Code には登録まで） |
| `python3 hostctl.py gcp login [--readonly]` / `off` / `status` | Google Cloud にログインしてビューアに渡す／やめる／状態 |

- 初めての VM では指紋を表示して `[y/N]` で確認します。指紋をクラウドのコンソールなど別の手段で確認済みなら `--trust-new` で確認を省けます。
- 鍵のマウントは `docker-compose.override.yml` に自動生成されます（手で編集しません）。

## AI から使う（MCP）

`mcp_server.py` は、動いているビューアの API を呼ぶだけの MCP サーバーです（標準ライブラリのみ、stdio）。
登録方法は `python3 hostctl.py mcp` が、Claude Code・Claude Desktop・Cursor・Gemini CLI・Codex CLI 向けに表示します。

| ツール | 内容 |
|---|---|
| `list_vms` | VM と、ログを読める対象の一覧 |
| `read_logs` | 対象のログ（`since` / `until` で期間、`grep` / `errors_only` / `max_lines` で絞る） |
| `health_report` | 最新の健康診断（資源と指摘） |
| `metrics` | VM・コンテナの資源の推移と見通し |
| `domains` | ドメインの DNS・証明書・HTTPS の状態 |
| `usage_summary` / `container_access` | ログから推定した利用状況 / コンテナの日別アクセス・5xx・応答時間 |
| `probers` | 複数の VM を探っている IP |
| `gcp_projects` / `gcp_inventory` / `gcp_logs` | Google Cloud のプロジェクト・資源と指摘・Cloud Logging（読み取り） |
| `gcp_action` | Google Cloud の VM・Cloud SQL の起動・停止（ユーザーが指示したときだけ。名前の確認が必要） |
| `code_doc` | `docs/` に置いたコード説明 |
| `refresh` | 健康診断・アクセス集計・資源の計測・再調査を実行させる（VM へは読み取りの SSH だけ） |

## 画面の使い方

- **再調査**: VM を調べ直して一覧を更新し、前回からの変化（増減・再起動）を表示します。
- **🩺 健康診断**: 新しく出た指摘には「新規」が付きます。問題ないと判断したものは「既知にする」でまとめられます（`data/health/acks.json`）。
- **📊 利用状況**: 行をクリックするとコンテナの一覧が開きます。各コンテナの「アクセス」タブに日別グラフと、よく呼ばれた操作の型が出ます。
  - 「操作」= 400 未満で、静的ファイル・探査・ヘルスチェック以外の要求。ドメインで公開している画面のコンテナでは、`/api/` などを含まない GET は「ページ表示」。
  - アクセスをログに出さないアプリ（Next.js・n8n・静的サイトなど）は「判定できない」になります。traefik を使っている VM では、traefik のアクセスログ（JSON）を有効にするとドメインごとに数えられます（VM 側の設定変更が必要です。このツールは変更しません）。
- compose の名前（`dev`・`deployment` など）を分かりやすい名前で表示したいときは、`config/projects.json` に書きます（例: `config/projects.example.json`）。

## Google Cloud

ビューアは **あなたの Google アカウントの権限** で Google Cloud を読みます。見えるのは、あなたが閲覧できるプロジェクトと資源だけです。

**方法 1（かんたん）: gcloud CLI でログイン**

```bash
python3 hostctl.py gcp login
```

ブラウザで Google にログインすると、gcloud の Application Default Credentials（ADC）がビューアに読み取り専用で渡されます。
gcloud が無ければ `./bootstrap.sh --install --gcloud` で入れられます。ブラウザの無い機械（SSH 先など）では、表示される URL を手元のブラウザで開き、表示されたコードを貼り付けます（自分のターミナルで実行してください）。
起動・停止を使わないなら `--readonly` を付けます（`cloud-platform.read-only` の権限だけでログインし、操作を無効にします）。やめるときは `python3 hostctl.py gcp off`。

**方法 2: 画面からログイン**

Google Cloud コンソールの「API とサービス → 認証情報」で OAuth クライアント（種類「デスクトップ アプリ」）を作り、
`.env` の `LV_GCP_CLIENT_ID` と `LV_GCP_CLIENT_SECRET` に書いて `docker compose up -d` します。画面の「Google でログイン」から PKCE でログインし、
トークンは `data/gcp/token.json`（この機械の中だけ・権限 600）に保存されます。

使う API: Cloud Resource Manager・Compute Engine・Cloud Run Admin・Cloud SQL Admin・Cloud Storage・Cloud Logging。プロジェクトで無効になっている API は、その欄に「無効」と出ます。

## 設定

`.env.example` を `.env` にコピーして変更します。

| 変数 | 既定値 | 内容 |
|---|---|---|
| `LV_PORT` | 8765 | 画面のポート。変えたら `hostctl.py`・`mcp_server.py` を動かすときにも同じ値を環境変数で渡す |
| `LV_TZ` | UTC | 日付の区切りと定期実行の時刻のタイムゾーン（例 `Asia/Tokyo`） |
| `LV_HEALTH_HOUR` | 9 | 健康診断と利用状況の集計を毎日実行する時刻（`off` で無効） |
| `LV_METRICS_MINUTES` | 60 | 資源を計測する間隔（分、`0` で無効） |
| `LV_NOTIFY_URL` / `LV_NOTIFY_KIND` / `LV_NOTIFY_MIN` | 空 / 推定 / `mid` | 通知先の URL、種類（`slack` / `discord` / `ntfy` / `json`）、通知する重さ。画面の「通知のテスト」で確認できます |
| `LV_GCP_CLIENT_ID` / `LV_GCP_CLIENT_SECRET` | 空 | 画面から Google にログインする場合の OAuth クライアント |
| `LV_GCP_READONLY` | 空 | `1` で Google Cloud の操作を無効にする |
| `LV_URL` | `http://127.0.0.1:$LV_PORT` | `hostctl.py`・`mcp_server.py` が呼ぶビューアの URL |

定期実行はビューアが起動している間だけ動きます。

## ファイル構成

| パス | 内容 | Git |
|---|---|---|
| `app/server.py` | 画面と API（Python 標準ライブラリだけ） | ✔ |
| `app/*_remote.py` | VM 上で `python3 -` として流す読み取り専用スクリプト | ✔ |
| `app/health.py` `access.py` `metrics.py` `domains.py` `gcp.py` `notify.py` | 健康診断・利用状況・資源・ドメイン・Google Cloud・通知 | ✔ |
| `app/static/` | 画面（ES モジュール、外部ライブラリなし） | ✔ |
| `hostctl.py` / `mcp_server.py` | セットアップと VM 管理 / MCP サーバー | ✔ |
| `config/hosts.json` `projects.json` `gcp.json` | 登録した VM・compose の表示名・Google Cloud の設定 | ✘（環境ごと） |
| `data/` | 調査・健康診断・集計・計測の結果、Google のトークンと操作の記録（ログ由来の情報を含む） | ✘ |
| `docs/` | compose ごとのコード説明（任意。`docs/<VM の id>/<compose>/` に `meta.json`・`code.md`・`features.md` を置くと「説明」タブに出る） | ✘ |

## よくある問題

| 症状 | 対処 |
|---|---|
| `Host key verification failed` | VM のホスト鍵が変わった（作り直しなど）。本当に同じ VM か確認してから `ssh-keygen -R <IP>` で古い鍵を消し、`hostctl.py check` で登録し直す |
| `Permission denied (publickey)` | 鍵・ユーザー名の組み合わせを確認（OCI の Ubuntu は `ubuntu`、AWS の Amazon Linux は `ec2-user` など） |
| コンテナのログが空・読めない | VM のユーザーが docker グループに入っているか（`hostctl.py check` の表示を確認） |
| Google Cloud で「再ログインが必要」 | gcloud のログインの期限切れ。`python3 hostctl.py gcp login` をやり直す |
| Google Cloud の一部の欄が「無効」 | そのプロジェクトで API が有効になっていない（有効にするかはプロジェクトの管理者の判断） |
| MCP のツールが出てこない | 登録後に AI ツールのセッションを開き直す。ビューアが動いているか（`docker compose ps`） |
| `~/.ssh/known_hosts` がフォルダになった | ファイルが無い状態で Docker を起動すると起きる。中身を確認して削除し、`hostctl.py setup` をやり直す |
