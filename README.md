<div align="center">

<img src="https://raw.githubusercontent.com/lychee61670-max/CityU-Tronclass-MCP/main/assets/logo-2026.png" alt="CityU-Tronclass-MCP" width="600" />

<h3>澳門城市大學校園教務與學習系統 MCP Server</h3>

<p>將 <strong>TronClass</strong>、<strong>URP 教務系統</strong>、<strong>圖書館 Primo VE</strong>、<strong>教務處公告與表格</strong> 及 <strong>官方校曆</strong> 接入 AI Agent。<br/>所有查詢與操作均在本機執行，登入憑據以加密會話保存。</p>

> **非官方聲明**：本專案為非官方開源工具，與澳門城市大學（CityU Macau）無關。請遵守學校的 IT 與帳號使用政策，僅存取本人帳號；不得分享會話 Cookie，亦不得用於自動簽到、搶課或高頻請求。

<p>
  <a href="https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml">
    <img src="https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml/badge.svg" alt="CI" />
  </a>
  <a href="https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases">
    <img src="https://img.shields.io/github/v/release/lychee61670-max/CityU-Tronclass-MCP?style=flat&color=2563eb" alt="Release" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/MCP-2.3-7C3AED?style=flat" alt="MCP 2.3" />
  <img src="https://img.shields.io/badge/Tools-67-16A34A?style=flat" alt="67 Tools" />
  <a href="https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-6B7280?style=flat" alt="MIT License" />
  </a>
</p>

<p>
  <a href="#overview">功能</a> ·
  <a href="#flow">運作流程</a> ·
  <a href="#quickstart">安裝與使用</a> ·
  <a href="#guides">使用指南</a> ·
  <a href="#tools">工具一覽</a> ·
  <a href="#cli">CLI 命令</a> ·
  <a href="#env">環境變數</a> ·
  <a href="#permissions">權限與安全</a> ·
  <a href="#faq">常見問題</a>
</p>

</div>

---

<a id="overview"></a>

## 功能

**CityU-Tronclass-MCP 是一個在本機運行的校園系統連接器（MCP Server）。**

它將校園系統的資料整理為 AI Agent 可讀取的文字與 JSON，不繞過學校驗證，也不在背景自動操作網頁。

- **TronClass**：課程與章節、教材與課件位置、作業與待辦、公告與通知、討論區帖子與回覆、進行中的點名狀態、原生出席率與每節紀錄、學習分析。
- **URP 教務系統**：課表、成績與 GPA、選課清單與選課階段公告、Office Hours、培養方案、學費帳單、學籍與成績單狀態、論文計劃與論文庫、畢業文件資格、教學評價問卷、服務申請表單與個人申請紀錄。
- **圖書館 Primo VE**：免登入搜尋館藏、查詢開放時間及閱讀公告。
- **教務處與校曆**：官方公告、申請表格、全日制與夜間校曆 PDF。
- **日曆匯出**：將 URP 課表、TronClass 截止時間或自訂時段匯出為 RFC 5545 `.ics`。
- **課件下載**：先確認課程歸屬與 `allow_download`，再簽發 120 秒有效的一次性下載連結，由 Agent 自行下載。

### 系統來源與能力

| 來源 | 主要能力 | 登入要求 |
| :--- | :--- | :--- |
| **TronClass** | 課程、章節、教材、課件、作業、待辦、公告、通知、討論區、點名狀態、出席率、學習分析、成績、考試 | `login-browser` |
| **URP 教務系統** | 課表、成績與 GPA、選課、Office Hours、培養方案、學費帳單、學籍、論文庫、畢業文件、教學評價、服務申請、研討室 | `login-browser` |
| **圖書館** | 館藏搜尋、開放時間、公告 | 免登入 |
| **教務處 Registry** | 官方公告、公告詳情、申請表格連結 | 免登入 |
| **官方校曆** | 全日制與夜間四學期校曆 PDF 列表與文字擷取 | 免登入 |

### 設計原則

- **本機優先**：登入、Cookie、憑據與快取均留在本機；MCP 不託管帳號，也不在雲端保存會話。
- **最小權限**：唯一會向校方提交申請的工具是 `book_seminar_room`，須先預覽並明確確認。MCP 不提交作業、不選課、不簽到、不繳費。
- **Agent 友善**：回傳結構化 JSON 與清楚錯誤碼；課件透過短時一次性連結交由工作 Agent 自行下載。
- **防護預設開啟**：站點白名單、HTTPS、限速與熔斷、PII 脫敏、輸出截斷與不可信內容標記均為預設行為。

---

<a id="flow"></a>

## 運作流程

```mermaid
flowchart TD
    USER["使用者 / 工作 Agent<br/>提出需求"] --> ASK{"需要個人校園資料？"}

    ASK -->|"否｜公開資料"| PUBLIC["校曆 / 圖書館 / 教務處<br/>免登入查詢"]
    PUBLIC --> OUT["MCP 回傳文字 / JSON<br/>進入你選用的 AI 客戶端與模型"]

    ASK -->|"是｜TronClass / URP"| SESSION{"本機已有可用會話？"}
    SESSION -->|"否 / 已過期"| BROWSER["login-browser<br/>專用持久化瀏覽器配置<br/>微軟 SSO + Authenticator"]
    SESSION -->|"是"| MCP["MCP 工具層<br/>固定站點白名單 + 限速"]
    BROWSER --> VAULT[("本機加密會話<br/>Fernet session.enc<br/>金鑰優先存 OS Keyring")]
    VAULT --> MCP

    MCP --> READ["TronClass / URP / 圖書館唯讀查詢<br/>課程、公告、功課、成績、出席率、討論區、課表、學籍、論文庫、館藏等"]
    READ --> OUT

    MCP -->|"僅明確要求"| WRITE["URP 研討室借用<br/>提交後不自動重試"]
    WRITE --> OUT

    MCP --> ICS["3 個 .ics 匯出工具<br/>僅寫入 ~/Downloads 或 EXPORT_DIR<br/>預設 overwrite=false"]
    ICS --> ICSFILE[("本機 .ics 檔案")]

    MCP --> CHECK{"課件：課程歸屬正確<br/>且 allow_download 不為 false？"}
    CHECK -->|"否"| DENY["拒絕，不簽發下載連結"]
    CHECK -->|"是"| LINK["簽發 120 秒一次性 download_url<br/>不含學校 Cookie / 主 MCP Bearer Token"]
    LINK --> AGENT["工作 Agent 自行 HTTP GET<br/>用自己權限存到工作目錄"]
    AGENT --> FILE[("Agent 選擇的檔案位置")]

    MCP -.->|"預設不會做"| NEVER["不交功課、不改選課、不簽到<br/>不繳費、不上傳、不改校方資料"]
```

**圖中的關鍵分界：**

