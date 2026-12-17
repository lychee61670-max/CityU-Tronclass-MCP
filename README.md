<div align="center">

<img src="assets/logo.png" alt="CityU-Tronclass-MCP" width="100%" />

<br />
<br />

**Campus portals weren't built for agents. So we built the protocol layer.**
<br />
<sub>澳門城市大學 TronClass × URP 教務系統全棧 MCP 引擎 · 本地零信任直連 · RFC 5545 日曆自動化</sub>

<br />
<br />

[![CI](https://img.shields.io/github/actions/workflow/status/lychee61670-max/CityU-Tronclass-MCP/ci.yml?branch=main&style=flat-square&color=18181b&labelColor=09090b&logo=githubactions&logoColor=white&label=CI)](https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/release-v0.2.0-09090b?style=flat-square&labelColor=18181b&color=0f766e)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.11%20–%203.14-09090b?style=flat-square&labelColor=18181b&color=2563eb)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-2.3%2B-09090b?style=flat-square&labelColor=18181b&color=4f46e5)](https://modelcontextprotocol.io/)
[![Tools](https://img.shields.io/badge/tools-26_structured-09090b?style=flat-square&labelColor=18181b&color=0891b2)](#protocol-surface)
[![License](https://img.shields.io/badge/license-MIT-09090b?style=flat-square&labelColor=18181b&color=16a34a)](LICENSE)

<br />

`STDIO & Streamable HTTP` · `Microsoft SSO + MFA` · `URP Timetable -> .ics` · `PDF / PPTX / DOCX Reader` · `Zero Secrets in Chat`

<br />

[Architecture](#architecture) · [Why This Exists](#before--after) · [Quick Start](#deploy-in-60-seconds) · [26 Tools](#protocol-surface) · [Security](#zero-trust-security) · [Agent Skill](skills/cityu-tronclass/SKILL.md)

</div>

---

<div align="center">
  <img src="assets/terminal-demo.svg" alt="CityU-Tronclass-MCP Execution Trace" width="100%" />
</div>

<br />

<table>
  <tr>
    <td width="33.3%" valign="top">
      <strong>01 · PROTOCOL-NATIVE</strong><br />
      <sub>將封閉的 WebForms、CAS SSO、AngularJS 教務接口與 REST API 統一收斂為 <strong>26 個帶型別註解的 MCP 工具</strong>，適配 Claude、Cursor、Codex 與 Cherry Studio。</sub>
    </td>
    <td width="33.3%" valign="top">
      <strong>02 · ZERO-TRUST LOCAL</strong><br />
      <sub>會話以 <code>Fernet</code> 加密並由系統 <code>Keyring</code> 託管。憑證與 Cookie <strong>永不進入對話上下文</strong>，媒體下載自動剝離會話，解析結果剔除學號與姓名。</sub>
    </td>
    <td width="33.3%" valign="top">
      <strong>03 · CAMPUS-COMPLETE</strong><br />
      <sub>橫跨 <strong>官網公開校曆</strong>、<strong>TronClass 課程與課件</strong>、<strong>:8082 應用中心</strong> 與 <strong>URP 教務系統</strong>，從課表入曆到 PPT 複習一站閉環。</sub>
    </td>
  </tr>
</table>

---

## Before & After

| 過去的人肉操作 | 接入 CityU-Tronclass-MCP 之後 |
| --- | --- |
| 開學打開 URP 一週一週翻課表，手動把幾十節課逐條敲進日曆，還要核對停課、補課與澳門公眾假期 | **`export_my_timetable_to_ics`**：自動掃描整學期全部週次，合併連堂、**過濾「停課」**、**標註「補課」**，輸出 `Asia/Macau` 標準 `.ics` |
| 為了複習一門課，逐個點開活動下載幾十個 PDF / PPTX，再手動上傳給 AI | **`list_course_files` + `read_course_file`**：無 Cookie 安全下載簽名直鏈並快取，直接提取 **PDF / PPTX（含講者備忘）/ DOCX / TXT** 分頁閱讀 |
| 在應用中心跳轉多次才能分別看到歷年成績、GPA、選科小表、教師答疑與繳費單 | **`get_academic_records` / `get_course_selection_list` / `search_teacher_tutoring` / `get_tuition_bills`**：一鍵結構化直讀 |
| 每次接入新工具要冒險複製帳密、在聊天框貼 Cookie，或觸發 Keycloak 錯誤鎖定 | **`login-browser`**：喚起本機 Edge / Chrome 完成微軟 SSO + Authenticator，自動擷取城大網域會話並加密封存 |

---

## Architecture

<div align="center">
  <img src="assets/architecture.svg" alt="CityU-Tronclass-MCP Architecture" width="100%" />
</div>

- **Session Isolation**：`login-browser` 透過本機 CDP（繞過系統代理直連 `127.0.0.1`）僅採集 `tronclass.cityu.edu.mo`、`tcidentity.cityu.edu.mo` 與 `urp.cityu.edu.mo` 的會話 Cookie，**自動丟棄所有微軟與第三方網域 Cookie**。
- **Signed Media Boundary**：當 TronClass `/api/uploads/{id}/blob` 重導向至 `tcmedia.cityu.edu.mo` 時，切換為**無 Cookie 獨立客戶端**下載，絕不外洩主站會話。
- **ASP.NET ViewState & Collision Grid**：URP 課表解析器逐週追蹤 `__VIEWSTATE` / `__EVENTVALIDATION`，並正確處理同節多課 `Collision` 巢狀格與 `rowspan`。

---

## Zero-Trust Security

| 防線 | 工程實現 |
| --- | --- |
| **Credential Boundary** | 帳號密碼、Cookie、Token **不可作為任何 MCP 工具參數或設定檔環境變數**。 |
| **Host Allowlist** | HTTP Client 在每次請求前強制校驗協定（`https`）與白名單網域；越權立即拋出 `disallowed_host`。 |
| **PII Stripping** | URP 選科小表與學習地圖解析時主動剔除學號與真實姓名；`probe` 脫敏探針強制抹除所有個人欄位與 URL 參數。 |
| **Read-Only Discipline** | 不實作任何自動點名、自動簽到、PIN 猜測、自動選課或表單提交；唯一寫入僅限本地快取與 `.ics` 匯出。 |

---

## Deploy in 60 Seconds

### Option A · One-Prompt Agent Setup

將 [install-prompt.txt](install-prompt.txt) 直接貼給支援終端執行的 Agent（Claude Code、Cursor、Codex、Antigravity 等）：

```text
幫我安裝並接入 CityU-Tronclass-MCP（澳門城市大學 TronClass 與 URP 校園 MCP）：https://github.com/lychee61670-max/CityU-Tronclass-MCP
1. 複製或下載專案並建立 Python >= 3.11 虛擬環境，執行 `pip install -e .`（或使用 `uvx`）。
2. 先執行 `cityu-tronclass-mcp calendar list` 驗證免登入公開校曆查詢是否正常。
3. 使用 `cityu-tronclass-mcp connect <我的客戶端名稱>` 產生或寫入 MCP 設定，並保留我原有的其他 MCP 設定。
4. 不要向我索取學號、密碼或 Cookie；安裝完成後，告訴我如何在本機終端執行 `cityu-tronclass-mcp login-browser` 完成微軟統一身份認證登入。
```

### Option B · Manual Installation (`Python >= 3.11`)

```powershell
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# macOS / Linux: source .venv/bin/activate

pip install -e .
```

#### 1. Authenticate Locally (Microsoft SSO + Authenticator)

```powershell
# 推薦：彈出本機 Edge / Chrome 完成微軟 SSO + 手機 Authenticator（自動預熱 URP 會話）
cityu-tronclass-mcp login-browser

# 或啟動 127.0.0.1 本地私密設定頁（含一鍵瀏覽器登入與 Cookie 匯入）
cityu-tronclass-mcp setup
```

#### 2. Connect Your AI Client

```powershell
# 預覽對應客戶端的設定（支援 claude-desktop / cursor / codex / cherry-studio / generic）
cityu-tronclass-mcp connect claude-desktop
cityu-tronclass-mcp connect cursor
cityu-tronclass-mcp connect codex

# 安全合併寫入本機設定檔（保留原有其他 MCP Server）
cityu-tronclass-mcp connect claude-desktop --apply
```

#### 3. CLI Power Commands

```powershell
# 免登入：讀取官方校曆 PDF 清單與正文
cityu-tronclass-mcp calendar list
cityu-tronclass-mcp calendar read --year 2026-2027

# 一鍵匯出整學期官方課表 .ics（自動合併 15 分鐘內連堂並跳過停課）
cityu-tronclass-mcp export-timetable-ics --year 2026 --semester 1 --out cityu-2026-sem1.ics

# 一鍵匯出 TronClass 待辦 DDL .ics
cityu-tronclass-mcp export-todos-ics --out cityu-todos.ics

# 查詢 URP 歷年成績 / 選科小表 / 教師輔導時間 / 繳費單 / 課件文本
cityu-tronclass-mcp grades
cityu-tronclass-mcp course-list
cityu-tronclass-mcp tutoring
cityu-tronclass-mcp tuition --year 2026 --semester 1
cityu-tronclass-mcp files <course_id>
cityu-tronclass-mcp read-file <upload_id>
```

---

## Protocol Surface

| 模組 | 涵蓋能力 | 工具數 | 認證邊界 |
| --- | --- | :---: | --- |
| **Diagnostics & Calendar** | 本地狀態檢查、官網公開校曆目錄與 PDF 文字提取 | 3 | `Public` |
| **TronClass LMS** | 學期、課程、教學大綱、活動、作業、DDL、公告、通知、測驗與考試 | 11 | `TronClass` |
| **Courseware Engine** | 課程附件索引、安全快取下載與 PDF / PPTX / DOCX / TXT 分頁提取 | 2 | `TronClass` |
| **URP & App Center** | 應用中心清單、官方課表、歷年成績 GPA、選科小表、教師輔導、培養方案、繳費單 | 7 | `Browser SSO` |
| **Calendar Exporter** | 官方整學期課表 `.ics`、作業 DDL `.ics`、自訂排程 `.ics` | 3 | `Local / SSO` |

<details>
<summary><strong>Inspect All 26 MCP Tools</strong></summary>

| Tool | Scope | Description |
| --- | --- | --- |
| `get_capabilities` | Local | 查看本地加密會話狀態、可用工具與登入指引 |
| `list_academic_calendars` | Public | 列出 `cityu.edu.mo` 公開校曆 PDF（一般課程 / 夜間 4 段） |
| `read_academic_calendar` | Public | 下載並提取官方校曆 PDF 文字內容 |
| `list_semesters` | TronClass | 列出所有學期 |
| `list_courses` | TronClass | 列出在修 / 已結束 / 全部課程 |
| `get_course_modules` | TronClass | 取得課程章節與教學大綱（`syllabuses`） |
| `list_course_materials` | TronClass | 列出課程活動與教材 |
| `list_course_files` | TronClass | 扁平化列出可下載的課件附件與 `upload_id` |
| `read_course_file` | TronClass | 下載（無 Cookie 媒體直鏈）並分頁提取 PDF / PPTX / DOCX / TXT |
| `list_todos` | TronClass | 彙整跨課程待辦與作業 DDL |
| `list_course_assignments` | TronClass | 列出課程作業清單 |
| `get_assignment_detail` | TronClass | 取得作業要求、附件與批改狀態 |
| `list_announcements` | TronClass | 查詢全校機構公告或課程公告 |
| `list_notifications` | TronClass | 查詢 TronClass 系統通知 |
| `list_course_grades` | TronClass | 查詢課程測驗成績紀錄 |
| `list_course_exams` | TronClass | 查詢課程考試清單 |
| `list_campus_apps` | App Center | 列出 `:8082` 應用中心校內入口清單（已脫敏） |
| `get_my_timetable` | URP | 讀取整學期 / 單週真實課表（含停課、補課與假期） |
| `get_academic_records` | URP | 解析歷年成績單、學分、等第與累計 GPA |
| `get_course_selection_list` | URP | 解析選科小表與總學分（已去識別化） |
| `search_teacher_tutoring` | URP | 查詢修課教師或全校教師 Office Hours |
| `get_study_map` | URP | 讀取個人培養方案／學習地圖狀態 |
| `get_tuition_bills` | URP | 唯讀查詢學年/學期繳費帳單與收據上傳狀態 |
| `export_my_timetable_to_ics` | `.ics` | 一鍵抓取整學期 URP 課表並輸出 `Asia/Macau` 標準 `.ics` |
| `export_todos_to_ics` | `.ics` | 一鍵把 TronClass 作業 DDL 輸出為 `.ics` 提醒日曆 |
| `export_timetable_to_ics` | `.ics` | 通用結構化週課表展開 `.ics` 匯出器 |

</details>

---

## Development & Docs

```powershell
pip install -e ".[dev]"
pytest -q
ruff check .
```

[Security Policy](SECURITY.md) · [Contributing Guide](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Companion Agent Skill](skills/cityu-tronclass/SKILL.md)

<div align="center">
  <br />
  <sub><strong>MIT License</strong> · Built for City University of Macau students · Unofficial open-source project, not affiliated with CityU Macau or Wisdom Garden.</sub>
</div>
