# CityU-Tronclass-MCP

面向 AI Agents 的**澳門城市大學（City University of Macau）TronClass 與 URP 教務系統開源 MCP 工具**。
專案設計靈感來自 [0error0warning/stu-mcp](https://github.com/0error0warning/stu-mcp)：讓你的 AI 助手（Claude Desktop、Cursor、Codex、Cherry Studio 等）在嚴格保護帳號隱私的前提下，安全讀取**課程課件（PDF / PPTX / DOCX）、作業 DDL、公告、官方週課表、歷年成績與 GPA、選科小表、教師輔導時間與繳費單**，並**一鍵生成標準 `.ics` 行事曆檔案**直接同步到 Apple 日曆 / Google Calendar / Outlook。

> **免責聲明**：本專案為個人維護的獨立開源專案，與澳門城市大學（CityU Macau）及 TronClass（智園 / Wisdom Garden）官方無任何關聯。本工具僅提供**唯讀資料查詢與本地 `.ics` 匯出**，絕不提供自動點名、表單提交或任何違規自動化功能。

---

## 核心特色與隱私邊界

1. **憑證絕不進入對話或 Agent**：帳號密碼、Cookie 與 Token 不會作為 MCP 工具參數或環境變數寫入聊天紀錄。
2. **原生支援微軟 SSO + Authenticator**：一鍵彈出本機已安裝的 Edge / Chrome 完成學校「統一身份認證登入」與手機驗證，登入後自動關閉視窗並以 `Fernet` + 系統憑證庫（`keyring`）加密儲存會話，不擷取任何微軟或第三方 Cookie。
3. **官方 URP 課表直讀 → 一鍵 `.ics`**：直接翻閱 `urp.cityu.edu.mo` 整學期官方週課表，自動合併連堂、自動標記補課並跳過校曆停課與公眾假期，輸出時區為 `Asia/Macau` 的標準 `.ics` 檔案。
4. **課件 PDF / PPTX / DOCX 直讀**：安全下載課程附件（簽名媒體位址 `tcmedia.cityu.edu.mo` 全程不傳送會話 Cookie），本地快取並分頁提取純文字，讓 Agent 直接幫你整理 PPT 重點或複習題綱。
5. **全流程個人識別脫敏**：URP 頁面解析時主動剔除學號、真實姓名，確保進入 Agent 上下文與脫敏探針報告的內容乾淨可控。

---

## 工具能力一覽（26 個 MCP 工具）

| 模組 | MCP 工具 | 需要登入 | 說明 |
| --- | --- | --- | --- |
| **狀態與引導** | `get_capabilities` | 否 | 查看本地登入狀態、可用工具清單與引導說明 |
| **官網校曆** | `list_academic_calendars`、`read_academic_calendar` | 否 | 免登入抓取 `cityu.edu.mo` 官方校曆 PDF 清單與正文（含一般課程及夜間 4 段） |
| **課程與大綱** | `list_semesters`、`list_courses`、`get_course_modules`、`list_course_materials` | 是 | 查詢學期、在修/歷史課程、教學大綱章節與活動 |
| **課件附件直讀** | `list_course_files`、`read_course_file` | 是 | 列出課程可下載檔案，提取 PDF / PPTX / DOCX / TXT 文字（支援分頁） |
| **待辦與作業** | `list_todos`、`list_course_assignments`、`get_assignment_detail` | 是 | 跨課程待辦 DDL、作業說明、附件與繳交批改狀態 |
| **公告與通知** | `list_announcements`、`list_notifications`、`list_course_grades`、`list_course_exams` | 是 | 全校/課程公告、系統提醒、TronClass 測驗成績與考試 |
| **應用中心與 URP 課表** | `list_campus_apps`、`get_my_timetable` | 是 | 列出應用中心 18 項校內入口；讀取 URP 整學期/單週真實課表 |
| **URP 教務查詢** | `get_academic_records`、`get_course_selection_list`、`search_teacher_tutoring`、`get_study_map`、`get_tuition_bills` | 是 | 歷年成績與累計 GPA、選科小表、教師輔導時間、個人培養方案、唯讀繳費單查詢 |
| **`.ics` 日曆匯出** | `export_my_timetable_to_ics`、`export_todos_to_ics`、`export_timetable_to_ics` | 視來源 | 一鍵把官方整學期課表、TronClass 作業 DDL 或自訂排程匯出為 `.ics` |

---

## 一鍵讓 Agent 幫你安裝

你可以直接把 [install-prompt.txt](install-prompt.txt) 的內容複製給支援終端命令的 AI 助手（Claude Code、Cursor、Codex、Antigravity 等），由它幫你完成安裝與客戶端接入。

---

## 手動快速開始（Python >= 3.11）

### 1. 安裝

```bash
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python -m venv .venv

# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e .
```

### 2. 在本機完成微軟統一身份認證登入

```bash
# 方式 A（推薦）：一鍵彈出本機 Edge / Chrome 完成微軟 SSO + Authenticator
cityu-tronclass-mcp login-browser

# 方式 B：開啟本機 127.0.0.1 私密設定網頁（含瀏覽器登入與 Cookie 手動匯入）
cityu-tronclass-mcp setup
```

驗證連線與應用中心狀態：

```bash
cityu-tronclass-mcp status --verify
cityu-tronclass-mcp apps
```

### 3. 常用命令列指令

```bash
# 公開校曆（免登入）
cityu-tronclass-mcp calendar list
cityu-tronclass-mcp calendar read --year 2026-2027

# 一鍵匯出整學期官方課表為 .ics（自動合併 15 分鐘內連堂並跳過停課）
cityu-tronclass-mcp export-timetable-ics --year 2026 --semester 1 --out cityu-2026-sem1.ics

# 一鍵匯出 TronClass 作業 DDL 為 .ics
cityu-tronclass-mcp export-todos-ics --out cityu-todos.ics

# 查詢歷年成績與 GPA / 選科小表 / 修課教師輔導時間 / 繳費單
cityu-tronclass-mcp grades
cityu-tronclass-mcp course-list
cityu-tronclass-mcp tutoring
cityu-tronclass-mcp tuition --year 2026 --semester 1

# 列出某門課的課件檔案並提取文字
cityu-tronclass-mcp files <course_id>
cityu-tronclass-mcp read-file <upload_id>
```

### 4. 接入 AI 客戶端（Claude Desktop / Cursor / Codex / Cherry Studio）

```bash
# 預覽 JSON / TOML 設定片段（不改動任何檔案）
cityu-tronclass-mcp connect claude-desktop
cityu-tronclass-mcp connect cursor
cityu-tronclass-mcp connect codex
cityu-tronclass-mcp connect cherry-studio

# 自動安全合併寫入設定檔（支援 claude-desktop / cursor）
cityu-tronclass-mcp connect claude-desktop --apply
```

---

## 開發、測試與貢獻

```bash
pip install -e ".[dev]"
pytest -q
ruff check .
```

發送 Issue 或 PR 前請先閱讀 [CONTRIBUTING.md](CONTRIBUTING.md) 與 [SECURITY.md](SECURITY.md)。配套 Agent 使用指南見 [skills/cityu-tronclass/SKILL.md](skills/cityu-tronclass/SKILL.md)，版本紀錄見 [CHANGELOG.md](CHANGELOG.md)。

MIT License · 非澳門城市大學官方服務。