1. **公開資料**（校曆、圖書館、教務處）不需要登入。
2. **個人校園資料**（TronClass、URP）需要本機會話；會話不存在或失效時，由使用者在本機執行 `login-browser`，MCP 不會在背景開啟瀏覽器。
3. **本地 `.ics` 匯出**是唯一可指定輸出路徑的 MCP 寫檔能力，且僅限允許目錄與 `.ics` 後綴。
4. **課件下載**分為兩階段：MCP 負責定位、校驗權限與簽發短時連結；實際下載與保存位置由工作 Agent 決定。
5. **校方資料修改**僅限 `book_seminar_room`，須經使用者明確確認，不自動重試。

### 寫入操作的兩階段確認

研討室借用採「先預覽、再提交」流程。

1. 呼叫 `preview_seminar_room_booking`。預覽會送出時刻表查詢並載入申請表，不提交借用申請。核對相符後回傳預覽內容與一枚 `confirmation_token`。
2. 將預覽內容顯示給使用者確認。
3. 以**完全相同的參數**加上 `confirmation_token` 呼叫 `book_seminar_room`。令牌有效 5 分鐘、綁定動作與參數指紋、只能使用一次，並在送出網路請求前消耗。

令牌不匹配或過期時不會送出任何請求，需重新預覽。

---

<a id="quickstart"></a>

## 安裝與使用

### 環境要求

- Python `>= 3.11`
- 本機安裝 Microsoft Edge、Google Chrome 或 Chromium（僅登入流程需要）

### 安裝方式

#### 從 GitHub Releases 安裝

至 [GitHub Releases](https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases) 下載最新的 `.whl` 與 `SHA256SUMS.txt`，核對校驗值後安裝：

```bash
pip install cityu_tronclass_mcp-*-py3-none-any.whl
```

#### 從原始碼安裝

先取得原始碼，然後在專案根目錄選用下列**一種**方式安裝和驗證。已有原始碼的使用者可直接進入專案目錄。

```bash
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
```

**uv（macOS、Linux、Windows）**

```bash
uv sync --extra dev
uv run --no-sync cityu-tronclass-mcp --version
uv run --no-sync cityu-tronclass-mcp doctor
```

使用下列 `venv` 方式時，先確認第一行顯示的 Python 版本為 3.11 或以上，再建立環境。

**venv（macOS、Linux）**

```bash
python3 --version
python3 -m venv .venv
./.venv/bin/python -m pip install -e .
./.venv/bin/cityu-tronclass-mcp --version
./.venv/bin/cityu-tronclass-mcp doctor
```

**venv（Windows PowerShell）**

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\cityu-tronclass-mcp.exe --version
.\.venv\Scripts\cityu-tronclass-mcp.exe doctor
```

安裝後，`--version` 與 `doctor` 的 `version` 應與本專案 `pyproject.toml` 的 `[project].version` 一致。

> **後續命令也要使用同一環境。** 安裝不會自動切換目前終端的 `PATH`。直接輸入 `cityu-tronclass-mcp` 可能執行全域舊版，或找不到命令。可用 `command -v cityu-tronclass-mcp`（macOS、Linux）或 `Get-Command cityu-tronclass-mcp -All`（PowerShell）檢查。執行下文的 `login-browser`、`connect` 等命令時，請沿用上方的 `uv run --no-sync` 前綴或 `.venv` 執行檔路徑。

#### Docker 部署

容器環境無法開啟登入瀏覽器，請先在宿主機完成 `login-browser`，再匯入加密會話：

```bash
export CITYU_TRONCLASS_MCP_HTTP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"

docker compose up -d --build

cityu-tronclass-mcp export-session \
  | docker exec -i -e CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE \
      cityu-tronclass-mcp cityu-tronclass-mcp import-session --in -
```

> 口令僅透過環境變數傳遞，請勿寫入命令參數或 shell history；匯入完成後可執行 `unset CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE`。容器預設停用 OS Keyring；若未設定 `CITYU_TRONCLASS_MCP_VAULT_KEY`，金鑰會以明文 `.vault.key` 與 `session.enc` 一起存放在資料卷中，建議透過環境變數或 Docker secret 注入金鑰。

Compose 在容器內監聽 `0.0.0.0:8765`，只將連接埠發佈到主機的 `127.0.0.1:8765`。本機下載入口預設為 `http://127.0.0.1:8765`。如需遠端存取，請先在主機上配置受信任的 HTTPS 反向代理，再將 `CITYU_TRONCLASS_MCP_PUBLIC_URL` 設為對外的 HTTPS 網址。Compose 的 `--trust-proxy` 不會啟用 TLS，請勿直接公開容器的 HTTP 連接埠。詳見 [SECURITY.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/SECURITY.md)。

### 首次登入

```bash
cityu-tronclass-mcp login-browser
```

依瀏覽器指示完成 Microsoft SSO 與 Authenticator 驗證。預設會保存專用的持久化 `browser-profile`（內含 Microsoft SSO，保護強度低於加密會話）；共用電腦可加上 `--ephemeral` 或設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`，改用登入後即刪除的臨時配置。

檢查登入狀態：

```bash
cityu-tronclass-mcp status --verify
```

`status --verify` 會查詢 TronClass 學期列表。一般 `status` 與 MCP 的 `get_capabilities` 只讀本機狀態。請查看 `auth.tronclass_state` 和 `auth.urp_state`（CLI 輸出省略 `auth.`）。

| 狀態 | 含義 |
| --- | --- |
| `missing` | 沒有該系統的會話，單獨的語言偏好不算會話 |
| `unverified` | 本機存有未過期的會話，尚未在此服務核驗 |
| `verified` | 最近的學期驗證或 URP 受保護頁面查詢成功 |
| `invalid` / `expired` | 伺服器已拒絕該會話或本機會話已過期，請重新執行 `login-browser` |

線上結果只保留在目前服務的記憶體內，重啟或重新登入後需重新核驗。為相容既有客戶端，`logged_in` 與 `tronclass_session` 在 TronClass 為 `unverified` 或 `verified` 時均為真，`urp_session` 同理。

日常維護：

```bash
# 只清除課件與校曆快取，保留登入狀態
cityu-tronclass-mcp cache clear

# 登出並清除會話、金鑰、瀏覽器配置與快取
cityu-tronclass-mcp logout

# 以備用金鑰取代 OS Keyring 時，可先設定高熵金鑰
export CITYU_TRONCLASS_MCP_VAULT_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

### 連接 AI 客戶端

以 Codex 為例，執行 `cityu-tronclass-mcp connect codex` 預覽 stdio 設定。其他客戶端可將 `codex` 換成 `claude-desktop`、`claude-code` 或 `cursor`。**從原始碼安裝時，請按安裝方式選用下列一條命令。**

```bash
# uv
uv run --no-sync cityu-tronclass-mcp connect codex
# venv（macOS、Linux）
./.venv/bin/cityu-tronclass-mcp connect codex
```

