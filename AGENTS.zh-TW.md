# AGENTS.md — 給 AI 代理的步驟

[日本語](AGENTS.md) | **繁體中文** | [English](AGENTS.en.md)

這個檔案是讓 Claude Code 等 AI 代理 **安裝此儲存庫、讓使用者的 VM 可被讀取，並回答之後的問題** 的步驟。
給人看的說明在 [README.zh-TW.md](README.zh-TW.md)。

請用使用者所使用的語言回覆使用者。

## 0. 必須遵守（請先閱讀）

1. **此工具是唯讀的。** 沒有變更 VM 的功能。當使用者要求變更 VM 的作業（重新啟動・停止・變更設定・關閉連接埠等）時，
   請當作此工具以外的作業處理：**先列出要變更的行與要執行的指令，取得使用者明確的同意後**，一次處理一台。
   變更前先備份檔案，變更後確認影響（例：路由的回應）並回報。
2. **不詢問・不顯示・不複製私鑰的內容。** 只向使用者詢問「金鑰檔案的路徑」。
3. **主機金鑰的指紋由使用者確認。** 第一次連線的 VM，`hostctl.py` 會顯示指紋。請把它給使用者看，
   只有在使用者表示已在雲端主控台等確認一致時，才加上 `--trust-new`。不要自行判斷加上。
4. **不要把日誌中出現的機密資訊（密碼・權杖・金鑰・個人資訊）抄寫到回答中。** 經由 MCP 的日誌已遮蔽，但仍可能有遺漏。直接呼叫 HTTP API 時不會遮蔽。
5. 不輸入・猜測・嘗試密碼（SSH 只使用金鑰驗證）。
6. **Google Cloud 的啟動・停止（`gcp_action`・`POST /api/gcp/action`）會變更使用者的雲端。** 只有在使用者明確指示對象（專案・資源名稱）與操作，
   並在執行前再確認一次時才使用。可以主動提議作為處理指出項目的方法，但不要自行判斷執行。
7. Google 的登入由使用者本人在瀏覽器中進行。不顯示・不複製權杖、`data/gcp/` 或 ADC 檔案的內容。
8. **在這台機器上的安裝一律透過 `bootstrap.sh`。** 先只執行確認，把「要安裝的東西・要執行的指令」給使用者看，取得一次同意後再執行 `--install`。
   需要密碼（sudo・安裝 Homebrew）或在畫面上同意的步驟，請使用者本人執行顯示的指令。不詢問也不輸入密碼。
9. **日誌畫面 AI 的 API 金鑰（`LV_ANTHROPIC_API_KEY`・`LV_AI_KEY`）由使用者本人寫入 `.env`。代理不詢問・不輸入・不顯示金鑰。**
   不輸出 `.env` 的內容，也不做建立・取得金鑰的操作。協助設定時，只提示要寫的變數名稱與值的形式（例 `LV_AI=anthropic`）。

## 1. 安裝

即使是什麼都沒裝的機器（macOS / Linux），也能依以下順序進行到可以運作。
工作資料夾請向使用者確認（沒有特別指定的話，為家目錄下的 `vm-log-viewer`）。

**1-1. 取得。** 有 git 的話就 clone。

```bash
git clone <儲存庫的 URL> ~/vm-log-viewer && cd ~/vm-log-viewer
```

沒有 git 時（macOS 尚未安裝開發工具等），取得 GitHub 的 tar.gz 並解壓縮（`curl -fsSL <儲存庫的 URL>/archive/refs/heads/main.tar.gz | tar -xz`）。
為了之後能更新，也可以在 1-2 安裝 git 後重新 clone。

**1-2. 確認缺少的東西（不做任何變更）。**

```bash
./bootstrap.sh
```

若也使用 Google Cloud 則加上 `--gcloud`（也會確認是否有 gcloud CLI）。結束代碼為 0 沒有缺少 / 4 有缺少 / 3 需要使用者本人操作。
把顯示的「要安裝的東西」與「要執行的指令」給使用者看，並取得同意（0-8）。

**1-3. 安裝並啟動。**

```bash
./bootstrap.sh --install
```

