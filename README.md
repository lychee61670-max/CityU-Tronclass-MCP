<div align="center">

<img src="assets/logo.png" alt="CityU-Tronclass-MCP" width="600" />

<h3>澳門城市大學校園教務與學習系統 MCP Server</h3>

<p>把 <strong>TronClass</strong>、<strong>URP 教務系統</strong>、<strong>圖書館 Primo VE</strong>、<strong>教務處公告表格</strong> 與 <strong>官方校曆</strong> 接入你的 AI 助手。<br/>查真實週課表、導出日曆 <code>.ics</code>、搜館藏書目、讀課件、追蹤作業 DDL、查 GPA 與教師 Office Hours，一句對話搞定。</p>

<p>
  <a href="https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml">
    <img src="https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml/badge.svg" alt="CI" />
  </a>
  <a href="https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases">
    <img src="https://img.shields.io/github/v/release/lychee61670-max/CityU-Tronclass-MCP?style=flat&color=2563eb" alt="Release" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/MCP-2.3-7C3AED?style=flat" alt="MCP 2.3" />
  <img src="https://img.shields.io/badge/Tools-38-16A34A?style=flat" alt="38 Tools" />
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?style=flat" alt="Docker" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-6B7280?style=flat" alt="MIT License" />
  </a>
</p>

<p>
  <a href="#核心亮点">核心亮點</a> ·
  <a href="#安装与使用指南">安裝配置</a> ·
  <a href="#常用-cli-命令速查">CLI 速查</a> ·
  <a href="#全部-38-个-mcp-工具清单">38 個工具清單</a> ·
  <a href="#常见问题faq">常見問題</a>
</p>

</div>

---

## 核心亮点

- **五大校園系統統一打通**：同時覆蓋 **TronClass**（課程、大綱、討論區、課堂、點名狀態、作業、公告、課件）、**URP 教務系統**（真實週課表、成績與 GPA、選課清單、教師 Office Hours、培養方案、學費賬單）、**圖書館系統**（Primo VE 館藏/索書號檢索、各校區開放時間、閉館公告）、**教務處網站**（選科指引公告與官方申請表格下載）與 **官方校曆 PDF**（免登入查詢）。
- **原生適配微軟 SSO + Authenticator 二次驗證**：提供 `login-browser` 一鍵彈出 Edge / Chrome 登入窗口（支持 Windows / macOS `.app` / Linux），默認使用專用的持久化瀏覽器配置記住微軟 SSO，以便日後自動刷新 TronClass 與 URP 會話；可用 `--ephemeral` 改回臨時配置。
- **智能 URP 課表解析與 `.ics` 日曆導出**：直接讀取 URP 週課表，自動合併相鄰節次、標註「補課」與「停課」、跳過停課時段並保留澳門公眾假期標題，生成標準 RFC 5545（`Asia/Macau` 時區）`.ics`。
- **Agent 自主下載課件入口**：`list_course_files` 回傳章節／活動位置、`course_url` 與 `allow_download`；`get_course_file_download_link` 每次建立 120 秒有效、只能使用一次的下載連結，由工作 Agent 自行用 HTTP 下載。學校 Cookie 不會交給 Agent，MCP 不再自動解析 Word／PPT／PDF。
- **跨平台與安全/性能強化**：配置頁 CSP 與 POST 表單相容、CDP 連線強制直連回環地址並忽略 `HTTP_PROXY`、遠端 HTTP 預設要求 TLS／HTTPS 反向代理、公開範例 Token 會被拒絕、課件下載必須帶 `course_id` 並在簽發及使用連結時重新校驗 `allow_download`、TronClass／URP 預設共享限速提升至 120 RPM 且可用環境變數調整、課件列表與章節快取 30 秒／10 分鐘、URP 先使用已保存的 CityU CAS Cookie 完成 SSO 跳轉，以及可移植口令加密包 `export-session` / `import-session`。

---

## 系统架构

```text
  Claude Desktop / Cursor / Codex / Cherry Studio / Custom MCP Client
                    │  stdio (default)  /  Streamable HTTP (Bearer)
                    ▼
          CityU-Tronclass-MCP (v0.6.2 · 38 Tools · Async Non-Blocking · Read-Only + .ics)
            ├── Public Campus ─────► cityu.edu.mo (Calendars) · lib.cityu.edu.mo · Primo VE · registry.cityu.edu.mo
            ├── TronClass Portal ──► tronclass.cityu.edu.mo + tcmedia (PPTX/PDF/DOCX/Discussions/Rollcalls)
            ├── URP Academic ──────► urp.cityu.edu.mo (Timetable / GPA / Office Hours / Study Map / Tuition)
            └── Local Vault ───────► Thread-Safe Atomic Fernet + OS Keyring
```