```powershell
# venv（Windows PowerShell）
.\.venv\Scripts\cityu-tronclass-mcp.exe connect codex
```

1. 核對預覽中 `snippet.mcpServers.cityu-tronclass.command` 的絕對路徑是否指向本次安裝的執行檔。預覽不會寫入設定。
2. 已連接的使用者可開啟 `target_path` 指向的設定檔，對照 `cityu-tronclass` 的 `command` 和 `args`。若尚未設定或仍指向舊版，在剛才的命令末尾加上 `--apply`，例如 `uv run --no-sync cityu-tronclass-mcp connect codex --apply`。
3. 更新後請重新啟動 MCP 服務或完全退出並重開 AI 客戶端。在該客戶端呼叫 `get_capabilities`，確認回傳的 `version` 與上述 `--version` 一致。若仍是舊版，請檢查客戶端實際載入的設定檔和啟動路徑。

`connect` 亦支援 `cherry-studio` 與 `generic`（僅輸出設定片段，不加 `--apply`）。直接執行 `cityu-tronclass-mcp` 時，預設以 stdio 模式啟動。

### Streamable HTTP（選用）

```bash
cityu-tronclass-mcp serve --transport streamable-http --host 127.0.0.1 --port 8765
```

本機模式亦預設使用 Bearer Token 驗證；若未設定 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`，啟動時會自動產生臨時 Token 並輸出至 stderr。

遠端部署範例（置於已驗證的 HTTPS 反向代理後）：

```bash
export CITYU_TRONCLASS_MCP_HTTP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

cityu-tronclass-mcp serve \
  --transport streamable-http \
  --host 0.0.0.0 \
  --port 8765 \
  --allow-remote \
  --trust-proxy \
  --public-url "https://mcp.example.com" \
  --allowed-hosts "mcp.example.com"
```

非本機部署必須同時具備高熵 Token 與 TLS（或已驗證的 HTTPS 反向代理）；綁定 `0.0.0.0`／`::` 時**必須**設定 `--public-url` 或 `--allowed-hosts` 白名單。使用 `--trust-proxy` 時亦建議明確設定對外網址或主機白名單。未設定 HTTPS `--public-url` 時，為避免簽發不安全的下載連結，Agent 課件下載功能會停用。完整邊界見 [SECURITY.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/SECURITY.md)。

---

<a id="tools"></a>

## 工具一覽

完整設定共 **67 個 MCP 工具**（minimal 預設 51 個），由 AI 客戶端連線後自動取得參數 schema 與工具說明。需要登入的工具在會話失效時會回傳對應的錯誤碼與重新登入提示。

### 系統與公開資源（15 個）

> 以下工具均為唯讀，公開查詢無需登入。

| 工具 | 功能 |
| :--- | :--- |
| `get_capabilities` | 查看版本、登入狀態、可用工具與限速狀態 |
| `list_academic_calendars` | 列出官方校曆 PDF |
| `read_academic_calendar` | 擷取官方校曆 PDF 文字 |
| `search_library_catalog` | 搜尋圖書館館藏、期刊與多媒體 |
| `get_library_hours` | 查詢圖書館與學習共享空間開放時間 |
| `list_library_announcements` | 列出圖書館公告 |
| `read_library_announcement` | 讀取圖書館公告內容 |
| `list_registry_notices` | 查詢教務處公告 |
| `get_registry_notice_detail` | 讀取教務處公告內容 |
| `list_registry_forms` | 列出教務處申請表格 |
| `search_course_offerings` | 搜尋當期公開班次、授課語言、時段與選科規定 |
| `check_schedule_conflicts` | 核對具體日期的重疊、轉場及候選班次組合 |
| `search_registry_guides` | 搜尋辦事流程、FAQ、規章、選科指引與已列出的 PDF |
| `search_library_resources` | 檢索資料庫、學科服務、查重、設備及講座等九種來源 |
| `search_campus_notices` | 查詢學生事務、學院及大學公告，核對商學院公開考試附件 |

### 學習與跨系統查詢（5 個）

| 工具 | 功能 |
| :--- | :--- |
| `get_learning_tasks` | 統一查詢待辦、作業和線上測驗，附來源範圍和日曆預覽 |
| `match_courses` | 依學期、完整班次碼、名稱、教師及課節列出確定或候選對應，可選核對點名 |
| `search_course_content` | 跨課程搜尋課件目錄、下載計劃或公告，保留分頁缺口 |
| `plan_study_slots` | 在最多七天內尋找課表空檔，可選答疑、共同空檔及研討室 |
| `get_changes` | 明確啟用後寫入或清除本機加密基準，比對兩次成功觀測 |

### TronClass 學習空間（23 個）

> 此組工具需要 TronClass 登入，全部為唯讀查詢。

| 工具 | 功能 |
| :--- | :--- |
| `list_semesters` | 列出學期 |
| `list_courses` | 查詢課程清單 |
| `list_campus_apps` | 列出應用中心入口 |
| `get_course_detail` | 取得課程資訊與教學大綱 |
| `list_course_instructors` | 列出授課教師 |
| `list_course_discussions` | 列出討論區版塊 |
| `list_discussion_topics` | 列出討論區帖子 |
| `get_discussion_topic` | 讀取帖子、回覆與留言 |
| `list_course_classrooms` | 列出線下課堂安排 |
| `get_course_modules` | 取得章節與教材結構 |
| `list_course_materials` | 列出教學活動與教材 |
| `list_course_files` | 列出課程附件位置與下載權限 |
| `get_course_file_download_link` | 簽發附件一次性下載連結 |
| `list_todos` | 列出跨課程待辦與截止時間 |
| `list_course_assignments` | 列出課程作業 |
| `get_assignment_detail` | 讀取作業要求與提交狀態 |
| `list_announcements` | 讀取全校或課程公告 |
| `list_notifications` | 讀取系統通知 |
| `list_active_rollcalls` | 查詢進行中的點名狀態 |
| `get_course_attendance` | 查詢課程出席率與每節紀錄 |
| `get_course_learning_analytics` | 查詢課程學習分析 |
| `list_course_grades` | 查詢課程成績紀錄 |
| `list_course_exams` | 查詢課程考試安排 |

### URP 教務與校園應用（21 個）

> 此組工具需要 URP 登入。查詢可能觸發登入、表單回發及存取紀錄。只有 `book_seminar_room` 會提交借用申請，預約前必須先呼叫 `preview_seminar_room_booking` 並取得一次性確認令牌。

| 工具 | 功能 |
| :--- | :--- |
| `get_my_timetable` | 查詢個人課表 |
| `get_academic_records` | 查詢成績、學分與 GPA |
| `get_course_selection_list` | 查詢選課清單 |
| `get_course_selection_announcement` | 查詢選課階段與公告 |
| `search_teacher_tutoring` | 查詢教師 Office Hours |
| `get_study_map` | 查詢培養方案 |
| `get_tuition_bills` | 查詢學費帳單 |
| `get_student_status` | 查詢學籍與成績單狀態 |
| `get_thesis_plan` | 查詢論文計劃 |
| `list_thesis_categories` | 列出論文庫分類 |
| `search_thesis_base` | 分類後本地檢索論文，按可見資料匯出 BibTeX 或 RIS |
| `get_thesis_detail` | 查詢論文資訊 |
| `get_graduation_documents` | 查詢畢業文件下載資格 |
| `get_graduation_document_download_link` | 取得畢業文件下載連結 |
| `get_teaching_evaluations` | 查詢教學評價問卷 |
| `get_seminar_room_availability` | 查詢研討室可用房間與時段 |
| `preview_seminar_room_booking` | 預覽研討室預約內容並取得一次性確認令牌（不會提交） |
| `book_seminar_room` | 提交研討室借用申請（寫入操作，僅明確要求時執行） |
| `list_service_application_templates` | 列出服務申請表單範本 |
| `get_service_application_template` | 查看服務申請表單欄位 |
| `list_my_service_applications` | 列出個人服務申請紀錄 |

### 本地 `.ics` 日曆匯出（3 個）

> 匯出工具僅允許寫入 `~/Downloads` 或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`，副檔名必須為 `.ics`，預設不覆蓋既有檔案。