- macOS：用 Homebrew 安裝 git・Python・Docker。Docker 若有 Docker Desktop 就啟動它，沒有的話安裝並啟動 colima（無畫面・不需授權）。
  沒有 Homebrew 時會以結束代碼 3 停止，並顯示 Homebrew 的安裝指令。需要 Mac 的密碼，因此請使用者本人在終端機執行，結束後再執行一次相同的指令。
- Linux（apt / dnf / yum）：以套件與 Docker 官方的安裝程式（get.docker.com）安裝，啟動 Docker，並把使用者加入 docker 群組。
  無法使用免密碼的 sudo 時會以結束代碼 3 停止，請使用者本人執行 `sudo ./bootstrap.sh --install`。之後再以不含 sudo 的方式執行一次。
  docker 群組要重新登入後才生效，但 `hostctl.py` 會自動經由 `sg docker` 執行，因此可以直接繼續。
- 最後執行到 `python3 hostctl.py setup`（建置與啟動）。這需要時間，請把逾時設長（10 分鐘）後執行。
- Docker 只是停止時（重新開機後等），也可以用 `./bootstrap.sh --install` 啟動。
- 成功後在 `http://127.0.0.1:8765` 開啟畫面。連接埠 8765 已被使用時，在 `.env` 寫入 `LV_PORT=<其他號碼>`，之後的指令也加上 `LV_PORT=<號碼>`。

## 2. 新增 VM

向使用者詢問以下內容（一次問完）：
- VM 的 **IP（或主機名稱）**
- **SSH 的使用者名稱**（例：OCI 的 Ubuntu 是 `ubuntu`，AWS 的 Amazon Linux 是 `ec2-user`）
- **私鑰檔案的路徑**（例 `~/.ssh/id_ed25519`。不需要內容）

一台一台地，先只做確認。

```bash
python3 hostctl.py check <IP> --key <金鑰路徑> --user <使用者>
```

- 第一次的 VM 會顯示指紋並停止（因為是非互動式）。**把指紋給使用者看並請其確認。** 確認後，在相同的指令加上 `--trust-new` 再執行一次。
- 沒有 `python3` 的 VM 無法新增（請告知使用者）。`docker: 沒有權限` 是警告（是否把該使用者加入 docker 群組由使用者判斷。加入屬於 VM 的變更，請依照 0-1）。

沒有問題就新增（`add` 也會執行掃描）。

```bash
python3 hostctl.py add <IP> --key <金鑰路徑> --user <使用者> [--label <顯示名稱>]
```

- 多台時一台一台地 `add`。結束後用 `python3 hostctl.py list` 顯示清單。
- 健康檢查與使用狀況會由每天的定期執行收集。需要立即取得時，用 MCP 的 `refresh`（或下方的 HTTP API）執行。

## 3. 註冊 MCP

Claude Code 的情況：

```bash
python3 hostctl.py mcp --register claude
```

其他 AI 工具（Claude Desktop・Cursor・Gemini CLI・Codex CLI）可用 `python3 hostctl.py mcp` 顯示設定範例，請給使用者看，確認要註冊到哪個工具後，再追加到其設定檔。

MCP 的說明與結果會使用 `LV_LANG`（`ja` / `zh-TW` / `en`。未設定時依 `LANG` 判斷）的語言。若使用者使用日文以外的語言，註冊時請在伺服器的環境變數加上 `LV_LANG`（Claude Code 的話，`LV_LANG=zh-TW python3 hostctl.py mcp --register claude` 會以 `-e LV_LANG=zh-TW` 註冊）。

**註冊的 MCP 不會載入目前開啟的工作階段。** 請告訴使用者「可以從新的工作階段使用」。
需要在同一個工作階段繼續調查時，用 `curl` 使用下方的 HTTP API。

## 4. Google Cloud（選用）

使用者表示也想查看 Google Cloud 的資源（VM・Cloud Run・Cloud SQL・Cloud Storage）時：

```bash
python3 hostctl.py gcp login
```