---

## 安装与使用指南

### 方式一：讓 AI Agent 幫你全自動安裝

把倉庫中的 [`install-prompt.txt`](install-prompt.txt) 內容發給你的編程 Agent（如 Claude Code、Codex、Cursor Agent），它會自動完成環境檢查、倉庫克隆、虛擬環境安裝與客戶端配置。

### 方式二：從 GitHub Releases 下載安裝（無需自己編譯）

前往 [GitHub Releases](https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases) 下載最新的 `.whl` 文件與 `SHA256SUMS.txt` 校驗後直接安裝：

```bash
pip install cityu_tronclass_mcp-0.6.2-py3-none-any.whl
```

### 方式三：源碼 / `uv` 安裝（推薦開發或鎖定依賴版本）

**環境要求**：Python `>= 3.11`，本機已安裝 Microsoft Edge / Google Chrome / Chromium（用於完成微軟統一身份認證）。

使用 `uv`（倉庫已附帶 [`uv.lock`](uv.lock) 鎖定依賴版本）：

```bash
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
uv sync
```

或使用標準 `venv`（**Windows PowerShell** / **macOS & Linux**）：

```powershell
# Windows (PowerShell)
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

```bash
# macOS / Linux
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python3 -m venv .venv
./.venv/bin/python -m pip install -e .
```

### 方式四：Docker 部署（遠端 Streamable HTTP 服務）

容器內無法直接彈出微軟 SSO 瀏覽器，請先在本機完成 `login-browser`，再用口令加密打包會話匯入容器（同時建議設置 `CITYU_TRONCLASS_MCP_VAULT_KEY` 注入加密金鑰）：

```bash
export CITYU_TRONCLASS_MCP_HTTP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
docker compose up -d --build

# 在宿主机執行一次 login-browser 後，將雙端加密會話導入容器（含 TronClass + URP）
cityu-tronclass-mcp export-session | docker exec -i -e CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE cityu-tronclass-mcp cityu-tronclass-mcp import-session --in -
```

> 安全提示：`docker-compose.yml` 預設僅映射 `127.0.0.1:8765`，所以映像內以 `--insecure-http` 運行是僅限本機端口映射的明示例外。若直接對外網暴露，請移除 `--insecure-http`，改用 `--ssl-certfile` / `--ssl-keyfile` 或 `--trust-proxy` 放在 HTTPS 反向代理後；非本機明文啟動會被預設拒絕。遠端 Agent 下載課件時另需設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL=https://你的域名`。

安裝完成後，建議先把可執行文件路徑或簡稱記下來（Windows 爲 `.\.venv\Scripts\cityu-tronclass-mcp.exe`，macOS/Linux 爲 `./.venv/bin/cityu-tronclass-mcp`）。下面示例均以 `cityu-tronclass-mcp` 代指該命令。

#### 第一步：完成校園帳號登錄

推薦使用 `login-browser`，會用一個專用且只允許目前使用者存取的 Edge / Chrome 配置記住微軟 SSO。首次請完成「統一身份認證登入」與 Authenticator；日後會話過期時再執行一次通常可直接复用已保存的 SSO 自動刷新，而不用重新輸入整套驗證。登錄成功後會自動加密保存 TronClass + URP 會話：

```bash
cityu-tronclass-mcp login-browser
```

如果你想使用瀏覽器本地小助手頁面（例如手動貼入 F12 複製的 Cookie 字串），也可以運行：

```bash
cityu-tronclass-mcp setup
```

驗證目前登錄狀態是否有效（帶 `--verify` 會發起一次輕量實時請求檢測會話是否過期）：

```bash
cityu-tronclass-mcp status --verify
```

#### 第二步：一鍵寫入 MCP 客戶端配置

`connect` 子命令支援為常見客戶端自動生成配置：

- **直接寫入本地配置文件**（支援 `claude-desktop`、`cursor`、`codex`）：

```bash
cityu-tronclass-mcp connect claude-desktop --apply
cityu-tronclass-mcp connect cursor --apply
cityu-tronclass-mcp connect codex --apply
```