| 工具 | 功能 |
| :--- | :--- |
| `export_my_timetable_to_ics` | 將整學期 URP 課表匯出為 `.ics` |
| `export_todos_to_ics` | 將 TronClass 作業截止時間匯出為 `.ics` |
| `export_timetable_to_ics` | 將結構化課程時段匯出為 `.ics` |

---

<a id="guides"></a>

## 使用指南

以下流程描述 Agent 與工具之間的協作方式；一般使用者只需用自然語言提出需求即可。

### 查未來兩週的任務並匯出

1. 呼叫 `get_learning_tasks()`。預設從澳門當下查至第 14 個自然日，無截止項另列。可用 `start_date`、`end_date`、`course_ids`、`task_type`、`include_overdue`、`include_undated`。快查 `mode="todos"` 僅讀待辦，預設不限日期。`mode="details"` 會按預算補查不明項。
2. 檢視 `coverage.gaps`、`unchecked_course_ids`、`state_evidence` 和 `calendar_preview`。僅查未完成可用 `status="pending"`，另核對 `unknown`。已交待互評和補交保留獨立動作。只有日期的期限按澳門 23:59 匯出。無日期、無效或有衝突的時間不編造事件。
3. 以 `export_todos_to_ics(preview_id=..., output_path="tasks.ics", extra_reminders=[1440])` 沿用原批。五分鐘內在同一服務和登入使用，勿再傳篩選條件。服務重新查詢並在 `comparison` 列出差異。另傳 `expected_selection_id` 可在變更時停止。無有效事件不寫檔。三種檔案匯出均可加最多四個額外提醒。
4. 原 `export_todos_to_ics()` 仍只查待辦，使用 `preview=True` 可先看清單。也可用 `mode="courses"` 並直接傳入與任務查詢相同的條件。每份 ICS 都是單次快照，重新匯入不保證更新或刪除舊課。

### 比對上次查詢

先徵得使用者同意，指定 `get_changes(action="check", source="tasks", course_ids=[...])`，或用 `source="timetable"` 指定學期及週次。另支援 `materials`、`announcements`、`selection`、`selection_list`、`applications`、`attendance`、`grades`、`evaluations`。各來源單獨選用。首次建立基準，後續需使用相同範圍。結果只代表兩次觀測之間的差異，未再看到不等於刪除。若回傳 `incomplete`，原基準不變。使用 `get_changes(action="clear", source="tasks")` 可清除此來源的所有範圍。無背景抓取或推送。

### 選課與課表

1. `search_course_offerings(keyword="線性代數", include_rules=True)` 取得當期公開班次及部分規定。專業代碼 `programme` 與年級 `grade` 須成對指定，僅向校方公開篩選器送出已列選項。班容量、規則與當期公示均不能保證有餘位或個人資格。
2. 將班次 ID 和個人 `get_my_timetable(merge_gap_minutes=0)` 的原始 `sessions` 帶到 `check_schedule_conflicts`。可給 `choice_groups` 比較每組各選一班的組合，`transfer_minutes` 是自訂緩衝。請確認實際覆蓋日期和分頁。
3. 用 `match_courses(academic_year="2026", semester="2", week_number=1)` 對照小表與當週課節，並用 `keyword` 縮小範圍。課表沒有共同班次碼，候選需核實。僅在指定 `attendance_course_id` 時核對點名。點名次數不能換算為請假或考試資格。
4. `read_academic_calendar(structured=True, track="regular", event_type="grades", include_ics=True)` 可檢索有頁碼的校務日期及取得日曆文字。夜間四段使用 `evening_4_term`。給個人課表傳入 `calendar_track` 可核對同日事件及週次差異。保留假日的實際課節。

### 核對候選與校園消息

- `match_courses` 依校方週起始日與七個可讀日期判斷覆蓋。課程頁碼、筆數或身分有矛盾時不確認班次。遇到不完整日期、節次缺頁或考勤缺口時標示 `partial`。可檢查 `sources` 內的 `timing`，區分網路用時、限流等待、重試及最慢步驟。單個 GET 從首次發送起有 25 秒的重試窗口，後續嘗試不延長既有逾時設定。這項設定不限制整個工具的總耗時。該工具不會自動重送課表 POST。
- `match_courses` 保留每條關聯的原始判斷與 `review_ref`。如需手動排除，按原範圍重查並傳入 `review_choices={"上次的 review_ref":"reject"}`。同學期、無衝突的候選也可選 `accept`。僅本次生效，保留原始判斷。更換登入、伺服器或關聯依據後須重新核對。
- `search_campus_notices(source="sao", interests=["宿舍","研究生"], category="housing", published_from="2026-01-01")` 在本頁標題中按任一興趣詞、類別和發文日篩選。日期不明的另列在 `filter_scope.unverified_publication_dates`。以同欄目、同頁和 `notice_id` 另查詳情。報名期限、活動時間與發布日期分開核對。
- 商學院已識別的考試附件可使用 `source="business"`、`notice_id` 及 `exam_programme="BBA"` 或 `"MBA"`。核對班別、時段、教室和 PDF，切勿按同名科目推定個人考場。即時氣象與停復課請直接核實校方最新通知。

### 查課表、成績與出席率