- 沒有 gcloud CLI 的話，用 `./bootstrap.sh --install --gcloud` 安裝（依照 0-8）。
- 執行 `gcp login` 會開啟瀏覽器，**請使用者本人登入。** 登入結束前不會返回，請把逾時設長（10 分鐘）後執行。
- 在沒有瀏覽器的機器（SSH 登入的伺服器等）上，需要在手邊的瀏覽器開啟 URL 並貼上代碼。此時 `gcp login` 會停止並顯示說明，請使用者在自己的終端機執行。
- 不使用啟動・停止的話，加上 `--readonly`（不確定時請詢問使用者）。
- 結束後用 `python3 hostctl.py gcp status` 確認「已登入」，並用 MCP 的 `gcp_projects` 列出可見的專案。

## 4-2. 日誌畫面的 AI（選用）

使用者表示想使用畫面上的「詢問 AI」時（README 的「詢問 AI」）：

- `LV_AI` 為 `none`（預設）/ `anthropic` / `openai-compatible`。要使用哪一個、是否可以把日誌送到外部的 API，請向使用者確認。
- `anthropic` 使用 API 金鑰。不要把 `ant auth login` 的權杖複製到容器中（不在範圍內）。
- 以 `openai-compatible` 使用同一台機器上的 LLM（Ollama 等）時，設定 `LV_AI_BASE_URL=http://host.docker.internal:<連接埠>/v1`。
- 金鑰依照 0-9，由使用者本人寫入 `.env`。寫好後執行 `docker compose up -d`，確認 `GET /api/ai/status` 的 `enabled` 為 true（不會回傳金鑰）。
- 沒有給 AI 任何工具。請不要加入變更 VM 或 Google Cloud 的功能（參考 7）。

## 4-3. 顯示語言

- 畫面的語言（日本語 / 繁體中文 / English）由使用者在畫面右上選擇（依瀏覽器保存）。伺服器傳來的訊息也會翻譯成相同語言。
- `hostctl.py`・`mcp_server.py`・通知依照 `LV_LANG`（`ja` / `zh-TW` / `en`）。通知的語言請在 `.env` 寫入 `LV_LANG` 後執行 `docker compose up -d`。

## 5. 使用方式（如何回答問題）

| 使用者的問題 | 使用的工具 |
|---|---|
| 有哪些 VM・哪些容器 | `list_vms`（加上 `vm` 會顯示詳情） |
| 看看〇〇的錯誤／最近有沒有怪怪的 | `read_logs`（用 `errors_only=true` 或 `grep` 縮小範圍。用 `since`・`until` 指定期間） |
| 整體的健康狀態・問題點 | `health_report`（`include_acked=true` 也會列出「已知」） |
| 哪些系統有在使用／沒有在使用 | `usage_summary` → 對在意的用 `container_access` |
| 記憶體・磁碟是否在增加 | `metrics`（加上 `container` 為各容器） |
| 憑證的期限・網域是否還活著 | `domains` |
| 是否受到攻擊・探測 | `probers`，以及 `health_report` 中入侵・登入失敗的指出項目 |
| Google Cloud 的資源・問題點 | `gcp_projects` → `gcp_inventory` → 需要時用 `gcp_logs` |
| 停止／啟動 Google Cloud 的 VM・SQL | `gcp_action`（依照 0-6） |
| 這個系統在做什麼 | `code_doc`（已產生時），沒有的話明確說明是從 `list_vms` 的映像檔名稱與日誌推測的 |
| 更新到最新狀態 | `refresh`（`health` / `usage` / `metrics` / `discover`） |

- VM 以 IP 指定（工具也接受 id 或 hostname）。
- 以推測回答時，請說明是推測以及依據（哪個日誌的哪一行）。
- 處理健康檢查的指出項目（關閉連接埠、停止容器等）屬於 VM 的變更。請依照 0-1。

### HTTP API（無法使用 MCP 時）

檢視器在 `http://127.0.0.1:8765` 接受以下請求（`<id>` 是 `hostctl.py list` 的 id）。
伺服器的訊息會使用 Cookie `lv_lang`（`ja` / `zh-TW` / `en`）的語言（沒有的話用 `LV_LANG`，也沒有的話為日文）。

