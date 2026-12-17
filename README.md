<div align="center">
  <img src="assets/logo.png" alt="CityU-Tronclass-MCP" width="100%" />
</div>

<br />

<div align="center">

**Model Context Protocol infrastructure for City University of Macau.**

<sub>澳門城市大學 TronClass 與 URP 教務系統的協議級代理層</sub>

<br />

[![CI](https://img.shields.io/github/actions/workflow/status/lychee61670-max/CityU-Tronclass-MCP/ci.yml?branch=main&style=flat-square&color=27272a&labelColor=09090b&label=build)](https://github.com/lychee61670-max/CityU-Tronclass-MCP/actions/workflows/ci.yml)

`v0.3.0` · `Python 3.11+` · `MCP 2.3` · `26 Tools` · `MIT`

</div>

<br />

---

多數校園工具停留在寫一個脆弱的爬蟲腳本，或者做一個把你帳號密碼放進對話框的簡陋外殼。

**CityU-Tronclass-MCP** 不做這些。我們只做一件更乾淨的事：把澳門城市大學分散在 **官網校曆**、**TronClass 教學平台**、**`:8082` 應用中心** 與 **URP 教務系統** 的異構數據，收斂為 26 個確定性、唯讀安全、零憑證暴露的標準 MCP 工具——至於如何閱讀、推演與規劃，交給你自己的 Agent。

---

## Topology

憑證與會話永遠停留在你本機的信任邊界之內；模型只看到去識別化後的結構化事實。

```text
  AI Client (Claude / Cursor / Codex / Cherry Studio)
       │
       │  MCP · stdio / Streamable HTTP  (Zero credentials in prompt)
       ▼
  CityU-Tronclass-MCP  [ Local Trust Boundary ]
       ├── Vault         Fernet AES-128 + OS Keyring
       ├── Browser CDP   System Edge/Chrome (Microsoft SSO + MFA, CityU hosts only)
       ├── Doc Engine    PDF / PPTX / DOCX / TXT paginated extraction
       └── ICS Engine    RFC 5545 generator (Asia/Macau, merge & holiday-aware)
       │
       ├──▶ cityu.edu.mo                 Public academic calendars (No auth)
       ├──▶ tronclass.cityu.edu.mo       Courses, todos, assignments, :8082 apps
       ├──▶ tcmedia.cityu.edu.mo         Signed courseware media (Cookieless)
       └──▶ urp.cityu.edu.mo             Timetable, GPA, courses, tutoring, tuition
```

---

## What It Replaces

| 維度 | 傳統做法 | 本專案的工程邊界 |
| --- | --- | --- |
| **身份認證** | 帳密明文寫入設定檔，或觸發 Keycloak 鎖定 | 喚起本機既有 Edge / Chrome 完成微軟 SSO 與 Authenticator；僅採集城大網域會話，丟棄微軟與第三方 Cookie |
| **課表同步** | 開學對照 PDF 逐條手打進日曆 | 直連 URP 掃描整學期週課表，自動合併連堂、**過濾「停課」**、**標註「補課」**與公眾假期，一鍵輸出 `.ics` |
| **課件閱讀** | 手動點開數十個活動下載、再拖進對話視窗 | 兩段式安全下載（`tcmedia` 簽名直鏈剝離 Cookie）與本地快取，分頁提取 PDF / PPTX（含備忘）/ DOCX 純文字 |
| **教務查詢** | 在應用中心多次跳轉核對學分與成績 | 單次結構化讀取歷年成績與累計 GPA、選科小表、教師輔導時間、培養方案與繳費明細；主動剝離學號與姓名 |
| **媒體與傳輸** | 需要單獨部署後端或依賴重型桌面環境 | 單一 Python 包原生覆蓋 `stdio` 與 `Streamable HTTP`，無頭安全運行 |

---

## Installation

### 讓 Agent 代勞

將 [install-prompt.txt](install-prompt.txt) 發給支援終端執行的 Agent（Claude Code、Cursor、Codex 等），由它完成環境部署、公開查詢校驗與客戶端接入。

### 手動部署

```powershell
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # macOS / Linux: source .venv/bin/activate
pip install -e .
```

本機完成一次微軟統一身份認證（不經由 Agent）：

```powershell
cityu-tronclass-mcp login-browser
```

寫入 AI 客戶端設定（`claude-desktop` / `cursor` / `codex` 支援 `--apply` 自動合併；`cherry-studio` / `generic` 輸出預覽片段）：

```powershell
cityu-tronclass-mcp connect claude-desktop --apply   # 另支援 cursor / codex
cityu-tronclass-mcp connect cherry-studio            # 預覽 JSON 設定片段
```

<details>
<summary>常用命令列指令</summary>

```powershell
cityu-tronclass-mcp setup                                         # 本機 127.0.0.1 私密設定頁
cityu-tronclass-mcp status --verify                               # 驗證本地加密會話是否有效
cityu-tronclass-mcp calendar list                                 # 免登入查看官網校曆 PDF
cityu-tronclass-mcp export-timetable-ics --year 2026 --semester 1 # 導出整學期官方課表 .ics
cityu-tronclass-mcp export-todos-ics                              # 導出 TronClass 作業 DDL .ics
cityu-tronclass-mcp grades                                        # 歷年成績與累計 GPA
cityu-tronclass-mcp course-list                                   # 本學期選科小表
cityu-tronclass-mcp tutoring                                      # 修課教師輔導時間
cityu-tronclass-mcp files <course_id>                             # 列出課程可下載課件
cityu-tronclass-mcp read-file <upload_id>                         # 提取課件文本
```

</details>

---

## Protocol Surface

26 個工具全部帶有 `ToolAnnotations` 唯讀/副作用標註與統一錯誤邊界。

<details>
<summary>展開完整 26 項 MCP 工具目錄</summary>

| 工具 | 作用域 | 說明 |
| --- | --- | --- |
| `get_capabilities` | Local | 檢查本地會話狀態與可用能力目錄 |
| `list_academic_calendars` | Public | 列出官網公開學年校曆 PDF |
| `read_academic_calendar` | Public | 下載並提取官方校曆 PDF 文字 |
| `list_semesters` | TronClass | 列出學期清單 |
| `list_courses` | TronClass | 列出在修 / 歷史課程 |
| `get_course_modules` | TronClass | 讀取章節模組與教學大綱 |
| `list_course_materials` | TronClass | 列出課程活動與教材 |
| `list_course_files` | TronClass | 列出可下載附件及 `upload_id` |
| `read_course_file` | TronClass | 無 Cookie 下載媒體並分頁提取 PDF / PPTX / DOCX / TXT |
| `list_todos` | TronClass | 跨課程待辦與作業 DDL |
| `list_course_assignments` | TronClass | 課程作業清單 |
| `get_assignment_detail` | TronClass | 作業詳情、附件與批改狀態 |
| `list_announcements` | TronClass | 全校與課程公告 |
| `list_notifications` | TronClass | 系統提醒訊息 |
| `list_course_grades` | TronClass | 課程測驗成績 |
| `list_course_exams` | TronClass | 課程考試清單 |
| `list_campus_apps` | App Center | `:8082` 應用中心已開放入口清單 |
| `get_my_timetable` | URP | 整學期 / 單週真實課表（含停課、補課與假期） |
| `get_academic_records` | URP | 歷年成績單與累計 GPA |
| `get_course_selection_list` | URP | 選科小表與總學分（已去識別化） |
| `search_teacher_tutoring` | URP | 修課教師或全校教師 Office Hours |
| `get_study_map` | URP | 個人培養方案狀態 |
| `get_tuition_bills` | URP | 唯讀查詢繳費帳單與收據狀態 |
| `export_my_timetable_to_ics` | Calendar | 一鍵導出整學期 URP 課表為 `.ics`（僅限工作目錄／下載目錄） |
| `export_todos_to_ics` | Calendar | 一鍵導出作業 DDL 為 `.ics`（僅限工作目錄／下載目錄） |
| `export_timetable_to_ics` | Calendar | 通用週課表展開導出為 `.ics`（僅限工作目錄／下載目錄） |

</details>

---

## Non-Goals

能做到，不代表應該做。本專案明確拒絕以下功能：

- 不提供任何形式的自動點名、簽到或 PIN 猜測。
- 不替你提交作業、選課或上傳任何教務表單。
- 不收集、不回傳任何用戶遙測或識別資料。

---

<div align="center">

[Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Agent Skill](skills/cityu-tronclass/SKILL.md)

<br />

<sub>MIT License · Independent open-source project, unaffiliated with City University of Macau or Wisdom Garden.</sub>

</div>