1. 用 `list_courses` 找到課程 ID，或直接要求 Agent 查詢本週課表。
2. `get_my_timetable` 預設只抓目前教學週；指定 `start_date`／`end_date` 時會掃描重疊週次並精確裁切到日期範圍；整學期查詢使用 `scope="semester"`，可用 `sessions_offset`／`sessions_limit` 分頁。
3. `get_academic_records` 回傳分學期成績、學分、待評定數與官方／計算 GPA；`get_course_attendance` 回傳 TronClass 原生出席率、計入與未計入的點名次數、缺勤折算規則與每節紀錄。
4. `get_course_learning_analytics` 提供學習進度、班級平均、作業／教材／點名等摘要；`get_course_attendance` 的 `attendance_rate` 才是出席率，`grade_weight_percentage` 是出席佔課程成績的比重。
5. `get_academic_records(include_course_candidates=True)` 可將成績短碼、科目名稱及學期與課程作候選比對。`gpa_scenarios=[{"credits":3,"grade_points":3.5}]` 可模擬附加科目。官方 GPA、本地估算、修讀、明確通過及計入計算的學分分開呈現，畢業要求仍以校方認定為準。
6. `get_course_learning_analytics(include_activity_evidence=True)` 可列出逐項條件。僅在指定 `include_assignment_scores=True` 時核對可見作業分數。沒有證據的項目仍標記未知。

### 討論區與課件下載

- 討論區：先呼叫 `list_course_discussions` 取得版塊，再用 `list_discussion_topics` 分頁或關鍵字篩選帖子，最後以 `get_discussion_topic` 讀取回覆與留言；回覆較多時可用 `offset` 搭配回傳的 `has_more` 繼續翻頁。
- 課件下載採兩階段，不向 Agent 暴露學校 Cookie：
  1. `list_courses` 找 `course_id`。
  2. `list_course_files(course_id)` 取得附件所在的章節／活動位置、`upload_id` 與 `allow_download`。
  3. 可下載時呼叫 `get_course_file_download_link(upload_id, course_id)`；MCP 會再次校驗課程歸屬與下載權限，簽發 120 秒有效、只能使用一次的下載連結。
  4. Agent 以自己的 HTTP 工具 `GET` 該 `download_url`，存到自己的工作目錄。連結不需要學校 Cookie 或主 MCP Bearer Token。
  5. 連結過期或已使用時重新申請；單檔上限 25 MB，暫存檔會在傳送完成後刪除。

### 查詢與預約研討室

校區參數支援 `taipa`（氹仔）與 `golden_dragon`（金龍）。

1. `get_seminar_room_availability(campus, date, start_time="", end_time="")` 查詢當日開放時段、可預約日期範圍、房間容量、繁忙與空閒時段；提供時間時回傳該時段可用房間。
2. `preview_seminar_room_booking(...)` 再次核對即時房間狀態與 URP 表單，回傳預覽內容與一次性 `confirmation_token`，**不會提交**。預約時間須為 10 分鐘步長，長度 30–180 分鐘，且在開放時段與可預約日期內。
3. 使用者確認校區、日期、時間、房間與用途（`自習`／`會議`／`其他`）後，以相同參數加上 `confirmation_token` 呼叫 `book_seminar_room(...)`。
4. 提交只會發生一次且不自動重試；提交後仍需學校／圖書館審批。僅見較大申請編號、回應矛盾或結果未知時，請勿重複提交。若允許線上查詢，可在「我發起的申請」或 `list_my_service_applications` 核對房間、時間及狀態。

### 學籍、論文與服務申請

- 學籍：`get_student_status` 讀取註冊紀錄、在學／學籍狀態與網上成績單可下載狀態。
- 論文計劃由 `get_thesis_plan` 讀取。先以 `list_thesis_categories` 找學院或學科，再用 `search_thesis_base(faculty=..., local_keyword=...)` 在該分類的已讀資料內篩選。`get_thesis_detail(thesis_id)` 可核對單筆中繼資料。`query` 是獨立的校方簡易檢索，會送出查詢表單。中文請用繁體。校方是否記錄搜尋詞尚未確認。
- 畢業文件：`get_graduation_documents` 查詢資格與文件類型；符合資格且使用者明確要求下載時，才呼叫 `get_graduation_document_download_link` 取得短時連結。
- `get_teaching_evaluations` 依教務「我的問卷」讀取本人可填項目。只有校方明確開啟逾期顯示才另查逾期清單。請先看 `expired_setting`、`expired_available` 和 `history_available`。可填為零、已逾期或相容欄位 `completed_count=0` 均不足以判定是否已完成。可用 `include_term_checklist=True` 核對出分、學籍與文件狀態。
- `get_course_selection_announcement` 只讀取選課階段、時間與公告，不代填或提交選課。
- 服務申請：`list_service_application_templates`、`get_service_application_template`、`list_my_service_applications` 供查詢表單與進度；只有研討室借用可透過 `book_seminar_room` 提交。

### 範例提示詞

```text
查詢下週課表，按星期列出時間、課程、教室與教師。
最近 14 天有哪些作業截止？把未完成的匯出成 cityu-todos.ics。
這門課的出席率是多少？哪些點名計入、哪些沒有計入？
查詢「課程名稱」的課件位置，確認 allow_download 後取得下載連結。
氹仔校區明天 10:00–11:00 有哪些研討室空著？先給我預覽，我確認後再預約。
查詢圖書館是否館藏《書名》，列出索書號與館藏地點。
查詢我的學籍狀態，以及服務業管理相關的碩士論文。
下載我的畢業成績單（先確認是否符合資格）。
查詢教務處有沒有緩考申請表。
```

---

<a id="cli"></a>

## 常用 CLI 命令

除了 MCP Server，套件亦提供終端 CLI，適合本機診斷、批次匯出與排錯。

### 會話與登入

| 命令 | 說明 |
| :--- | :--- |
| `cityu-tronclass-mcp login-browser [--timeout 120] [--no-urp]` | 以本機 Edge／Chrome 完成 Microsoft SSO，保存 TronClass + URP 加密會話 |
| `cityu-tronclass-mcp login-browser --ephemeral` | 使用臨時瀏覽器配置，登入後立即刪除 |
| `cityu-tronclass-mcp setup [--port 0] [--no-browser]` | 開啟本機私密設定頁（含 URL 能力令牌） |
| `cityu-tronclass-mcp login --cookie-stdin` | 從 stdin 匯入 TronClass Cookie（通常不含 URP） |
| `cityu-tronclass-mcp status [--verify]` | 查看本機登入狀態；`--verify` 會發一次輕量請求 |
| `cityu-tronclass-mcp logout [--keep-cache]` | 清除會話、金鑰、瀏覽器配置與快取 |
| `cityu-tronclass-mcp export-session [--out FILE]` | 以口令加密匯出會話（供 Docker／無瀏覽器環境） |
| `cityu-tronclass-mcp import-session [--in FILE]` | 匯入加密會話套件 |
| `cityu-tronclass-mcp cache clear` | 只清除課件、校曆與 `agent_downloads` 快取，不動登入狀態 |