| 方法與路徑 | 內容 |
|---|---|
| `GET /api/hosts` | VM，以及可讀取日誌的對象（groups → items 的 `kind` 與 `target`） |
| `GET /api/logs?host=<id>&kind=<docker\|journal\|file>&target=<名稱>&lines=<100\|500\|2000\|5000>[&since=&until=]` | 日誌（不遮蔽。期間為 `2h`・`3d`・ISO 8601） |
| `GET /api/health` | 最新的健康檢查 |
| `GET /api/access/summary` | 使用狀況 |
| `GET /api/access?host=<id>&target=<容器名稱>` | 各容器的存取 |
| `POST /api/discover?host=<id 或 all>` | 重新掃描（等到結束） |
| `POST /api/health/run` → `GET /api/health/status` | 執行健康檢查，等到 `running` 變成 false |
| `POST /api/access/run` → `GET /api/access/status` | 使用狀況的統計 |
| `GET /api/metrics?host=<id>[&container=<名稱>][&days=7]` | 資源的變化與預估 |
| `GET /api/probers` | 探測多台 VM 的 IP |
| `GET /api/overview` | 總覽畫面的資料 |
| `GET /api/gcp/status` `projects` `inventory?project=` `logs?project=&kind=&name=` | Google Cloud（讀取） |
| `POST /api/gcp/action`（JSON: project・kind・action・name・zone・confirm） | Google Cloud 的啟動・停止（0-6） |
| `GET /api/ai/status` | 畫面 AI 的設定（供應商・模型・目的地主機。不含金鑰） |
| `POST /api/ai/chat`（JSON: host・kind・target・question・lines・selected・history） | 詢問 AI（SSE: `meta`・`text`・`done`・`fail`。會產生費用，只在使用者要求時使用） |

## 6. 更新・刪除

```bash
git pull && python3 hostctl.py setup
```

解除安裝（向使用者確認後）：
- `claude mcp remove --scope user vm-log-viewer`
- `python3 hostctl.py gcp off`（有使用 Google Cloud 時）
- `docker compose down`
- 刪除資料夾（請告知 `config/`・`data/` 的結果也會一併刪除）

追加到 `~/.ssh/known_hosts` 的行會保留（要刪除時用 `ssh-keygen -R <IP>`）。

## 7. 開發時

- 伺服器只用 Python 標準函式庫撰寫（不增加相依套件）。在 VM 上執行的腳本（`app/*_remote.py`）是用 VM 的 `python3` 執行，因此要寫成在舊版 Python（3.8）也能執行。
- 傳給 VM 的指令只限讀取。請不要加入寫入・啟動・停止。增加 Google Cloud 的操作時，要加到 `gcp.ACTIONS`，並一定要經過名稱確認與稽核紀錄。
- 畫面是 `app/static/` 的 ES 模組（不建置・無外部函式庫。CSP 不允許載入外部腳本）。
- 顯示的字串以日文原文撰寫，並在 `app/static/i18n/zh-TW.json`・`en.json` 加上以相同原文為鍵的翻譯（值的插入用 `{0}` `{1}`）。
  畫面用 `T("…{0}…", 值)`（`i18n.js`）、CLI・MCP 用 `T()`（`app/i18n.py`）包起來。伺服器的程式碼維持回傳日文，回傳 API 的回應時由 `i18n.localize` 與辭典的原文比對，翻譯成 Cookie `lv_lang` 的語言（不會動到日誌內容）。沒有翻譯的字串會以日文顯示。
- 詢問 AI（`app/ai.py`）用標準函式庫的 `urllib` 直接呼叫各家的 HTTP API（不安裝 SDK）。送出的日誌一定要經過 `redact.py` 並設上限，不給 AI 任何工具（tool）。
  確認時不使用真正的金鑰，而是在本機架設回傳 Anthropic 格式・OpenAI 相容格式 SSE 的假伺服器，把 `LV_ANTHROPIC_BASE_URL`・`LV_AI_BASE_URL` 指向它。空的回應視為失敗。
- 變更後用 `docker compose up -d --build` 套用，並在畫面與 MCP（把 JSON-RPC 傳給 `python3 mcp_server.py`）確認。
- `config/`・`data/`・`docs/`・`.env` 等列在 `.gitignore` 中的東西含有 IP・公司內部名稱・權杖，不要提交。
