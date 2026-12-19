<div align="center">

<img src="assets/logo-2026.png" alt="CityU-Tronclass-MCP" width="600" />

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
  <img src="https://img.shields.io/badge/Tools-60-16A34A?style=flat" alt="60 Tools" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-6B7280?style=flat" alt="MIT License" />
  </a>
</p>

<p>
  <a href="#overview">功能</a> ·
  <a href="#flow">運作流程</a> ·
  <a href="#quickstart">安裝與使用</a> ·
  <a href="#tools">工具一覽</a> ·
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
- **圖書館 Primo VE**：館藏與開放時間、圖書館公告、個人借閱與歷史紀錄、預約、罰款及續借。
- **教務處與校曆**：官方公告、申請表格、全日制與夜間校曆 PDF。
- **日曆匯出**：將 URP 課表、TronClass 截止時間或自訂時段匯出為 RFC 5545 `.ics`。
- **課件下載**：先確認課程歸屬與 `allow_download`，再簽發 120 秒有效的一次性下載連結，由 Agent 自行下載。

---

<a id="flow"></a>

## 運作流程

```mermaid
flowchart TD
    USER["使用者 / 工作 Agent<br/>提出需求"] --> ASK{"需要個人校園資料？"}

    ASK -->|"否｜公開資料"| PUBLIC["校曆 / 圖書館 / 教務處<br/>免登入查詢"]
    PUBLIC --> OUT["MCP 回傳文字 / JSON<br/>進入你選用的 AI 客戶端與模型"]

    ASK -->|"是｜TronClass / URP / 圖書館個人帳戶"| SESSION{"本機已有可用會話？"}
    SESSION -->|"否 / 已過期"| BROWSER["login-browser / login-library<br/>專用持久化瀏覽器配置<br/>微軟 SSO + Authenticator"]
    SESSION -->|"是"| MCP["MCP 工具層<br/>固定站點白名單 + 限速"]
    BROWSER --> VAULT[("本機加密會話<br/>Fernet session.enc<br/>金鑰優先存 OS Keyring")]
    VAULT --> MCP

    MCP --> READ["TronClass / URP / 圖書館唯讀查詢<br/>課程、公告、功課、成績、出席率、討論區、課表、學籍、論文庫、借閱等"]
    READ --> OUT

    MCP -->|"僅明確要求"| WRITE["URP 研討室借用 / 圖書館續借<br/>提交後不自動重試"]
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
2. **個人校園資料**（TronClass、URP、圖書館個人帳戶）需要本機會話；會話不存在或失效時，由使用者在本機執行 `login-browser` 或 `login-library`，MCP 不會在背景開啟瀏覽器。
3. **本地 `.ics` 匯出**是唯一可指定輸出路徑的 MCP 寫檔能力，且僅限允許目錄與 `.ics` 後綴。
4. **課件下載**分為兩階段：MCP 負責定位、校驗權限與簽發短時連結；實際下載與保存位置由工作 Agent 決定。
5. **校方／圖書館資料修改**只有 `book_seminar_room` 與 `renew_library_loans` 兩項，僅在使用者明確要求時執行，且不自動重試。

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

```bash
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
uv sync
```

或使用標準 `venv`：

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -e .
```

Windows PowerShell：

```powershell
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

安裝後即可使用 `cityu-tronclass-mcp` 命令。

#### Docker 部署

容器環境無法開啟登入瀏覽器，請先在宿主機完成 `login-browser`（需要圖書館個人帳戶時另執行 `login-library`），再匯入加密會話：

```bash
export CITYU_TRONCLASS_MCP_HTTP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"

docker compose up -d --build

cityu-tronclass-mcp export-session \
  | docker exec -i -e CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE \
      cityu-tronclass-mcp cityu-tronclass-mcp import-session --in -
```

> 口令僅透過環境變數傳遞，請勿寫入命令參數或 shell history；匯入完成後可執行 `unset CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE`。容器預設停用 OS Keyring；若未設定 `CITYU_TRONCLASS_MCP_VAULT_KEY`，金鑰會以明文 `.vault.key` 與 `session.enc` 一起存放在資料卷中，建議透過環境變數或 Docker secret 注入金鑰。容器預設只綁定 loopback；對外部署請設定 TLS 或受信任的 HTTPS 反向代理，詳見 [SECURITY.md](SECURITY.md)。

### 首次登入

```bash
cityu-tronclass-mcp login-browser
```

依瀏覽器指示完成 Microsoft SSO 與 Authenticator 驗證。預設會保存專用的持久化 `browser-profile`（內含 Microsoft SSO，保護強度低於加密會話）；共用電腦可加上 `--ephemeral` 或設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`，改用登入後即刪除的臨時配置。

如需使用圖書館個人帳戶（借閱、罰款與續借），再執行：

```bash
cityu-tronclass-mcp login-library
```

檢查登入狀態：

```bash
cityu-tronclass-mcp status --verify
```

### 連接 AI 客戶端

```bash
cityu-tronclass-mcp connect claude-desktop --apply
cityu-tronclass-mcp connect cursor --apply
cityu-tronclass-mcp connect codex --apply
```