- **輸出配置片段供複製貼上**（`cherry-studio` 與 `generic` 默認預覽標準配置片段）：

```bash
cityu-tronclass-mcp connect cherry-studio
cityu-tronclass-mcp connect generic
```

> 提示：直接運行不帶參數的 `cityu-tronclass-mcp`（或 `python -m cityu_tronclass_mcp`）會自動以 `serve --transport stdio` 啟動，方便各種 MCP Host 直接拉起。

#### 第三步（可選）：啟動 Streamable HTTP 模式

如果你需要從遠端機器或瀏覽器端工具連接本服務，可以啟動 Streamable HTTP 傳輸。即使僅監聽本機 `127.0.0.1`，預設也會自動生成一次性 Bearer Token 並輸出到 stderr（如明確不需要驗證可加 `--no-auth`）。綁定非本機位址時，必須同時提供 `--allow-remote`、高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`，以及 TLS（`--ssl-certfile` / `--ssl-keyfile`）或明確聲明前置 HTTPS 反向代理的 `--trust-proxy`；否則服務拒絕啟動。只有你明確接受明文傳輸風險時才加 `--insecure-http`。

```powershell
# Windows PowerShell 遠端模式示例
$env:CITYU_TRONCLASS_MCP_HTTP_TOKEN = (python -c "import secrets; print(secrets.token_urlsafe(32))")
$env:CITYU_TRONCLASS_MCP_PUBLIC_URL = "https://mcp.example.com"
cityu-tronclass-mcp serve --transport streamable-http --host 0.0.0.0 --port 8765 --allow-remote --trust-proxy --public-url $env:CITYU_TRONCLASS_MCP_PUBLIC_URL
```

本機 stdio 模式首次要求下載課件時，MCP 會自動啟動只綁定 `127.0.0.1` 的臨時下載入口；Streamable HTTP 模式則使用 `--public-url` / `CITYU_TRONCLASS_MCP_PUBLIC_URL` 對應站點的 `/downloads/<一次性口令>`。該網址本身是 120 秒、一次性的下載憑證，Agent 直接 GET 即可，不需要把主 MCP Bearer Token 交給它。

僅本機調試（無需 `--allow-remote`，會自動印出本機 Bearer Token）：

```bash
cityu-tronclass-mcp serve --transport streamable-http --host 127.0.0.1 --port 8765
```

---

## 常用 CLI 命令速查

除了作為 MCP Server 供 AI 調用，你也可以直接在終端裡運行 CLI 快速辦事：

| 分類 | 命令 | 說明 |
| :--- | :--- | :--- |
| **會話認證** | `cityu-tronclass-mcp login-browser` | 彈出瀏覽器完成微軟 SSO，保存專用持久化登入配置並抓取雙端 Cookie（加 `--ephemeral` 則用完即刪） |
| | `cityu-tronclass-mcp setup` | 啟動本地 Web 嚮導輔助配置或匯入 Cookie |
| | `cityu-tronclass-mcp login --cookie-stdin` | 從標準輸入讀取 Cookie 字串並加密保存（僅含 TronClass，不含 URP） |
| | `cityu-tronclass-mcp export-session [--out -]` | 用口令加密匯出完整雙端會話（含 URP），供無瀏覽器 / Docker 環境使用 |
| | `cityu-tronclass-mcp import-session [--in -]` | 從檔案或 stdin 解密匯入完整會話套件 |
| | `cityu-tronclass-mcp status --verify` | 查看會話狀態並遠端校驗有效性 |
| | `cityu-tronclass-mcp logout` | 徹底清除本地加密會話、`keyring` 條目、密鑰文件與課件快取（可加 `--keep-cache` 保留快取） |
| | `cityu-tronclass-mcp cache clear` | 清空本機下載的課件與官方校曆 PDF 快取 |
| **課表與日曆** | `cityu-tronclass-mcp calendar list` | 列出官方網站最新校曆 PDF 列表 |
| | `cityu-tronclass-mcp calendar read --track regular` | 解析指定學年與學制的校曆正文（支持 `evening_4_term`） |
| | `cityu-tronclass-mcp timetable --week 0` | 查看 URP 本學期真實週課表（`--merge-gap` 可合併相鄰課節） |
| | `cityu-tronclass-mcp export-timetable-ics --out cityu-timetable.ics` | 導出整學期 URP 真實課表 `.ics`（默認合併 15 分鐘間隔與 15 分鐘前提醒） |
| | `cityu-tronclass-mcp export-todos-ics --out cityu-todos.ics` | 將 TronClass 所有未完成作業 DDL 導出為 `.ics` |
| **學習與教務** | `cityu-tronclass-mcp files <course_id>` | 列出某門課在 TronClass 上的全部可下載附件與 `upload_id` |
| | `cityu-tronclass-mcp read-file <upload_id> --course-id <course_id>` | CLI 專用的課件文字提取（需明確指定所屬課程以校驗 `allow_download`） |
| | `cityu-tronclass-mcp grades` | 匯總 URP 歷年每學期成績、學分與 GPA |
| | `cityu-tronclass-mcp course-list` | 查看 URP 選課清單、學分、授課教師與教室 |
| | `cityu-tronclass-mcp tutoring --keyword "..."` | 查詢授課教師 Office Hours（加 `--all` 可搜全校教師） |
| | `cityu-tronclass-mcp study-map` | 查看個人培養方案 / 學習地圖完成狀態 |
| | `cityu-tronclass-mcp tuition` | 查看 URP 學費賬單與已上傳收據記錄（唯讀） |
| **圖書館與教務處** | `cityu-tronclass-mcp library search "python" --scope books` | 免登入檢索圖書館 Primo VE 館藏與索書號（`all`/`books`/`journals`/`multimedia`/`articles`） |
| | `cityu-tronclass-mcp library hours` | 查詢各校區圖書館與學習共享空間開放時間 |
| | `cityu-tronclass-mcp library notices --limit 10` | 列出圖書館最新開閉館公告；`library notice <id>` 讀詳情 |
| | `cityu-tronclass-mcp registry notices --lang zh` | 免登入列出教務處公告；`registry notice <id>` 讀正文 |
| | `cityu-tronclass-mcp registry forms --keyword "緩考"` | 免登入篩選並取得教務處官方表格下載連結 |
| **服務與診斷** | `cityu-tronclass-mcp connect <client> [--apply]` | 生成或寫入 MCP 客戶端配置 |
| | `cityu-tronclass-mcp doctor` | 檢查 Python、數據目錄、TLS 證書、本機瀏覽器與客戶端配置 |
| | `cityu-tronclass-mcp check-update` | 檢查 GitHub Releases 是否有新版本 |
| | `cityu-tronclass-mcp apps` | 列出澳門城大應用中心（:8082）脫敏入口清單 |
| | `cityu-tronclass-mcp probe --out probe-report-sanitized.json` | 導出脫敏後的介面結構探測報告，用於排查接口變動 |

---

## 全部 38 个 MCP 工具清单

以下工具均已在 `server.py` 註冊，AI 客戶端連接後會自動識別所有參數與描述：

### 系統與免登入公共資源（10 個）

| 工具名稱 | 權限 / 來源 | 功能說明 |
| :--- | :--- | :--- |
| `get_capabilities` | 本地檢查 | 檢查本地加密會話狀態、可用工具清單與登錄指引（不透傳本機絕對路徑） |
| `list_academic_calendars` | 公開校網 | 列出澳門城大官方最新校曆 PDF 連結（含全日制 `regular` 與夜間 `evening_4_term`） |
| `read_academic_calendar` | 公開校網 | 流式下載並提取官方校曆 PDF 文字（7 天本地 TTL 快取，支持強制刷新） |
| `search_library_catalog` | 圖書館 Primo VE | 免登入檢索圖書、期刊、多媒體與電子文章，返回索書號與在架狀態 |
| `get_library_hours` | 圖書館官網 | 免登入讀取氹仔、金龍、保怡等校區圖書館與共享空間開放時間 |
| `list_library_announcements` | 圖書館官網 | 免登入列出圖書館假期閉館與考試週延長開館通知 |
| `read_library_announcement` | 圖書館官網 | 免登入讀取指定圖書館公告正文與閉館日期表 |
| `list_registry_notices` | 教務處官網 | 免登入查詢教務處通知公告（支持 `zh`/`en`/`all` 與關鍵字檢索） |
| `get_registry_notice_detail` | 教務處官網 | 免登入讀取指定教務處公告正文與內部附件連結 |
| `list_registry_forms` | 教務處官網 | 免登入列出緩考、成績覆核、休退學、在學證明等官方表格下載連結 |

### TronClass 學習空間（18 個）

| 工具名稱 | 來源 | 功能說明 |
| :--- | :--- | :--- |
| `list_semesters` | TronClass | 獲取當前帳號關聯的全部學期列表 |
| `list_courses` | TronClass | 查詢正在進行、已結課或全部課程列表，支持按學期篩選 |
| `get_course_detail` | TronClass | 獲取指定課程的詳細元數據、開結課時間與課程大綱 |
| `list_course_instructors` | TronClass | 查詢指定課程授課教師列表（自動脫敏手機號等 PII） |
| `list_course_discussions` | TronClass | 列出指定課程討論區的話題版塊分類 |
| `list_course_classrooms` | TronClass | 列出指定課程的線下課堂安排清單 |
| `get_course_modules` | TronClass | 獲取指定課程的章節模塊與教學大綱結構 |
| `list_course_materials` | TronClass | 獲取課程內的教學活動與學習資料明細 |
| `list_course_files` | TronClass | 列出課程附件的章節／活動位置、`course_url`、`upload_id`、大小與 `allow_download` |
| `get_course_file_download_link` | TronClass / `tcmedia` | 校驗課程歸屬及 `allow_download` 後，簽發 120 秒、一次性的 Agent 下載連結；Agent 自行用 HTTP 下載文件，不接觸學校 Cookie |
| `list_todos` | TronClass | 匯總跨課程的待辦任務與作業截止時間（DDL） |
| `list_course_assignments` | TronClass | 獲取指定課程的作業列表（分頁查詢） |
| `get_assignment_detail` | TronClass | 獲取單個作業的詳細要求、附件與個人提交狀態 |
| `list_announcements` | TronClass | 讀取全校（`course_id=0`）或單門課程的公告通知 |
| `list_notifications` | TronClass | 讀取 TronClass 系統消息提醒 |
| `list_active_rollcalls` | TronClass | 查詢當前帳號進行中的課堂點名 / 雷達簽到狀態 |
| `list_course_grades` | TronClass | 讀取單門課程在 TronClass 內的測驗與平時成績 |
| `list_course_exams` | TronClass | 讀取單門課程在 TronClass 內的考試安排列表 |

### URP 教務與校園應用（7 個）

| 工具名稱 | 來源 | 功能說明 |
| :--- | :--- | :--- |
| `list_campus_apps` | 應用中心 `:8082` | 獲取澳門城大應用中心已脫敏的校園系統入口清單 |
| `get_my_timetable` | URP 教務 | 解析 `OuterStudWeeklySchedule.aspx` 真實課表（預設本週；查特定月份可傳 `start_date`/`end_date` 只抓重疊週次，整學期用 `scope='semester'` 搭配分頁） |
| `get_academic_records` | URP 教務 | 讀取各學期修課成績、學分、待評定門數及官方/計算累計 GPA（自動脫敏 PII） |
| `get_course_selection_list` | URP 教務 | 讀取本學期選課清單、學分、授課教師與上課教室（自動脫敏 PII） |
| `search_teacher_tutoring` | URP 教務 | 查詢本學期任課教師或全校教師的課外輔導時間（Office Hours） |
| `get_study_map` | URP 教務 | 讀取個人培養方案（Study Map）修讀進度與課程結構 |
| `get_tuition_bills` | URP 教務 | 唯讀查看學費賬單明細與已上傳繳費憑證記錄 |

### 本地 `.ics` 日曆導出工具（3 個）

| 工具名稱 | 特性標記 | 功能說明 |
| :--- | :--- | :--- |
| `export_my_timetable_to_ics` | 寫入本地文件 | 抓取整學期 URP 真實課表，自動合併相鄰課節並跳過「停課」，生成 RFC 5545 `.ics` |
| `export_todos_to_ics` | 寫入本地文件 | 將 TronClass 所有有截止時間的待辦作業導出為日程提醒 `.ics` |
| `export_timetable_to_ics` | 寫入本地文件 | 將結構化重複課程時段展開為整學期事件（支持手動排除假期日期）並生成 `.ics` |

> 安全與上下文限制：三個 MCP `.ics` 導出工具默認僅允許寫入下載目錄（`~/Downloads`）或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`（不再信任客戶端啟動工作目錄 `cwd`），`overwrite=False` 防止誤覆蓋，且成功寫入 `output_path` 後默認省略 `ics_content` 以節省模型上下文（如需原文可傳 `include_content=True`）。

