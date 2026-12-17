<div align="center">

<img src="assets/logo.png" alt="CityU-Tronclass-MCP" width="100%" />

<br />

### 澳門城市大學 TronClass × URP 教務系統全棧 MCP 引擎

*Zero-trust local bridge connecting CityU Macau's LMS, academic portal, public calendars, and RFC 5545 `.ics` schedules directly to your AI Agent.*

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/lychee61670-max/CityU-Tronclass-MCP/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=CI)](https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml)
[![Release](https://img.shields.io/badge/version-v0.2.0-0f766e?style=flat-square)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-2.3%2B-111827?style=flat-square)](https://modelcontextprotocol.io/)
[![Tools](https://img.shields.io/badge/MCP_Tools-26-6366f1?style=flat-square)](#-tool-matrix-26-tools)
[![License](https://img.shields.io/badge/license-MIT-22c55e?style=flat-square)](LICENSE)

<p>
  <a href="#-just-ask-your-agent">對話場景</a> ·
  <a href="#-architecture">系統架構</a> ·
  <a href="#-quick-start">快速開始</a> ·
  <a href="#-tool-matrix-26-tools">26 項能力清單</a> ·
  <a href="#-security-model">零信任隱私</a> ·
  <a href="skills/cityu-tronclass/SKILL.md">Agent Skill</a>
</p>

</div>

---

> **在學期初，不用再把教務課表一條條手打進日曆；在期末週，不用在五個網頁與課件資料夾之間來回切換。**
> **CityU-Tronclass-MCP** 把澳門城市大學的 **官網校曆**、**TronClass 課程與課件**、以及 **應用中心背後的 URP 教務系統** 抽象成 26 個結構化、只讀安全的 MCP 工具，交給你常用的 AI Agent 統一調度。

---

## ✨ Just Ask Your Agent

接好之後，你只需要像平常聊天一樣問你的 Agent：

<table>
  <tr>
    <td width="50%">
      <strong>📅 整學期課表一鍵入曆</strong><br />
      <sub>「幫我抓取 2026 第一學期的正式課表，合併連堂並跳過停課與公眾假期，直接匯出成 <code>.ics</code> 檔案。」</sub>
    </td>
    <td width="50%">
      <strong>📑 直接讀懂課堂 PPT / PDF</strong><br />
      <sub>「列出《計量經濟學導論》這門課的所有 PDF 與 PPTX 課件，幫我讀完第 5 週投影片後整理核心公式。」</sub>
    </td>
  </tr>
  <tr>
    <td>
      <strong>🎓 歷年成績與學分盤點</strong><br />
      <sub>「查一下我在 URP 的歷年成績單和目前累計 GPA，順便列出這學期選科小表的總學分與教室。」</sub>
    </td>
    <td>
      <strong>⏰ DDL 提醒 & 教師答疑查詢</strong><br />
      <sub>「把近期所有未交作業 DDL 匯出成日曆提醒，再查一下本週金融學院老師的輔導時間（Office Hours）。」</sub>
    </td>
  </tr>
</table>

---

## 🏗 Architecture

```mermaid
flowchart LR
    Agent["AI Clients: Claude / Cursor / Codex / Cherry Studio"] <-->|"MCP stdio or HTTP"| Server["CityU-Tronclass-MCP: 26 Tools"]

    subgraph Local ["Local Security Boundary (Your Machine Only)"]
        Server --> Vault["Fernet Vault + OS Keyring"]
        Browser["Edge / Chrome CDP (Microsoft SSO + MFA)"] -->|"CityU Hosts Only"| Vault
        Docs["PDF / PPTX / DOCX + RFC 5545 .ics"] --- Server
    end

    Server -->|"Public HTTPS"| Cal["cityu.edu.mo: Public Academic Calendars"]
    Server -->|"Session Cookies"| TC["tronclass.cityu.edu.mo + :8082 App Center"]
    TC -->|"302 Signed URL"| Media["tcmedia.cityu.edu.mo (Cookieless)"]
    Server -->|"CAS SSO Session"| URP["urp.cityu.edu.mo: Timetable / GPA / Courses / Tuition"]
```

---

## 🛡 Security Model

設計上完全對標零信任本地代理原則：

| 原則 | 實作細節 |
| --- | --- |
| **憑證不進對話** | 密碼、Cookie 與 Token **永不**出現在 MCP 工具參數、客戶端設定環境變數或對話紀錄中。 |
| **原生適配微軟 SSO + MFA** | `login-browser` 直接喚起本機 Edge / Chrome 臨時視窗完成微軟統一身份認證與手機 Authenticator；僅保留城大網域 Cookie，**不擷取微軟或第三方站點 Cookie**。 |
| **本地加密 + 系統憑證託管** | 會話採用 `cryptography.fernet` 加密儲存，金鑰優先交由作業系統憑證管理員（`keyring`）保護。 |
| **網域白名單 & 無 Cookie 媒體下載** | 會話 Cookie 嚴格限制僅傳送至 `tronclass.cityu.edu.mo`（含 `:8082`）、`tcidentity.cityu.edu.mo` 與 `urp.cityu.edu.mo`；課件媒體跳轉至 `tcmedia.cityu.edu.mo` 時自動剝離 Cookie。 |
| **去識別化解析 & 嚴格紅線** | 解析 URP 頁面時主動剝離學號與真實姓名；**不做**自動點名、簽到、猜 PIN、自動選課或表單提交。 |

---

## ⚡ Quick Start

### 方式一：複製一段話，交給你的 Agent 自動安裝

把 [install-prompt.txt](install-prompt.txt) 貼給支援終端執行的 Agent（Claude Code、Cursor、Codex、Antigravity 等）：

```text
幫我安裝並接入 CityU-Tronclass-MCP（澳門城市大學 TronClass 與 URP 校園 MCP）：https://github.com/lychee61670-max/CityU-Tronclass-MCP
1. 複製或下載專案並建立 Python >= 3.11 虛擬環境，執行 `pip install -e .`（或使用 `uvx`）。
2. 先執行 `cityu-tronclass-mcp calendar list` 驗證免登入公開校曆查詢是否正常。
3. 使用 `cityu-tronclass-mcp connect <我的客戶端名稱>` 產生或寫入 MCP 設定，並保留我原有的其他 MCP 設定。
4. 不要向我索取學號、密碼或 Cookie；安裝完成後，告訴我如何在本機終端執行 `cityu-tronclass-mcp login-browser` 完成微軟統一身份認證登入。
```

### 方式二：60 秒手動部署（Python >= 3.11）

```powershell
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python -m venv .venv

# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e .
```

#### Step 1 · 本機完成微軟統一身份認證（僅需一次）

```powershell
# 推薦：一鍵彈出本機 Edge / Chrome 完成微軟 SSO + Authenticator
cityu-tronclass-mcp login-browser

# 或啟動 127.0.0.1 本地私密設定頁（支援瀏覽器登入與 Cookie 匯入）
cityu-tronclass-mcp setup
```

#### Step 2 · 接入你的 AI 客戶端

```powershell
# 預覽對應客戶端的 MCP 設定（支援 claude-desktop / cursor / codex / cherry-studio / generic）
cityu-tronclass-mcp connect claude-desktop
cityu-tronclass-mcp connect cursor

# 自動安全合併至現有設定檔（不覆蓋其他 MCP）
cityu-tronclass-mcp connect claude-desktop --apply
```

#### Step 3 · 終端常用指令速查

```powershell
# 免登入查詢官網校曆
cityu-tronclass-mcp calendar list
cityu-tronclass-mcp calendar read --year 2026-2027

# 一鍵匯出整學期官方課表為 .ics（自動合併 15 分鐘內連堂、跳過停課、標記補課）
cityu-tronclass-mcp export-timetable-ics --year 2026 --semester 1 --out cityu-2026-sem1.ics

# 一鍵匯出 TronClass 作業 DDL 為 .ics
cityu-tronclass-mcp export-todos-ics --out cityu-todos.ics

# 查詢 URP 歷年成績 / 選科小表 / 教師輔導時間 / 繳費單
cityu-tronclass-mcp grades
cityu-tronclass-mcp course-list
cityu-tronclass-mcp tutoring
cityu-tronclass-mcp tuition --year 2026 --semester 1

# 列出某門課的課件並提取文字（PDF / PPTX / DOCX / TXT）
cityu-tronclass-mcp files <course_id>
cityu-tronclass-mcp read-file <upload_id>
```

---

## 🧩 Tool Matrix (26 Tools)

| 領域 | 核心能力 | 工具數 | 登入要求 |
| --- | --- | :---: | :---: |
| **Status & Public Calendar** | 檢查本地會話狀態；免登入讀取官網校曆 PDF 與文字 | 3 | 公開免登 |
| **TronClass Courses & Docs** | 學期、課程、教學大綱、活動、附件清單與 PDF/PPTX/DOCX 分頁提取 | 6 | TronClass 會話 |
| **Todos, Notices & Exams** | 跨課程待辦 DDL、作業詳情、全校/課程公告、提醒、測驗成績與考試 | 7 | TronClass 會話 |
| **App Center & URP Portal** | 應用中心入口、官方週/學期課表、歷年成績與 GPA、選科小表、教師輔導、培養方案、繳費單 | 7 | 微軟 SSO 會話 |
| **RFC 5545 `.ics` Engine** | 官方整學期課表導出、TronClass DDL 導出、自訂週課表展開導出 | 3 | 視資料來源 |

<details>
<summary><strong>展開查看全部 26 個 MCP 工具詳細規格</strong></summary>

| 工具名稱 | 類型 | 說明 |
| --- | --- | --- |
| `get_capabilities` | Local | 查看本地登入狀態、可用工具與接入說明 |
| `list_academic_calendars` | Public | 列出澳門城市大學官網公開校曆 PDF（含一般課程及夜間 4 段） |
| `read_academic_calendar` | Public | 下載並快取官方校曆 PDF，提取文字內容 |
| `list_semesters` | TronClass | 列出所有學期 |
| `list_courses` | TronClass | 列出在修 / 已結束 / 全部課程 |
| `get_course_modules` | TronClass | 取得課程章節與教學大綱（`syllabuses`） |
| `list_course_materials` | TronClass | 列出課程學習活動與教材 |
| `list_course_files` | TronClass | 扁平化列出可下載的課程附件（含 `upload_id`） |
| `read_course_file` | TronClass | 下載並分頁提取 PDF / PPTX（含備忘）/ DOCX / TXT 文字 |
| `list_todos` | TronClass | 彙整跨課程待辦與作業 DDL |
| `list_course_assignments` | TronClass | 列出指定課程作業清單 |
| `get_assignment_detail` | TronClass | 取得作業要求、附件與批改狀態 |
| `list_announcements` | TronClass | 查詢全校或課程公告 |
| `list_notifications` | TronClass | 查詢 TronClass 系統通知 |
| `list_course_grades` | TronClass | 查詢課程測驗成績紀錄 |
| `list_course_exams` | TronClass | 查詢課程考試清單 |
| `list_campus_apps` | App Center | 列出 `:8082` 應用中心已開放的 18 項校內入口（已脫敏） |
| `get_my_timetable` | URP | 讀取整學期/單週真實課表（含停課/補課與公眾假期標註） |
| `get_academic_records` | URP | 解析歷年成績單、學分、等第與累計 GPA |
| `get_course_selection_list` | URP | 解析本學期選科小表與總學分（已去識別化） |
| `search_teacher_tutoring` | URP | 查詢修課教師或全校教師 Office Hours |
| `get_study_map` | URP | 讀取個人培養方案／學習地圖狀態 |
| `get_tuition_bills` | URP | 唯讀查詢學年/學期繳費帳單與收據上傳狀態 |
| `export_my_timetable_to_ics` | `.ics` Export | 一鍵抓取整學期 URP 課表並輸出 `Asia/Macau` 標準 `.ics` |
| `export_todos_to_ics` | `.ics` Export | 一鍵把 TronClass 作業 DDL 輸出為 `.ics` 提醒日曆 |
| `export_timetable_to_ics` | `.ics` Export | 通用結構化課表展開 `.ics` 匯出器 |

</details>

---

## 🛠 Development & Acknowledgments

```powershell
pip install -e ".[dev]"
pytest -q
ruff check .
```

- 靈感啟發自 [0error0warning/stu-mcp](https://github.com/0error0warning/stu-mcp)
- 相關文件：[SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CHANGELOG.md](CHANGELOG.md) · [skills/cityu-tronclass/SKILL.md](skills/cityu-tronclass/SKILL.md)

<div align="center">
  <sub>MIT License · 獨立開源社群專案，與澳門城市大學（CityU Macau）及 TronClass 官方無關，僅供學習與個人日程效率用途。</sub>
</div>