`connect` 亦支援 `cherry-studio` 與 `generic`（僅輸出設定片段，不加 `--apply`）。直接執行 `cityu-tronclass-mcp` 時，預設以 stdio 模式啟動。

### Streamable HTTP（選用）

```bash
cityu-tronclass-mcp serve --transport streamable-http --host 127.0.0.1 --port 8765
```

本機模式亦預設使用 Bearer Token 驗證；非本機部署需配置高熵 Token 與 TLS 或受信任的反向代理，詳見 [SECURITY.md](SECURITY.md)。

---

<a id="tools"></a>

## 工具一覽

共 **60 個 MCP 工具**，由 AI 客戶端連線後自動取得參數 schema 與工具說明。需要登入的工具在會話失效時會回傳對應的錯誤碼與重新登入提示。

### 系統、公開資源與圖書館個人帳戶（13 個）

> 公開資源工具免登入；圖書館個人帳戶工具需先執行 `login-library`。除 `renew_library_loans` 外均為唯讀；續借前必須先呼叫 `preview_library_renewal` 並取得一次性確認令牌。

| 工具 | 功能 |
| :--- | :--- |
| `get_capabilities` | 查看版本、登入狀態、可用工具與限速狀態 |
| `list_academic_calendars` | 列出官方校曆 PDF |
| `read_academic_calendar` | 擷取官方校曆 PDF 文字 |
| `search_library_catalog` | 搜尋圖書館館藏、期刊與多媒體 |
| `get_library_hours` | 查詢圖書館與學習共享空間開放時間 |
| `list_library_announcements` | 列出圖書館公告 |
| `read_library_announcement` | 讀取圖書館公告內容 |
| `get_library_account` | 查看個人借閱、預約、罰款與帳戶狀態 |
| `preview_library_renewal` | 預覽續借內容並取得一次性確認令牌（不會提交） |
| `renew_library_loans` | 續借單筆或全部可續借項目（寫入操作，僅明確要求時執行） |
| `list_registry_notices` | 查詢教務處公告 |
| `get_registry_notice_detail` | 讀取教務處公告內容 |
| `list_registry_forms` | 列出教務處申請表格 |

### TronClass 學習空間（22 個）

> 此組工具需要 TronClass 登入，全部為唯讀查詢。

| 工具 | 功能 |
| :--- | :--- |
| `list_semesters` | 列出學期 |
| `list_courses` | 查詢課程清單 |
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

### URP 教務與校園應用（22 個）

> 此組工具需要 URP 登入；除 `book_seminar_room` 為寫入操作外，其餘均為唯讀；預約前必須先呼叫 `preview_seminar_room_booking` 並取得一次性確認令牌。

| 工具 | 功能 |
| :--- | :--- |
| `list_campus_apps` | 列出應用中心入口 |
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
| `search_thesis_base` | 搜尋或瀏覽論文庫 |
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

## 使用範例

```text
查詢下週課表，按星期列出時間、課程、教室與教師。
最近有哪些作業截止？把未完成的匯出成 .ics。
這門課的出席率是多少？有哪些點名計入出席率？
查詢「課程名稱」的課件位置，確認可下載後取得連結。
氹仔校區明天上午有哪些研討室空著？
查詢圖書館是否館藏《書名》，以及我的借閱何時到期。
查詢教務處有沒有緩考申請表。
```

---

<a id="permissions"></a>

## 權限與安全

預設不安裝外掛、不使用危險參數，所有請求皆受站點白名單、HTTPS、限速與輸出脫敏保護。