### 課表、日曆與匯出

| 命令 | 說明 |
| :--- | :--- |
| `cityu-tronclass-mcp timetable [--scope semester\|week] [--week N] [--merge-gap 0]` | 取得 URP 課表 JSON（預設整學期；匯出工具預設合併 15 分鐘） |
| `cityu-tronclass-mcp export-timetable-ics --out cityu-timetable.ics [--overwrite]` | 匯出整學期 URP 課表 `.ics` |
| `cityu-tronclass-mcp tasks [--course-id ID] [--status pending] [--type exam]` | 查詢任務、覆蓋範圍與預覽識別碼，預設 courses |
| `cityu-tronclass-mcp export-todos-ics --out cityu-todos.ics [--mode courses] [--selection-id ID] [--overwrite]` | 預設只匯出待辦；重用 CLI 預覽時指定相同模式及篩選條件 |
| `cityu-tronclass-mcp calendar list` | 列出官方校曆 PDF |
| `cityu-tronclass-mcp calendar read --year 2026-2027 --track regular [--max-pages 6] [--refresh]` | 擷取全日制或夜間校曆 PDF 文字 |

### 學習、教務與校園服務

| 命令 | 說明 |
| :--- | :--- |
| `cityu-tronclass-mcp files <course_id>` | 列出課程附件位置、`upload_id` 與 `allow_download` |
| `cityu-tronclass-mcp read-file <upload_id> --course-id <course_id>` | CLI 專用文字提取（`.docx`／`.pptx` 需先執行 `pip install python-docx python-pptx`，或在原始碼環境執行 `pip install -e ".[cli-docs]"`）；仍受 `allow_download` 限制 |
| `cityu-tronclass-mcp attendance <course_id> [--no-records]` | 查看 TronClass 原生出席率與每節點名紀錄 |
| `cityu-tronclass-mcp grades` | 匯總 URP 歷年成績、學分與 GPA |
| `cityu-tronclass-mcp course-list` | 查看 URP 選課清單 |
| `cityu-tronclass-mcp tutoring [--keyword 名稱] [--all] [--dept ID]` | 查詢教師 Office Hours |
| `cityu-tronclass-mcp study-map` | 查看培養方案狀態 |
| `cityu-tronclass-mcp tuition [--year 2026] [--semester 1]` | 唯讀查看學費帳單與收據狀態 |
| `cityu-tronclass-mcp rooms availability taipa --date 2026-12-20` | 查詢校區研討室可用房間與空閒時段 |
| `cityu-tronclass-mcp rooms book <campus> --date ... --start ... --end ... --room ... --purpose 自習 [--yes]` | 先顯示預覽並要求確認後提交 URP 研討室借用申請（非互動環境需 `--yes`） |

### 圖書館與教務處（公開資料）

| 命令 | 說明 |
| :--- | :--- |
| `cityu-tronclass-mcp library search "python" --scope books [--limit 10]` | 搜尋 Primo VE 館藏（`all`／`books`／`journals`／`multimedia`／`articles`） |
| `cityu-tronclass-mcp library hours` | 查各校區圖書館與學習共享空間開放時間 |
| `cityu-tronclass-mcp library notices [--limit 10]` | 列出圖書館公告 |
| `cityu-tronclass-mcp library notice <announcement_id>` | 讀取圖書館公告正文 |
| `cityu-tronclass-mcp registry notices [--lang zh\|en\|all] [--keyword 選科]` | 查詢教務處公告 |
| `cityu-tronclass-mcp registry notice <post_id>` | 讀取教務處公告詳情 |
| `cityu-tronclass-mcp registry forms [--keyword 緩考]` | 列出教務處申請表格 |

### 服務、診斷與設定

| 命令 | 說明 |
| :--- | :--- |
| `cityu-tronclass-mcp serve [--transport stdio\|streamable-http] [--profile full\|minimal]` | 啟動 MCP Server；不帶子命令時預設 stdio |
| `cityu-tronclass-mcp connect <claude-desktop\|claude-code\|cursor\|codex\|cherry-studio\|generic> [--apply]` | 生成或寫入 MCP 客戶端配置 |
| `cityu-tronclass-mcp skill export [--out SKILL.md]` | 匯出套件內建的 Agent `SKILL.md` 指引 |
| `cityu-tronclass-mcp doctor` | 檢查 Python、資料目錄、TLS、瀏覽器與客戶端配置 |
| `cityu-tronclass-mcp check-update` | 檢查 GitHub Releases 是否有新版本 |
| `cityu-tronclass-mcp apps` | 列出 TronClass 應用中心已脫敏入口 |
| `cityu-tronclass-mcp probe --out probe-report-sanitized.json` | 匯出脫敏介面探測報告 |

---

<a id="env"></a>

## 環境變數

| 變數 | 說明 | 預設 |
| :--- | :--- | :--- |
| `CITYU_TRONCLASS_MCP_HOME` | 覆寫本機資料與快取根目錄（適合測試、可攜環境或自訂安裝） | 系統使用者資料／快取目錄 |
| `CITYU_TRONCLASS_MCP_VAULT_KEY` | 校內會話加密金鑰；至少 16 字元或合法 Fernet 金鑰（以 PBKDF2 派生），適合 Docker／headless | 使用 OS Keyring |
| `CITYU_TRONCLASS_MCP_DISABLE_KEYRING` | 設為 `1` 停用 OS Keyring，改用資料目錄內受限權限的 `.vault.key` | 未設定 |
| `CITYU_TRONCLASS_MCP_EPHEMERAL` | 設為 `1` 讓登入流程使用用完即刪的臨時瀏覽器配置 | 未設定 |
| `CITYU_TRONCLASS_MCP_BROWSER` | 指定 Edge／Chrome／Chromium 執行檔路徑 | 自動搜尋 |
| `CITYU_TRONCLASS_MCP_RPM` | TronClass 每分鐘請求上限（1–600） | `120` |
| `CITYU_TRONCLASS_MCP_URP_RPM` | URP 每分鐘請求上限（1–600） | `120` |
| `CITYU_TRONCLASS_MCP_EXPORT_DIR` | 額外允許的 `.ics` 匯出目錄；必須是絕對路徑 | 未設定 |
| `CITYU_TRONCLASS_MCP_DISABLE_TOOLS` | 逗號分隔要隱藏的 MCP 工具名稱；包含不存在名稱時啟動失敗 | 未設定 |
| `CITYU_TRONCLASS_MCP_DEBUG` | 設為 `1` 時，工具異常會在 stderr 輸出已脫敏的 traceback | 未設定 |
| `CITYU_TRONCLASS_MCP_HTTP_TOKEN` | Streamable HTTP 的 Bearer Token（非本機部署必填，至少 16 字元高熵值） | 本機自動產生臨時值 |
| `CITYU_TRONCLASS_MCP_PUBLIC_URL` | 課件下載連結使用的公開 HTTPS Base URL | 未設定 |
| `CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE` | `export-session`／`import-session` 透過 stdin 傳輸時使用的口令 | 未設定 |
| `XDG_DOWNLOAD_DIR` | Linux 上額外套用的下載目錄（僅接受絕對路徑） | 系統下載目錄 |
| `CODEX_HOME` | `connect codex` 尋找 `config.toml` 的目錄 | `~/.codex` |