---

> 速度與限速：預設 TronClass 與 URP 各 120 RPM（每次請求至少間隔 0.5 秒）；如學校限流或想更保守，可設定 `CITYU_TRONCLASS_MCP_RPM`、`CITYU_TRONCLASS_MCP_URP_RPM`（1–600）。URP 工具會先帶着已保存的 `tcidentity.cityu.edu.mo` Cookie 走完 CAS 跳轉，只有真的被送到 Microsoft 登入頁時才提示重新執行 `login-browser`。

## 常见问题（FAQ）

**1. 為什麼我在 TronClass 網頁直接輸入學號密碼會顯示「帳號被禁用」？**
澳門城市大學校園帳號由微軟統一身份認證（Microsoft Entra ID + Authenticator 二次驗證）接管，直接在傳統 Keycloak 帳號密碼框登入會觸發校方禁用提示。請點擊頁面的 **「統一身份認證登入」**，或者直接使用本項目的 `cityu-tronclass-mcp login-browser` 彈出瀏覽器完成登入。

**2. 我的帳號密碼和 Cookie 安全嗎？教務數據會離開本機嗎？**
- **帳號密碼與會話憑據絕不離開本機**：密碼不會被記錄，Cookie 經 `Fernet`（AES-128-CBC + HMAC）對稱加密後存於本地數據目錄，密鑰優先託管在操作系統憑據管理器（Windows Credential Manager / macOS Keychain / Linux SecretService；無憑證庫或容器環境支援 `CITYU_TRONCLASS_MCP_VAULT_KEY` 環境變量，或使用受限權限的同目錄 `.vault.key`）；整個服務嚴格唯讀教務與學習數據（不會代交作業、退選課或修改帳號設定），回傳數據自動脫敏學號與學生/發布者姓名等個人識別欄位（僅保留課程查詢所需的授課教師姓名）。
- **數據流向說明**：當你透過 Claude、Cursor、Codex 等客戶端調用工具時，**工具返回的課表、作業、成績或學費帳單摘要會作為對話內容發送給你選用的 AI 客戶端與模型服務商**，因此建議只連接你信任的模型服務。更多細節請參閱 [SECURITY.md](SECURITY.md)。