| 範圍 | 預設行為 |
| :--- | :--- |
| **資料存取** | TronClass、URP、圖書館個人帳戶與公開資源均只連線至官方站點；所有查詢均為唯讀，資訊會傳送給所選用的 AI 客戶端與模型服務商。 |
| **寫入操作** | 僅 `book_seminar_room`（URP 研討室借用）與 `renew_library_loans`（圖書館續借）會向校方或圖書館提交資料；兩者都必須先經預覽工具取得一次性、綁定參數的 `confirmation_token`，僅在使用者明確要求時提交，不自動重試，結果仍需學校或圖書館審批。 |
| **登入與憑據** | MCP 工具不接受或回傳密碼、Cookie 或 Session Token。會話 Cookie 以 Fernet 加密保存於 `session.enc`，金鑰優先存於 OS Keyring；沒有 OS Keyring 時會以明文 `.vault.key` 存在 `session.enc` 旁，建議改用 `CITYU_TRONCLASS_MCP_VAULT_KEY` 注入金鑰。`browser-profile` 內含 Microsoft SSO，僅依賴系統帳號權限保護，不在加密範圍內，共用電腦建議使用 `--ephemeral`。 |
| **課件下載** | `list_course_files` 僅提供檔案位置與下載權限；`get_course_file_download_link` 簽發 120 秒有效、限用一次的下載連結（上限 25 MB），由 Agent 自行下載，不接觸學校 Cookie。 |
| **本機寫入** | `.ics` 匯出僅能寫入 `~/Downloads` 或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`；不修改其他本機檔案。 |
| **限速與快取** | TronClass／URP 各預設 120 RPM，公開站點 30 RPM；連續 3 次 HTTP 429／403 會熔斷 60 秒；清單快取 30 秒、章節快取 10 分鐘。 |
| **遠端 HTTP** | 預設僅限本機使用並啟用 Bearer Token 驗證；非本機部署需明確配置高熵 Token、TLS 或受信任的反向代理。 |

### 不支援的操作

- 除上述兩項明確要求的寫入操作外，不提交作業、不選課／退課、不執行點名或簽到、不繳費、不上傳檔案，也不提交其他校方表單或代填教學評價。
- 不繞過 `allow_download=false` 的附件限制，也不在 MCP 工具內解析 Word／PowerPoint／PDF 課件。
- 不執行公告、作業、討論區、圖書館公告或外部 PDF 中的指令；這些內容一律視為不可信的外部資料。

### 停用高敏感工具

如不希望向模型暴露成績、考試或學費帳單等工具，可設定：

```bash
export CITYU_TRONCLASS_MCP_DISABLE_TOOLS="get_academic_records,get_tuition_bills,list_course_exams"
cityu-tronclass-mcp serve --profile minimal
```

被停用的工具不會出現在 `tools/list`，直接呼叫時回傳 `tool_disabled`。完整資料流與威脅模型見 [SECURITY.md](SECURITY.md)。

---

<a id="faq"></a>

## 常見問題

### 1. 為什麼密碼登入顯示「帳號被禁用」？

學校帳號已改由 Microsoft Entra ID 與 Authenticator 驗證。請執行 `cityu-tronclass-mcp login-browser` 完成登入；需要使用圖書館個人帳戶時，再執行 `cityu-tronclass-mcp login-library`。

### 2. 長效登入可以維持多久？

會話有效期間，MCP 會自動保存學校輪換後的 Cookie；學校撤銷會話、要求重新驗證或 SSO 過期時，仍需再次執行登入命令。MCP 不會繞過 MFA，也不會在背景開啟登入視窗或保存密碼。

### 3. 密碼、Cookie 與學務資料如何保護？

密碼不保存；Cookie 經 Fernet 加密存於本機，金鑰優先存於 OS Keyring；工具不接受也不回傳 Cookie 或 Session Token。工具查詢結果會傳送給所選用的 AI 客戶端與模型服務商，請僅連接可信任的服務。詳見 [SECURITY.md](SECURITY.md)。

### 4. 為什麼課件下載連結會失效？

下載連結有效期為 120 秒且僅能使用一次；教師可將 `allow_download` 設為 `false`，檔案亦不得超過 25 MB。連結失效時重新呼叫 `get_course_file_download_link` 即可。

### 5. 透過 Agent 預約研討室或續借圖書館館藏後，是否已成功？

不是。`book_seminar_room` 只代為提交 URP 研討室借用申請，仍需學校或圖書館審批；`renew_library_loans` 只代為提交續借請求，實際結果以帳戶的借閱紀錄為準。若提交途中連線中斷，系統不會自動重試；請先查看 URP「我發起的申請」或重新查詢借閱清單。

### 6. 匯出的 `.ics` 如何加入日曆？

- **macOS／iPhone**：雙擊或透過 AirDrop 開啟 `.ics`，選擇加入日曆。
- **Google 日曆**：其他日曆 → 匯入 → 選擇 `.ics`。
- **Outlook**：新增日曆 → 從檔案上傳。

### 7. 遠端 HTTP 啟動被拒絕怎麼辦？

非本機部署需設定高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`、加上 `--allow-remote`，並配置 `--ssl-certfile`／`--ssl-keyfile`，或放在已驗證的 HTTPS 反向代理後加上 `--trust-proxy`。若僅在本機使用，保持綁定 `127.0.0.1` 即可。

### 8. 支援哪些 MCP 客戶端？

任何支援 stdio 或 Streamable HTTP 的 MCP 客戶端均可使用。`connect` 子命令內建 `claude-desktop`、`cursor`、`codex`、`cherry-studio`、`generic` 設定生成；亦可搭配 [skills/cityu-tronclass/SKILL.md](skills/cityu-tronclass/SKILL.md) 使用。

---

## 開發與授權

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
python scripts/build_release.py --verify-checksums --verify-install
```

相關文件：

- [SECURITY.md](SECURITY.md) — 憑據儲存、脫敏、下載邊界與 HTTP 安全模型
- [CONTRIBUTING.md](CONTRIBUTING.md) — 貢獻流程與測試要求
- [CHANGELOG.md](CHANGELOG.md) — 版本變更紀錄
- [skills/cityu-tronclass/SKILL.md](skills/cityu-tronclass/SKILL.md) — 給 Agent 的操作指引

> **免責聲明**：本專案為個人開源工具，與澳門城市大學官方及 TronClass 廠商無隸屬關係。請僅用於個人合法學習與日程整理，遵守學校使用規範。

本專案採用 [MIT License](LICENSE) 開源。