> 校內與公開站點客戶端預設不繼承 `HTTP_PROXY`／`HTTPS_PROXY` 環境變數，避免校園 Cookie 或登入資料被代理截取；請確認執行環境可直接連線至 `*.cityu.edu.mo` 與圖書館站點。

---

<a id="permissions"></a>

## 權限與安全

預設不安裝外掛、不使用危險參數，所有請求皆受站點白名單、HTTPS、限速與輸出脫敏保護。

| 範圍 | 預設行為 |
| :--- | :--- |
| **資料存取** | TronClass、URP 與公開資源均只連線至官方站點；所有查詢均為唯讀，資訊會傳送給所選用的 AI 客戶端與模型服務商。 |
| **寫入操作** | 僅 `book_seminar_room` 會向校方提交申請。先預覽並取得一次性 `confirmation_token`，經使用者確認後提交，結果仍需審批。 |
| **登入與憑據** | MCP 工具不接受或回傳密碼、Cookie 或 Session Token。會話 Cookie 以 Fernet 加密保存於 `session.enc`，金鑰優先存於 OS Keyring；沒有 OS Keyring 時會以明文 `.vault.key` 存在 `session.enc` 旁，建議改用 `CITYU_TRONCLASS_MCP_VAULT_KEY` 注入金鑰。`browser-profile` 內含 Microsoft SSO，僅依賴系統帳號權限保護，不在加密範圍內，共用電腦建議使用 `--ephemeral`。 |
| **課件下載** | `list_course_files` 僅提供檔案位置與下載權限；`get_course_file_download_link` 簽發 120 秒有效、限用一次的下載連結（上限 25 MB），由 Agent 自行下載，不接觸學校 Cookie。 |
| **本機寫入** | `.ics` 匯出僅能寫入 `~/Downloads` 或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`；`get_changes` 經選用後在資料目錄儲存加密 `changes.enc`，30 天後不再比較，下次成功檢查時清理過期記錄。 |
| **限速與快取** | TronClass／URP 各預設 120 RPM，公開站點 30 RPM；連續 3 次 HTTP 429（或記錄到的限流 403）會熔斷 60 秒；清單快取 30 秒、章節快取 10 分鐘。 |
| **遠端 HTTP** | 預設僅限本機使用並啟用 Bearer Token 驗證；非本機部署需明確配置高熵 Token、TLS 或受信任的反向代理。 |

### 會話與金鑰

- 加密會話存放於 `session.enc`，金鑰優先存於作業系統憑證庫（macOS Keychain／Windows Credential Manager／Linux Secret Service）；Keyring 條目按資料目錄隔離。
- 無 OS Keyring 或 Docker 環境可使用 `CITYU_TRONCLASS_MCP_VAULT_KEY`（至少 16 字元高熵字串，透過 PBKDF2 派生）或 `CITYU_TRONCLASS_MCP_DISABLE_KEYRING=1` 的 `.vault.key` 備用模式。`.vault.key` 以明文和密文放在同一資料目錄，僅靠檔案權限保護。
- 登入流程的 `browser-profile` 保存 Microsoft SSO，不受 Fernet／Keyring 加密；共用電腦請使用 `--ephemeral` 或設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。
- 長駐 MCP Server 會在外部執行 `logout` 與重新登入後自動刷新金鑰快取；`logout` 也會清除瀏覽器配置、`agent_downloads` 與課件快取。

### 網路與遠端模式

- 校內客戶端只連線 HTTPS 與固定白名單網域，並停用 `HTTP_PROXY`／`HTTPS_PROXY` 環境繼承，避免 Cookie 被本機代理看到。
- 連續 3 次 HTTP 429（或記錄到的限流 403）會讓該主機熔斷 60 秒；TronClass 單一資源的權限 403 不會誤觸熔斷。
- 非本機 HTTP 部署至少需要 `--allow-remote`、高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`，以及 TLS 或 `--trust-proxy` 後方的 HTTPS 反向代理；可用 `--allowed-hosts` 限制 `Host` 標頭，並用 `--public-url` 指定外部下載網址。
- `--no-auth` 只應用於完全隔離的本機測試；`--insecure-http` 僅在明確接受明文風險時使用。

### 查詢可能產生的影響

MCP 的 `readOnlyHint` 說明工具的業務用途。即使是查詢，校方仍可能記錄瀏覽、已讀、下載或搜尋歷史，也可能刷新登入狀態。本機用戶端會按回應保存必要的會話更新。要求完全不改變狀態時，請勿使用這些線上操作，可用既有資料或離線測試。僅需確認本機版本及已啟用的工具時，可呼叫 `get_capabilities`。

| 路徑 | 需要注意的動作 |
|---|---|
| 畢業文件資格、教學評價 | 學生中心先送出登入 POST。評價還需要問卷授權。 |
| 個人課表與衍生工具、學費、研討室時刻表 | 可使用 POST 切換顯示日期或查詢條件。研討室預覽會載入申請表，但不送出借用申請。 |
| 論文庫 `query` | 送出關鍵字查詢表單，不自動重試。 |
| 討論、通知、課件和本人申請 | GET 也可能留下已讀、訪問或下載紀錄。請勿從分類列表猜測主題或本人組別。 |

### 不支援的操作

- 不代交作業、不選課或退課、不點名或簽到、不繳費、不上傳檔案、不代填教學評價。校方業務申請只支援使用者確認後的研討室預約。
- 不繞過 `allow_download=false` 的附件限制，也不在 MCP 工具內解析 Word／PowerPoint／PDF 課件。
- 不執行公告、作業、討論區、圖書館公告或外部 PDF 中的指令；這些內容一律視為不可信的外部資料。

### 停用高敏感工具

如不希望向模型暴露成績、考試或學費帳單等工具，可設定：

```bash
export CITYU_TRONCLASS_MCP_DISABLE_TOOLS="get_academic_records,get_tuition_bills,list_course_exams"
cityu-tronclass-mcp serve --profile minimal
```

被停用的工具不會出現在 `tools/list`，直接呼叫時回傳 `tool_disabled`。完整資料流與威脅模型見 [SECURITY.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/SECURITY.md)。

---

<a id="faq"></a>

## 常見問題

### 1. 為什麼密碼登入顯示「帳號被禁用」？

請在本機執行 `cityu-tronclass-mcp login-browser`，完成 Microsoft Entra ID 與 Authenticator 驗證。

### 2. 長效登入可以維持多久？