**3. 導出的 `.ics` 文件怎麼導入 Apple 日曆 / Google 日曆 / Outlook？**
- **macOS / iPhone**：雙擊 `.ics` 文件或透過隔空投送打開，選擇「添加到新日曆（如 CityU 課表）」即可一鍵批量導入，之後想清空重導只需刪除該獨立日曆。
- **Google Calendar**：網頁端左側「其他日曆 +」→「匯入」→ 選擇導出的 `.ics` 文件並指定目標日曆。
- **Outlook**：切換到日曆視圖 →「添加日曆」→「從文件上傳」即可。

**4. 會話過期了怎麼辦？**
如果 AI 提示會話已失效，只需在終端再次運行一次 `cityu-tronclass-mcp login-browser`；默認會复用專用瀏覽器配置中的微軟 SSO 自動刷新 Cookie。若使用 `--ephemeral` 或更換了系統帳號，則仍需重新完成驗證。執行 `logout` 會一併清除這份持久化登入配置。

---

## 开发、测试与开源协议

如果你希望參與開發或二次擴展，可以安裝開發依賴並運行測試與代碼檢查：

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
python scripts/build_release.py --verify-checksums --verify-install
```

相關文檔：
- [SECURITY.md](SECURITY.md) — 憑據存儲架構、PII 脫敏原則與遠程 HTTP 安全邊界
- [CONTRIBUTING.md](CONTRIBUTING.md) — 代碼規範、探針脫敏要求與 PR 流程
- [CHANGELOG.md](CHANGELOG.md) — 各版本變更紀錄
- [skills/cityu-tronclass/SKILL.md](skills/cityu-tronclass/SKILL.md) — 供 AI Agent 復用的教務作業與課表工作流技能

> **免責聲明**：本項目為個人開源學習與效率工具，與澳門城市大學官方（City University of Macau）及 TronClass 廠商無任何官方隸屬關係。請僅用於個人合法學習與日程整理用途，勿高頻並發請求校園伺服器。

本項目採用 [MIT License](LICENSE) 開源。