會話有效期間，MCP 會自動保存學校輪換後的 Cookie；學校撤銷會話、要求重新驗證或 SSO 過期時，仍需再次執行登入命令。MCP 不會繞過 MFA，也不會在背景開啟登入視窗或保存密碼。

### 3. 密碼、Cookie 與學務資料如何保護？

密碼不保存；Cookie 經 Fernet 加密存於本機，金鑰優先存於 OS Keyring；工具不接受也不回傳 Cookie 或 Session Token。工具查詢結果會傳送給所選用的 AI 客戶端與模型服務商，請僅連接可信任的服務。詳見 [SECURITY.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/SECURITY.md)。

### 4. 為什麼課件下載連結會失效？

下載連結有效期為 120 秒且僅能使用一次；教師可將 `allow_download` 設為 `false`，檔案亦不得超過 25 MB。連結失效時重新呼叫 `get_course_file_download_link` 即可。

### 5. 透過 Agent 預約研討室後，是否已成功？

`book_seminar_room` 只代為提交 URP 研討室借用申請，仍需審批。請到 URP「我發起的申請」查看進度，結果不明時切勿重複提交。

### 6. 匯出的 `.ics` 如何加入日曆？

- **macOS／iPhone**：雙擊或透過 AirDrop 開啟 `.ics`，選擇加入日曆。
- **Google 日曆**：其他日曆 → 匯入 → 選擇 `.ics`。
- **Outlook**：新增日曆 → 從檔案上傳。

### 7. 遠端 HTTP 啟動被拒絕怎麼辦？

非本機部署需設定高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`、加上 `--allow-remote`，並配置 `--ssl-certfile`／`--ssl-keyfile`，或放在已驗證的 HTTPS 反向代理後加上 `--trust-proxy`。若僅在本機使用，保持綁定 `127.0.0.1` 即可。

### 8. 支援哪些 MCP 客戶端？

任何支援 stdio 或 Streamable HTTP 的 MCP 客戶端均可使用。`connect` 子命令內建 `claude-desktop`、`claude-code`、`cursor`、`codex`、`cherry-studio`、`generic` 設定生成；亦可搭配 [skills/cityu-tronclass/SKILL.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/skills/cityu-tronclass/SKILL.md) 使用。

### 9. 如何查詢圖書館個人帳戶？

自 v0.9.7 起，請直接在[圖書館網站](https://lib.cityu.edu.mo/)辦理借閱、續借、預約及查詢罰款。MCP 提供五個圖書館公開查詢工具。升級後請重啟客戶端並刷新工具清單，更新已匯出的 Skill。舊版停用清單中的三個已移除工具名稱會被忽略。舊會話中的圖書館資料不再載入或匯出，校園會話可繼續使用。如需清除本機舊會話和專用瀏覽器配置，可執行 `logout` 後重新登入。

### 10. 出現 `vault_corrupted` 怎麼辦？

先確認所用的 `CITYU_TRONCLASS_MCP_VAULT_KEY` 與建立會話時一致；若不一致或忘記金鑰，執行 `cityu-tronclass-mcp logout` 清除本機會話後重新登入。長駐 MCP Server 在外部 `logout`＋重新登入後會自動刷新金鑰快取，不需要重啟程序。

### 11. 為什麼出現 `too_many_attempts` 或 `circuit_open`？

舊版密碼登入連續失敗 5 次會鎖定 60 秒；這是本機保護機制，請改用 `login-browser`。`circuit_open` 代表校方主機連續回傳 HTTP 429（或記錄到的限流 403）達 3 次，暫停 60 秒避免加重限流；等待後重試或檢查 `status` 的 `circuit_breakers`。

### 12. 為什麼論文庫關鍵字查詢失敗？

校方簡易檢索依賴首頁、目前的表單和校方搜尋服務。工具只在表單符合已確認的格式時送出一次查詢。若回傳 `thesis_search_form_changed`，表示未送出關鍵字。若為 `thesis_search_failed`，無法確認檢索結果，不能解讀為零筆。可用 `list_thesis_categories` 選取分類，再以 `search_thesis_base(faculty=..., local_keyword=...)` 篩選。此路徑仍會連線讀取分類，結果僅涵蓋已取得的範圍。

### 13. 如何切換帳號或更新登入？

執行 `cityu-tronclass-mcp logout` 清除目前會話，再執行 `login-browser`；如只需刷新 TronClass／URP 會話，可直接再次執行 `login-browser`。重新執行 `connect <client> --apply` 不會覆蓋你手動加入的 `env` 或 `serve` 自訂參數。

---

## 開發與授權

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
python scripts/build_release.py --verify-checksums --verify-install
```

### 專案結構

| 模組 | 職責 |
| :--- | :--- |
| `server.py` / `public_tools.py` / `planning_tools.py` / `cli.py` | 67 個 MCP 工具、權限與 CLI 入口 |
| `learning_tasks.py` / `changes.py` / `course_matching.py` | 任務、差異、預覽與跨系統課程核對 |
| `tronclass.py` / `attendance.py` | TronClass API 查詢、原生出席率計算與輸出脫敏 |
| `urp_base.py` / `urp_services.py` / `urp_records.py` / `urp_edurp.py` / `urp_room_booking.py` / `urp_timetable.py` / `urp_academic.py` / `urp_rooms.py` / `urp_workflows.py` | URP 登入跳轉、課表、成績、學籍、論文、服務申請與研討室 |
| `library_public.py` | 圖書館公開館藏、開放時間與公告 |
| `auth.py` / `browser_login.py` / `vault.py` | 舊版密碼登入節流、Microsoft SSO 瀏覽器登入與加密會話 |
| `http_client.py` / `http_server.py` / `download_links.py` | 站點白名單、限速熔斷、重用下載連結與 Streamable HTTP 防護 |
| `materials.py` / `ics_export.py` | 課件下載暫存、文字提取、Office 解壓上限與 `.ics` 匯出 |
| `privacy.py` / `probe.py` / `confirmation.py` | PII 脫敏、安全探針與寫入操作的一次性確認令牌 |

相關文件：

- [SECURITY.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/SECURITY.md) — 憑據儲存、脫敏、下載邊界與 HTTP 安全模型
- [CONTRIBUTING.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/CONTRIBUTING.md) — 貢獻流程與測試要求
- [CHANGELOG.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/CHANGELOG.md) — 版本變更紀錄
- [skills/cityu-tronclass/SKILL.md](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/skills/cityu-tronclass/SKILL.md) — 給 Agent 的操作指引

> **免責聲明**：本專案為個人開源工具，與澳門城市大學官方及 TronClass 廠商無隸屬關係。請僅用於個人合法學習與日程整理，遵守學校使用規範。

本專案採用 [MIT License](https://github.com/lychee61670-max/CityU-Tronclass-MCP/blob/main/LICENSE) 開源。
