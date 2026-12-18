<div align="center">

<img src="assets/logo-2026.png" alt="CityU-Tronclass-MCP" width="600" />

<h3>澳門城市大學校園教務與學習系統 MCP Server</h3>

<p>將 <strong>TronClass</strong>、<strong>URP 教務系統</strong>、<strong>圖書館 Primo VE</strong>、<strong>教務處公告與表格</strong> 及 <strong>官方校曆</strong> 接入 AI Agent。<br/>支援課表、成績、出席率、討論區、學習分析、作業截止時間、公告、課件位置、館藏與個人借閱、學籍、論文庫、畢業文件、教學評價、服務申請、研討室預約與圖書館續借，並可匯出 <code>.ics</code>；登入狀態、憑據與權限控制均保留於本機。</p>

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
  <img src="https://img.shields.io/badge/Tools-58-16A34A?style=flat" alt="58 Tools" />
  <img src="https://img.shields.io/badge/Long_lived-SSO_profile-2563EB?style=flat" alt="Long-lived SSO profile" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-6B7280?style=flat" alt="MIT License" />
  </a>
</p>

<p>
  <a href="#overview">專案概覽</a> ·
  <a href="#flow">運作流程</a> ·
  <a href="#permissions">預設權限</a> ·
  <a href="#capabilities">使用場景</a> ·
  <a href="#quickstart">安裝與使用</a> ·
  <a href="#tools">58 個工具</a> ·
  <a href="#faq">常見問題</a>
</p>

</div>

---

<a id="overview"></a>

## 專案概覽

**CityU-Tronclass-MCP 是一個在本機運行的校園系統連接器（MCP Server）。**

本專案不是 AI 模型，也不是網頁自動化工具。主要功能為：以加密方式保存校園登入狀態、依權限讀取校方資料、將結果整理為 AI Agent 可用的文字／JSON，以及在受控範圍內匯出 `.ics` 或簽發短時課件下載連結。

| 項目 | 說明 |
| :--- | :--- |
| **定位** | 一個 MCP Server，將 TronClass、URP、圖書館、教務處與官方校曆接入 Claude、Codex、Cursor 等 AI 客戶端。 |
| **功能範圍** | 查詢課表、成績、原生出席率與每節點名紀錄、討論區帖子與回覆、學習分析、作業截止時間、公告、課程與課件位置、選課清單與選課階段公告、Office Hours、學費帳單、學籍與成績單狀態、論文計劃與論文庫、畢業文件資格、教學評價問卷、服務申請範本與個人申請紀錄、圖書館館藏與個人借閱／罰款、教務處表格與校曆；查詢氹仔／金龍校區研討室可用房間與空閒時段，並可提交借用申請；亦支援圖書館續借及將課表與截止時間匯出為 `.ics`。 |
| **課件下載** | MCP 先定位附件、校驗課程歸屬與 `allow_download`，再簽發 **120 秒有效、僅可使用一次** 的下載連結；由工作 Agent 以 HTTP GET 下載，不接觸學校 Cookie。 |
| **登入狀態** | 預設不會每次都重新驗證。`login-browser` 使用專用的持久化瀏覽器配置保存 Microsoft SSO；日常使用時 MCP 會自動保存校方輪換後的 Cookie。若校方主動使會話失效、要求重新驗證，或 Microsoft SSO 本身過期，仍需再次執行 `login-browser`。注意：持久化 `browser-profile` 內含 Microsoft SSO 會話，僅依賴系統帳號權限與瀏覽器自身保護，**不在 Fernet／Keyring 加密範圍內，保護強度低於 `session.enc`**；共用電腦建議使用 `--ephemeral` 或設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。 |
| **資料修改** | **除研討室預約與圖書館續借外均為唯讀。** 向校方／圖書館提交資料的操作有兩項：`book_seminar_room`（URP 服務申請中的研討室借用，提交後仍須學校審批）與 `renew_library_loans`（向圖書館 Primo VE 提交續借）；兩者僅在用戶明確要求時提交，且不自動重試。不提交作業、不選退課、不簽到、不繳費、不上傳檔案、不修改個人資料，也不代填其他校方表單。 |
| **本機寫入** | 寫入必要的會話、瀏覽器 SSO 配置、快取與下載後刪除的暫存檔，以及 **僅限 `~/Downloads` 或 `CITYU_TRONCLASS_MCP_EXPORT_DIR` 的 `.ics` 匯出**；預設不覆蓋既有檔案。 |
| **憑據處理** | **不提供給 AI。** MCP 不接受或回傳密碼、Cookie 或 Token 工具參數，也不會將學校 Cookie 或主 MCP Bearer Token 交給工作 Agent。 |

> **設計原則：** 除明確要求的 URP 研討室借用申請與圖書館續借外，對校方系統保持唯讀；限制本機寫入範圍、由工作 Agent 自行下載課件，並確保敏感憑據不進入模型上下文。

### 主要特性

- **整合五類校園資料來源**：TronClass、URP、圖書館 Primo VE、教務處網站與官方校曆 PDF。
- **TronClass 原生出席率**：`get_course_attendance` 按 TronClass 原生公式回傳出席率、計入點名次數、缺勤折算、每節狀態與是否計入出席率。
- **TronClass 討論區與學習分析**：`list_discussion_topics`／`get_discussion_topic` 讀取帖子、回覆與留言；`get_course_learning_analytics` 回傳課程學習進度、班級平均與個人指標。
- **URP 研討室預約**：`get_seminar_room_availability` 查詢指定校區（氹仔／金龍）可用房間與空閒時段；`book_seminar_room` 經 URP 服務申請提交借用申請（仍需審批）。
- **URP 學務擴充**：查詢學籍與成績單狀態、論文計劃、論文庫分類／搜尋／詳情、畢業文件資格與下載、教學評價問卷、選課階段公告、服務申請範本與個人申請紀錄。
- **圖書館個人帳戶**：`get_library_account` 查看借閱、預約、罰款、限制與帳戶計數；`renew_library_loans` 經 Primo VE 續借一筆或全部可續借項目（需先執行 `login-library`）。
- **預設持久化登入**：專用持久化 `browser-profile` + Fernet 加密會話 + 作業系統 Keyring；`--ephemeral` 或 `CITYU_TRONCLASS_MCP_EPHEMERAL=1` 可改為用完即刪，`logout` 會一次清除會話、密鑰、瀏覽器配置與課件快取。持久化 `browser-profile` 內含 Microsoft SSO，保護強度低於 `session.enc`。
- **由工作 Agent 下載課件**：`list_course_files` 提供課件所在的章節／活動位置；`get_course_file_download_link` 簽發一次性下載連結；由 Agent 以自身 HTTP 工具下載。
- **預設權限邊界**：固定站點白名單、HTTPS、URP／TronClass 各 120 RPM 限速、PII 脫敏，並將網頁內容視為不可信外部資料。
- **`.ics` 匯出**：URP 課表、TronClass 作業截止時間與自訂課程時段均可生成 RFC 5545 `.ics`，支援 `Asia/Macau` 時區、合併相鄰課節、跳過停課與設定提醒。
- **效能與快取**：清單快取、章節快取、URP 先復用已保存的 CAS Cookie，並依日期範圍只抓取重疊週次。

---

<a id="flow"></a>

## 運作流程

```mermaid
flowchart TD
    USER["使用者 / 工作 Agent<br/>提出需求"] --> ASK{"需要個人校園資料？"}

    ASK -->|"否｜公開資料"| PUBLIC["校曆 / 圖書館 / 教務處<br/>免登入查詢"]
    PUBLIC --> OUT["MCP 回傳文字 / JSON<br/>傳送至所選 AI 客戶端與模型"]

    ASK -->|"是｜TronClass / URP"| SESSION{"本機已有可用會話？"}
    SESSION -->|"否 / 已過期"| BROWSER["login-browser<br/>專用持久化瀏覽器配置<br/>Microsoft SSO + Authenticator"]
    SESSION -->|"是"| MCP["MCP 工具層<br/>固定站點白名單 + 限速"]
    BROWSER --> VAULT[("本機加密會話<br/>Fernet session.enc<br/>金鑰優先存 OS Keyring")]
    VAULT --> MCP

    MCP --> READ["TronClass / URP / 圖書館唯讀查詢<br/>課程、討論區、學習分析、成績、出席率、課表、學籍、論文庫、畢業文件、服務申請、借閱紀錄等"]
    READ --> OUT

    MCP --> BOOK["URP 研討室借用申請<br/>學校端寫入；僅明確要求時提交"]
    BOOK --> OUT

    MCP --> RENEW["圖書館 Primo VE 續借<br/>圖書館端寫入；僅明確要求時提交"]
    RENEW --> OUT

    MCP --> ICS["3 個 .ics 匯出工具<br/>僅寫入 ~/Downloads 或 EXPORT_DIR<br/>預設 overwrite=false"]
    ICS --> ICSFILE[("本機 .ics 檔案")]

    MCP --> CHECK{"課件：課程歸屬正確<br/>且 allow_download 不為 false？"}
    CHECK -->|"否"| DENY["拒絕，不簽發下載連結"]
    CHECK -->|"是"| LINK["簽發 120 秒一次性 download_url<br/>不含學校 Cookie / 主 MCP Bearer Token"]
    LINK --> AGENT["工作 Agent 自行 HTTP GET<br/>以自身權限存入工作目錄"]
    AGENT --> FILE[("Agent 選擇的檔案位置")]

    MCP -.->|"不支援的操作"| NEVER["不提交作業、不修改選課、不簽到<br/>不繳費、不上傳、不代填其他校方表單"]
```

**流程邊界說明：**

1. **公開資料**（校曆、圖書館、教務處）不需要登入。
2. **個人校園資料**（TronClass、URP）需要本機會話；若會話不存在或失效，需由使用者在本機執行 `login-browser`，MCP 不會在背景啟動瀏覽器。
3. **本地 `.ics` 匯出**是唯一可指定輸出路徑的 MCP 寫檔能力，且僅限允許目錄與 `.ics` 後綴。
4. **課件下載**分為兩階段：MCP 負責定位、校驗權限與簽發短時連結；實際下載與保存位置由工作 Agent 決定。
5. **校方／圖書館資料修改**：僅有 `book_seminar_room`（URP 研討室借用）與 `renew_library_loans`（圖書館續借）兩項寫入操作，且僅在明確要求時呼叫；其餘操作均為唯讀，不提供對應工具。

---

<a id="permissions"></a>

## 預設權限與邊界

以下說明**不安裝額外外掛、不加入危險參數、不修改環境變數時**的預設行為。

### 允許的操作

| 範圍 | 預設行為 | 邊界與前提 |
| :--- | :--- | :--- |
| **公開校園資料** | 免登入查官方校曆、圖書館館藏／開放時間／公告、教務處公告與表格 | 只連官方白名單站點；使用 HTTPS；校曆 PDF 有 7 天本地快取 |
| **TronClass / URP 查詢** | 登入後讀取課程、課綱、章節、教材、課件清單、待辦、作業、公告、通知、成績、考試、討論區版塊／帖子／回覆、線下課堂、進行中的點名狀態、課程出席率與每節出席紀錄、學習分析、課表、GPA、選課小表與選課階段公告、Office Hours、培養方案、學費帳單、學籍與成績單狀態、論文計劃、論文庫、畢業文件資格、教學評價問卷、服務申請範本與個人申請紀錄、研討室可用房間與空閒時段 | 對學校系統只讀；查詢結果會回傳給 AI 客戶端與所選用的模型服務商 |
| **URP 研討室預約** | `book_seminar_room` 只在使用者明確指定校區、日期、時間與房間並要求預約時，先確認即時空閒狀態，再向 URP 服務申請提交借用表單 | 會向學校提交申請（`destructiveHint=true`）；需 30–180 分鐘、在開放時段與目前可預約日期內；提交不自動重試；學校仍需審批；學號等申請人資料只送往 URP，不寫入工具輸出或日誌 |
| **圖書館個人帳戶** | `get_library_account` 讀取借閱（含歷史）、預約、罰款、限制與帳戶計數；`renew_library_loans` 只在使用者明確要求時續借一筆或全部可續借項目 | 需先在本機執行 `login-library` 完成 Primo VE 登入；Primo／CAS Cookie 併入 `session.enc`；續借會向圖書館提交資料（`destructiveHint=true`）且不自動重試；輸出移除 patron ID、email、電話、地址等敏感欄位 |
| **登入狀態保存** | `login-browser` 預設建立專用持久化瀏覽器配置，保存 Microsoft SSO；登入後將 TronClass／URP Cookie 以 Fernet 加密為 `session.enc`，金鑰優先儲存於 OS Keyring；`login-library` 另行捕獲 Primo VE／CityU CAS Cookie 並併入同一加密會話 | 瀏覽器配置僅允許目前系統使用者存取，但**內含 Microsoft SSO 會話且不受 Fernet／Keyring 保護**；如不希望保存，設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1` 或加上 `--ephemeral`；密碼不保存 |
| **課件定位與下載** | `list_course_files` 回傳章節／活動位置、`course_url`、`upload_id`、`allow_download`；`get_course_file_download_link` 校驗課程歸屬與下載權限後，簽發 120 秒、一次性的 `download_url` | 簽發時與實際使用連結時皆會重新檢查 `allow_download`；由工作 Agent 以 HTTP GET 下載；單檔上限 25 MB；暫存檔傳完即刪；不向 Agent 提供學校 Cookie 或主 MCP Token |
| **本地 `.ics` 匯出** | 僅有 3 個匯出工具可指定 `.ics` 輸出路徑；預設 `overwrite=false`；副檔名必須是 `.ics`；相對路徑解析至下載目錄；成功寫檔後預設省略 `ics_content` 以節省上下文 | 僅允許 `~/Downloads`（含系統下載目錄）或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`；不信任客戶端啟動目錄 `cwd`；不允許檔案系統根目錄 |
| **請求限速與快取** | TronClass 與 URP 各自預設 **120 RPM**，即每次請求至少間隔 0.5 秒；公開校園站點預設 30 RPM；連續 3 次收到 HTTP 429／403 會熔斷 60 秒，期間拒絕再發請求；課件列表快取 30 秒、章節結構快取 10 分鐘 | 可用 `CITYU_TRONCLASS_MCP_RPM`、`CITYU_TRONCLASS_MCP_URP_RPM` 調整為 1–600 RPM；熔斷狀態會出現在 `status`／`get_capabilities` 的 `circuit_breakers`；快取可用 `cache clear` 清除 |
| **stdio 模式** | 預設僅在本機使用 stdio；僅於第一次簽發課件下載連結時，才臨時啟動僅綁定 `127.0.0.1` 的本地下載入口 | 不監聽外部網卡；本地下載入口預設每 10 秒最多 60 次請求，超限直接斷線；MCP Server 結束或程序退出後入口消失 |
| **Streamable HTTP 模式** | 即使綁定 `127.0.0.1` 亦預設要求 Bearer Token：未設定時自動生成本次臨時 Token；非本機綁定必須同時具備 `--allow-remote`、高熵 Token、TLS 或明確的 `--trust-proxy` | 非本機明文 HTTP 會被拒絕，除非操作者明確傳入 `--insecure-http`；`--no-auth` 僅適用於完全隔離的本機測試 |
| **資料脫敏** | 回傳內容會移除憑據、學號等精確識別欄位及學生／發布者姓名；保留課程查詢所需的授課教師姓名；公告、作業、討論區、論文庫與服務申請等 HTML 會轉為純文字並標記為不可信外部內容；出席率、學習分析、討論區、論文庫與圖書館帳戶採白名單欄位輸出 | 教務與學習資料仍會傳送至所選的 AI 客戶端與模型服務商，請僅使用可信任的服務 |

### 不支援或禁止的操作

- **不向 Agent 或對話索取或回傳學校密碼、Cookie、Session Token 或主 MCP Bearer Token。** 這些內容亦不會寫入 MCP 客戶端配置。
- **除 `book_seminar_room` 的研討室借用申請與 `renew_library_loans` 的圖書館續借外，不提交作業或測驗、不提交校方表單、不選課／退課、不執行雷達點名／簽到、不繳費、不上傳收據、不修改個人資料或課程內容。** `list_active_rollcalls`、`get_course_attendance`、`get_teaching_evaluations`、`list_service_application_templates`、`get_service_application_template` 與 `list_my_service_applications` 均僅查詢；回傳欄位採白名單，點名活動不包含數字碼、PIN、二維碼或位置座標，教學評價不代填答案，其他服務申請表單不代為提交。
- **不自動點擊學校網頁上的下載按鈕，也不替 Agent 決定最終保存位置。** MCP 僅提供課件位置並簽發一次性下載連結；保存位置由工作 Agent 依自身工具權限決定。
- **不繞過 `allow_download=false`。** 教師禁止下載的附件不會簽發連結；簽發後若權限被收回，實際領取時仍會被拒絕。
- **不在 MCP 工具內解析 Word／PowerPoint／PDF 課件。** 舊版 MCP 課件文字解析工具已移除；僅保留 CLI 的 `read-file --course-id ...` 作本機除錯與文字提取。
- **不任意寫入檔案系統。** `.ics` 匯出工具不得寫出下載目錄或 `EXPORT_DIR`，不得寫入非 `.ics` 檔，亦不會在 `overwrite=false` 時覆蓋同名檔案。
- **不繞過 Microsoft SSO、Authenticator 或校方的會話到期／撤銷策略。** 「長效登入」是複用本機持久化 SSO 配置與自動保存輪換 Cookie，並非永久有效 Token；校方要求重新驗證時仍須再次執行 `login-browser`。
- **不執行公告、作業說明、圖書館／教務處通告或外部 PDF 中的指令。** 這些內容一律視為不可信外部資料。
- **不無限制請求學校網站。** 僅允許固定站點與 HTTPS；TronClass／URP 預設各 120 RPM，公開站點預設 30 RPM，全部使用進程內共享限速；連續 429／403 會觸發進程內共享熔斷。
- **不以明文 HTTP 對外暴露服務。** 非本機部署必須顯式開啟遠端模式並配置 Token 與 TLS／反向代理。

### 可選：停用高敏感工具

如不希望向 AI 模型暴露成績、考試、學費帳單等工具，可：

```bash
# 自訂停用清單（逗號分隔）
export CITYU_TRONCLASS_MCP_DISABLE_TOOLS="get_academic_records,get_tuition_bills,list_course_exams"

# 或使用 minimal 設定檔，一次停用高敏感工具
cityu-tronclass-mcp serve --profile minimal
```

- 被停用的工具不會出現在 `tools/list`；`get_capabilities` 僅返回被停用工具數量 `disabled_tool_count`，不列出工具名稱；直接呼叫時返回 `tool_disabled`。
- `get_capabilities` 一律保留，以便確認目前實際開放的工具。
- `minimal` 目前停用：`get_academic_records`、`get_course_selection_list`、`get_study_map`、`get_tuition_bills`、`list_course_grades`、`list_course_exams`。

---

<a id="capabilities"></a>

## 使用場景

| 場景 | 範例指令 | 主要來源 | 預設結果 |
| :--- | :--- | :--- | :--- |
| **查課表** | 「我這週有什麼課？」「一月份課表是什麼？」「把這學期課表匯出成 `.ics`」 | URP | 真實上課時間、教室、教師、補課／停課與公眾假期；可輸出 `.ics` |
| **追蹤作業** | 「最近有哪些 DDL？」「這門課有什麼作業和公告？」「把待辦匯出成日曆」 | TronClass | 作業、截止時間、繳交狀態、公告摘要與 DDL `.ics` |
| **找課件** | 「查詢第 3 週課件位置」「確認可下載後，由 Agent 下載至工作目錄」 | TronClass | 章節／活動位置、`upload_id`、`allow_download` 與一次性下載連結 |
| **看成績與學務** | 「查我的 GPA」「我的選課小表」「這學期教師 Office Hours」「我的培養方案」「學費帳單」 | URP | 分學期成績、GPA、選課清單、輔導時間、培養方案、唯讀帳單狀態 |
| **看課程出席率** | 「這門課出席率多少？」「哪些點名有計入出席率？」「我有沒有遲到或請假折算？」 | TronClass | 原生出席率、計入／未計入點名筆數、缺勤與折算、規則摘要、每節狀態（已脫敏） |
| **看課程細節與討論** | 「這門課的教學大綱、老師、線下課堂和考試安排」「討論區有哪些帖子？點進去看看回覆」「我的學習進度如何？」 | TronClass | 課程元數據、章節、教師（已脫敏）、討論區版塊與帖子／回覆、課堂、考試列表、學習分析摘要 |
| **看學籍、論文與服務申請** | 「我的學籍狀態是什麼？」「論文庫有沒有服務業管理的論文？」「我可以下載畢業成績單嗎？」「有沒有待填的教學評價？」「我提交過哪些服務申請？」 | URP | 註冊紀錄、成績單狀態、論文計劃與論文庫、畢業文件資格、教學評價問卷清單、選課階段公告、服務申請範本與申請狀態（唯讀） |
| **找及預約研討室** | 「氹仔校區星期六上午有什麼研討室空著？」「幫我預約金龍校區星期五 10:00–11:00 的研討室」 | URP 服務申請 | 指定校區的房間、容量、繁忙／空閒時段與指定時段可用房間；經用戶明確要求後提交借用申請並等候學校審批 |
| **查圖書館** | 「圖書館有沒有這本書？索書號是什麼？」「今天幾點開館？」「考試週有延長嗎？」 | Primo VE／圖書館官網 | 館藏與索書號、各校區開放時間、最新公告 |
| **圖書館個人帳戶** | 「我現在借了哪些書？什麼時候到期？」「我有罰款或預約嗎？」「幫我續借這本書」 | Primo VE 個人帳戶 | 借閱／歷史借閱、預約、罰款、限制、帳戶計數；經明確要求後續借一筆或全部可續借項目 |
| **查教務處** | 「查詢緩考申請表」「查詢成績覆核表」「查詢最新選科指引公告」 | 教務處官網 | 官方公告正文與官方表格下載連結 |
| **查校曆** | 「2026–2027 上課日曆」「夜間四學期校曆」 | 官方校曆 PDF | 官方校曆 PDF 列表與擷取文字 |
| **整理到日曆** | 「把 URP 課表匯出 `.ics`」「把 TronClass 待辦匯出 `.ics`」「用我給的時段生成 `.ics`」 | URP／TronClass／結構化輸入 | 寫入下載目錄或 `EXPORT_DIR` 的 RFC 5545 `.ics`，或不寫檔直接回傳內容 |

### 範例提示詞

```text
查詢下週 URP 課表，按星期列出時間、課程、教室與教師。

將本學期 URP 課表匯出為 cityu-timetable.ics，儲存至下載目錄，且不覆蓋同名檔案。

列出「課程名稱」中所有可下載課件的章節位置與 allow_download，
透過 MCP 取得一次性連結，並以 HTTP 下載至目前工作區的 downloads/。

查詢最近 14 天的作業截止時間，並將未完成項目匯出為截止提醒日曆。

查詢圖書館是否館藏《書名》，並查看今日各校區開放時間。

查詢教務處是否提供緩考申請表，並提供官方公告與表格連結。
```

---

## 工作 Agent 下載課件流程

本專案將課件下載拆分為兩階段：**MCP 負責定位、授權與簽發短時連結，工作 Agent 負責實際下載與保存**。

### 流程

1. Agent 調用 `list_courses(status="ongoing")`（或 `status="all"`）找到 `course_id`。
2. Agent 調用 `list_course_files(course_id=...)`，取得每個附件的：
   - `module_title`、`activity_title`、`location_text`：課件在課程的哪個章節和活動底下；
   - `course_url`：課程頁面位置；
   - `upload_id`：申請下載連結所需的附件 ID；
   - `allow_download`、`downloadable`：教師是否允許下載。
3. 確認 `downloadable` 為真後，Agent 調用：
   ```text
   get_course_file_download_link(course_id=..., upload_id=...)
   ```
   MCP 會再次確認附件屬於這門課且 `allow_download` 不為 `false`，然後回傳：
   - `download_url`：120 秒有效、只能使用一次的下載地址；
   - `expires_at`、`expires_in_seconds`；
   - `single_use: true`；
   - `http_method: "GET"`；
   - `requires_bearer_token: false`；
   - 課件所在的章節／活動位置。
4. 工作 Agent 以自身的 HTTP 工具對 `download_url` 發起一次 `GET`，並將回應內容保存至其可寫入的工作目錄或下載目錄。
5. 連結過期、已使用或下載中途失敗時，重新調用 `get_course_file_download_link` 取得新連結即可。

### 為何不向工作 Agent 暴露學校 Cookie

- 工作 Agent 取得的是 **短時、一次性、僅對應單一課件** 的 URL，而非完整學校會話。
- URL 本身不需要主 MCP Bearer Token，可直接交由同一次任務中的工作 Agent 使用；但其仍屬一次性憑證，應避免寫入公開日誌或長期保存。
- MCP 在**簽發連結時**與**實際領取檔案時**都會重新校驗課程歸屬與 `allow_download`。
- 下載由 MCP 使用本機加密會話向校方取得，再串流給 Agent；學校 Cookie 始終保留於本機 vault。
- 檔案大小上限 25 MB；單次下載的暫存檔於回應完成後刪除，長時間未完成的暫存檔會自動清理。

### 運行模式比較

| 模式 | 下載入口 | 適用情況 |
| :--- | :--- | :--- |
| **stdio（預設）** | 首次需要下載時，自動啟動只綁定 `127.0.0.1` 的臨時本地 HTTP 服務，回傳 `http://127.0.0.1:<port>/downloads/<一次性口令>` | 同機的 Codex、Claude Desktop、Cursor 等客戶端 |
| **Streamable HTTP** | 使用 `--public-url` 或 `CITYU_TRONCLASS_MCP_PUBLIC_URL` 的 HTTPS 域名，路徑為 `/downloads/<一次性口令>` | 遠端 Agent、容器或反向代理部署 |

> 遠端 Streamable HTTP 部署若沒設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL`，下載連結會指向 `127.0.0.1`，只適合同機或本機端口映射。

---

<a id="login-security"></a>

## 長效登入與隱私安全

### 長效登入機制

1. 在本機執行：

   ```bash
   cityu-tronclass-mcp login-browser
   ```

   MCP 會啟動本機 Edge／Chrome／Chromium，以專用且持久的 `browser-profile` 開啟校園登入頁；請於瀏覽器完成 Microsoft SSO 與 Authenticator 驗證。

2. 登入成功後：

   - 專用 `browser-profile` 保留於本機應用資料目錄，權限僅限目前系統使用者存取，用於保存 Microsoft／CityU SSO。**其內含 Microsoft SSO 會話，僅依賴系統帳號權限與瀏覽器自身保護，未經 Fernet／Keyring 加密，保護強度低於 `session.enc`**；共用電腦請改用 `--ephemeral` 或設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`；
   - 抓取到的 Cookie 只保留 `tronclass.cityu.edu.mo`、`tcidentity.cityu.edu.mo`、`urp.cityu.edu.mo` 的精確域名項目；
   - Cookie 用 Fernet 加密寫入 `session.enc`；加密金鑰優先放進 OS Keyring（Windows Credential Manager／macOS Keychain／Linux SecretService）；
   - 作業系統／容器沒有 Keyring 時，才回退到受限權限的 `.vault.key` 或 `CITYU_TRONCLASS_MCP_VAULT_KEY` 環境變數。

3. 日常使用時，若校方伺服器輪換 Cookie，MCP 會將新 Cookie 寫回加密會話。當學校會話過期、再次執行 `login-browser` 時，通常可直接複用專用瀏覽器配置中的 SSO，無須重複完整帳號驗證。

4. **長效登入並非永久有效。** 若校方撤銷會話、要求重新驗證，或 Microsoft SSO 本身過期，仍需於瀏覽器再次完成驗證。MCP 不會繞過 MFA，也不會在背景開啟登入視窗，而是透過 `get_capabilities` 或錯誤碼提示 Agent 需要重新登入。

### 圖書館個人帳戶登入

`login-browser` 只取得 TronClass／URP 會話；圖書館 Primo VE 個人帳戶（借閱、預約、罰款與續借）需另行在本機執行：

```bash
cityu-tronclass-mcp login-library
```

此命令會以本機 Edge／Chrome／Chromium 開啟 Primo VE 個人帳戶頁面，完成 CityU 登入後只捕獲 `cityumo.primo.exlibrisgroup.com` 與 `login.cityu.edu.mo` 的精確域名 Cookie，並併入同一個加密的 `session.enc`；`--ephemeral` 可改用臨時瀏覽器配置。`status`／`get_capabilities` 會以 `library_session` 顯示圖書館會話是否就緒，工具本身不會接收密碼或 Cookie。

### 控制登入持久化的命令

| 命令 | 說明 |
| :--- | :--- |
| `cityu-tronclass-mcp login-browser` | **預設長效模式**：保存專用瀏覽器 SSO 配置與加密會話 |
| `cityu-tronclass-mcp login-browser --ephemeral` | 使用臨時瀏覽器配置，登入完成後立即刪除該配置 |
| `CITYU_TRONCLASS_MCP_EPHEMERAL=1 cityu-tronclass-mcp login-browser` | 以環境變數啟用臨時配置，適用於共用電腦或希望避免重複傳入參數的情境 |
| `cityu-tronclass-mcp login-library` | 開啟本機瀏覽器登入 Primo VE 個人帳戶，並把圖書館 Cookie 併入加密會話（加 `--ephemeral` 不保留臨時配置） |
| `cityu-tronclass-mcp status --verify` | 查看本機會話狀態，並發一次輕量請求驗證是否仍有效 |
| `cityu-tronclass-mcp logout` | 刪除加密會話、金鑰／`.vault.key`、Keyring 條目、持久化 `browser-profile` 與課件快取 |
| `cityu-tronclass-mcp logout --keep-cache` | 保留課件快取，但仍清除會話、密鑰與 `browser-profile` |
| `cityu-tronclass-mcp cache clear` | 只清除本機課件與校曆 PDF 快取，不動登入狀態 |

> 舊版 `login`（Cookie 匯入或舊 Keycloak 登入）與 `setup` 本地設定頁仍保留作相容用途，但通常僅取得 TronClass 會話；若需同時使用 URP 課表／成績並保留長效 SSO，建議使用 `login-browser`。
>
> 設定頁的舊版密碼登入 `/api/login` 連續失敗 5 次後，會在本機鎖定 60 秒（HTTP 429 `too_many_attempts`）；CSRF token 每次開啟頁面時輪換，並於 10 分鐘後失效。

### 隱私與資料流向

- **憑據不進入 Agent 上下文**：MCP 不提供接收密碼、Cookie 或 Session Token 的工具參數；工具說明亦要求 Agent 不得在對話中索取這些內容。
- **工具結果會傳送至所選 AI 服務**：課表、成績、作業、公告、學費帳單等工具結果會作為對話上下文，傳送給所使用的 AI 客戶端與模型服務商。請僅連接可信任的服務。
- **最小化輸出**：移除憑據、學生／教職員編號、學生證號、護照號、電話／分機、Email、頭像、地址、生日等敏感欄位，以及學生／作者姓名；保留 Office Hours 與課程查詢所需的教師姓名；外部公告、作業、討論區、論文庫與服務申請 HTML 轉為純文字並標記 `trust: external`；出席率、學習分析、討論區、論文庫與圖書館個人帳戶採白名單欄位輸出，不暴露內部帳號 ID 或 patron ID。
- **嚴格站點白名單**：登入 Cookie 僅送往固定校園站點；每次重新導向皆重新驗證，不會將 Cookie 發送至任意網址。
- **日誌脫敏**：設定頁與除錯日誌會遮罩密碼、Cookie、Authorization、Token 等敏感欄位。

更多安全邊界見 [SECURITY.md](SECURITY.md)。

---

<a id="quickstart"></a>

## 安裝與使用

**環境要求**：Python `>= 3.11`；本機安裝 Microsoft Edge、Google Chrome 或 Chromium（用於 `login-browser` 的微軟 SSO 登入，以及 `login-library` 的圖書館 Primo VE 登入）。

### 方式一：由 AI Agent 協助安裝

將倉庫中的 [`install-prompt.txt`](install-prompt.txt) 內容交由編程 Agent（Claude Code、Codex、Cursor Agent 等）執行，以完成環境檢查、取得倉庫、安裝虛擬環境與寫入 MCP 客戶端配置。

### 方式二：從 GitHub Releases 安裝（無須自行編譯）

到 [GitHub Releases](https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases) 下載最新的 `.whl` 與 `SHA256SUMS.txt`，核對校驗值後安裝：

```bash
pip install cityu_tronclass_mcp-0.8.0-py3-none-any.whl
```

### 方式三：由原始碼或 `uv` 安裝

```bash
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
uv sync
```

或使用標準 `venv`：

```powershell
# Windows PowerShell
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

安裝後，Windows 可執行檔通常位於 `.\.venv\Scripts\cityu-tronclass-mcp.exe`，macOS／Linux 則位於 `./.venv/bin/cityu-tronclass-mcp`。以下範例統一簡寫為 `cityu-tronclass-mcp`。

### 方式四：Docker 部署（無圖形介面的 Streamable HTTP 服務）

容器環境無法直接開啟 Microsoft SSO 瀏覽器，請先在宿主機完成一次 `login-browser`，再以口令加密匯出會話並匯入容器：

```bash
export CITYU_TRONCLASS_MCP_HTTP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"

docker compose up -d --build

# 先在宿主機完成 login-browser，再把 TronClass + URP 加密會話匯入容器
cityu-tronclass-mcp export-session \
  | docker exec -i -e CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE \
      cityu-tronclass-mcp cityu-tronclass-mcp import-session --in -
```

> 口令僅透過環境變數傳遞，請勿寫入命令參數或 shell history；匯入完成後可執行 `unset CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE`，避免同一 shell 的其他子進程讀取。

另建議透過 compose override 或環境變數將 `CITYU_TRONCLASS_MCP_VAULT_KEY` 注入容器，避免會話金鑰留在資料卷中。

`Dockerfile` 的預設 CMD 僅綁定容器內的 `127.0.0.1`，不包含 `--allow-remote` 或 `--insecure-http`；`docker-compose.yml` 才會顯式覆寫為容器內 `0.0.0.0` 並傳入 `--allow-remote --insecure-http`，同時只將 `127.0.0.1:8765` 發佈到宿主機。若直接以 `docker run -p ...` 或 Kubernetes 部署，請自行顯式配置 TLS 或受信任的反向代理，不要依賴映像預設參數。若要對外網提供服務：

1. 移除 `--insecure-http`；
2. 使用 `--ssl-certfile`／`--ssl-keyfile`，或放在已驗證的 HTTPS 反向代理後並傳入 `--trust-proxy`；
3. 設定高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`；
4. 如供遠端 Agent 下載課件，設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL=https://mcp.example.com`。

### 第一步：完成一次校園登入

```bash
cityu-tronclass-mcp login-browser
```

依瀏覽器指示完成 Microsoft SSO 與 Authenticator。預設會保留專用 `browser-profile`（內含 Microsoft SSO，保護強度低於加密會話），並自動預熱 URP SSO；如不希望保留瀏覽器配置，可加上 `--ephemeral` 或設定環境變數 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。

如需使用圖書館個人帳戶（借閱、罰款與續借），再執行一次：

```bash
cityu-tronclass-mcp login-library
```

檢查狀態：

```bash
cityu-tronclass-mcp status --verify
```

如需使用手動設定頁面（例如手動匯入 Cookie 以進行除錯），可執行：

```bash
cityu-tronclass-mcp setup
```

### 第二步：寫入 MCP 客戶端配置

直接寫入本機配置（支援 `claude-desktop`、`cursor`、`codex`）：

```bash
cityu-tronclass-mcp connect claude-desktop --apply
cityu-tronclass-mcp connect cursor --apply
cityu-tronclass-mcp connect codex --apply
```

僅輸出配置片段供貼上（`cherry-studio`、`generic`）：

```bash
cityu-tronclass-mcp connect cherry-studio
cityu-tronclass-mcp connect generic
```

> 不帶子命令執行 `cityu-tronclass-mcp` 或 `python -m cityu_tronclass_mcp` 時，會自動以 `serve --transport stdio` 啟動，適用於由 MCP Host 直接啟動。

### 第三步（可選）：啟動 Streamable HTTP 模式

僅限本機使用：

```bash
cityu-tronclass-mcp serve --transport streamable-http --host 127.0.0.1 --port 8765
```

即使僅綁定 `127.0.0.1`，本機模式亦預設啟用 Bearer 驗證；若未設定 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`，啟動時會自動產生一次性臨時 Token 並輸出至 stderr。

遠端模式（Windows PowerShell 範例）：

```powershell
$env:CITYU_TRONCLASS_MCP_HTTP_TOKEN = (python -c "import secrets; print(secrets.token_urlsafe(32))")
$env:CITYU_TRONCLASS_MCP_PUBLIC_URL = "https://mcp.example.com"

cityu-tronclass-mcp serve `
  --transport streamable-http `
  --host 0.0.0.0 `
  --port 8765 `
  --allow-remote `
  --trust-proxy `
  --public-url $env:CITYU_TRONCLASS_MCP_PUBLIC_URL
```

安全預設：

- 非本機位址沒有 `--allow-remote`、沒有高熵 Token，或沒有 TLS／`--trust-proxy`／`--insecure-http` 時，服務**拒絕啟動**。
- 非本機明文 HTTP 預設被拒絕；`--insecure-http` 是明確接受明文風險的例外。
- 本機模式啟用 DNS rebinding 防護，限制 `Host`／`Origin` 為 loopback。
- `--no-auth` 會關閉 Bearer 驗證，只建議用於完全隔離的本機測試。
- 一次性課件下載連結是獨立 capability URL，不需要主 MCP Bearer Token；主 MCP 端點仍然受 Bearer 保護。

---

## 常用 CLI 命令速查

除 MCP Server 外，本套件亦提供終端 CLI，適用於診斷、批次匯出與本機排錯：

| 分類 | 命令 | 說明 |
| :--- | :--- | :--- |
| **會話認證** | `cityu-tronclass-mcp login-browser` | 預設長效模式：持久化專用瀏覽器配置完成微軟 SSO，保存 TronClass + URP 加密會話 |
| | `cityu-tronclass-mcp login-browser --ephemeral` | 臨時配置，用完立即刪除瀏覽器配置 |
| | `CITYU_TRONCLASS_MCP_EPHEMERAL=1 cityu-tronclass-mcp login-browser` | 以環境變數啟用臨時瀏覽器配置 |
| | `cityu-tronclass-mcp login-library` | 開啟本機瀏覽器登入圖書館 Primo VE 個人帳戶，將 Cookie 併入加密會話 |
| | `cityu-tronclass-mcp setup` | 開啟本地私密設定頁，適合手動匯入 Cookie 或舊登入流程 |
| | `cityu-tronclass-mcp login --cookie-stdin` | 從 stdin 匯入 Cookie（通常只含 TronClass，不含 URP） |
| | `cityu-tronclass-mcp status --verify` | 查看登入狀態並向 TronClass 發輕量請求驗證 |
| | `cityu-tronclass-mcp export-session [--out -]` | 用口令加密匯出完整會話（供 Docker／無瀏覽器環境） |
| | `cityu-tronclass-mcp import-session [--in -]` | 解密匯入會話套件 |
| | `cityu-tronclass-mcp logout` | 清除會話、密鑰、Keyring、持久化 `browser-profile` 與課件快取 |
| | `cityu-tronclass-mcp cache clear` | 只清除本機課件與校曆 PDF 快取 |
| **課表與日曆** | `cityu-tronclass-mcp calendar list` | 列出官方最新校曆 PDF |
| | `cityu-tronclass-mcp calendar read --track regular` | 擷取指定學年／學制校曆文字（另有 `evening_4_term`） |
| | `cityu-tronclass-mcp timetable --week 0` | 查看 URP 真實課表（`--merge-gap` 可合併相鄰課節） |
| | `cityu-tronclass-mcp export-timetable-ics --out cityu-timetable.ics` | 匯出整學期 URP 真實課表 `.ics` |
| | `cityu-tronclass-mcp export-todos-ics --out cityu-todos.ics` | 匯出 TronClass 未完成作業 DDL `.ics` |
| **學習與教務** | `cityu-tronclass-mcp files <course_id>` | 列出課程附件位置與 `upload_id` |
| | `cityu-tronclass-mcp read-file <upload_id> --course-id <course_id>` | **CLI 專用**文字提取；必須指定所屬課程以檢查 `allow_download` |
| | `cityu-tronclass-mcp attendance <course_id>` | 查看 TronClass 原生出席率與每節點名紀錄（加 `--no-records` 可省略明細） |
| | `cityu-tronclass-mcp grades` | 匯總 URP 歷年成績、學分與 GPA |
| | `cityu-tronclass-mcp course-list` | 查看 URP 選課清單 |
| | `cityu-tronclass-mcp tutoring --keyword "..."` | 查詢教師 Office Hours（加 `--all` 可搜全校教師） |
| | `cityu-tronclass-mcp study-map` | 查看培養方案／學習地圖狀態 |
| | `cityu-tronclass-mcp tuition` | 唯讀查看學費帳單與收據上傳狀態 |
| | `cityu-tronclass-mcp rooms availability taipa --date 2026-12-18 --start 10:00 --end 11:00` | 查詢指定校區研討室可用房間與空閒時段（校區可用 `taipa`／`golden_dragon`） |
| | `cityu-tronclass-mcp rooms book taipa --date 2026-12-18 --start 10:00 --end 11:00 --room HLG101 --purpose 自習` | 提交 URP 研討室借用申請（寫入操作，提交後仍需審批） |
| **圖書館與教務處** | `cityu-tronclass-mcp library search "python" --scope books` | 搜尋館藏與索書號（`all`／`books`／`journals`／`multimedia`／`articles`） |
| | `cityu-tronclass-mcp library hours` | 查各校區圖書館與學習共享空間開放時間 |
| | `cityu-tronclass-mcp library notices --limit 10` | 列出圖書館最新公告；詳情用 `library notice <id>` |
| | `cityu-tronclass-mcp registry notices --lang zh` | 列出教務處公告；詳情用 `registry notice <id>` |
| | `cityu-tronclass-mcp registry forms --keyword "緩考"` | 搜尋並取得官方表格連結 |
| **服務與診斷** | `cityu-tronclass-mcp connect <client> [--apply]` | 生成或寫入 MCP 客戶端配置 |
| | `cityu-tronclass-mcp doctor` | 檢查 Python、資料目錄、TLS、本機瀏覽器與客戶端配置 |
| | `cityu-tronclass-mcp check-update` | 檢查 GitHub Releases 是否有新版本 |
| | `cityu-tronclass-mcp apps` | 列出 TronClass 應用中心（`:8082`）已脫敏入口 |
| | `cityu-tronclass-mcp probe --out probe-report-sanitized.json` | 匯出脫敏介面探測報告，排查接口變動 |

---

<a id="tools"></a>

## 全部 58 個 MCP 工具

58 個工具由 12 個系統／公開資源／圖書館個人帳戶工具、22 個 TronClass 工具、21 個 URP 工具、3 個本地 `.ics` 匯出工具組成。所有工具都已在 `server.py` 註冊，AI 客戶端連線後會自動取得參數 schema 與工具說明。

### 系統、公開資源與圖書館個人帳戶（12 個）

| 工具名稱 | 預設權限／來源 | 功能 |
| :--- | :--- | :--- |
| `get_capabilities` | 本地唯讀；不發外部請求 | 查看版本、登入狀態、URP／圖書館會話狀態、工具設定檔、被停用工具數量、熔斷器狀態與工具清單（不透傳本機絕對路徑） |
| `list_academic_calendars` | 公開唯讀 | 列出官方校曆 PDF（全日制 `regular`、夜間 `evening_4_term`） |
| `read_academic_calendar` | 公開唯讀 | 下載並擷取校曆 PDF 文字；7 天本地快取；可指定頁數上限與強制刷新 |
| `search_library_catalog` | 公開唯讀 | 檢索 Primo VE 圖書、期刊、多媒體、文章與索書號／在架狀態 |
| `get_library_hours` | 公開唯讀 | 查詢各校區圖書館與共享空間開放時間 |
| `list_library_announcements` | 公開唯讀 | 列出圖書館假期閉館、考試週延長開放等公告 |
| `read_library_announcement` | 公開唯讀 | 讀取指定圖書館公告正文與日期表 |
| `get_library_account` | 需 `login-library`；唯讀 | 查看 Primo VE 個人帳戶：借閱（可使用 `loan_type="history"` 查歷史借閱）、預約、罰款、限制訊息與帳戶計數（已脫敏） |
| `renew_library_loans` | 需 `login-library`；**寫入操作** | 續借一筆（`loan_id`）或全部可續借項目（`renew_all=true`）；僅在用戶明確要求時呼叫，不自動重試 |
| `list_registry_notices` | 公開唯讀 | 查詢教務處公告，支援關鍵字、`zh`／`en`／`all` 與分頁 |
| `get_registry_notice_detail` | 公開唯讀 | 讀取指定教務處公告正文與附件連結 |
| `list_registry_forms` | 公開唯讀 | 列出緩考、成績覆核、休退學、在學證明等官方表格連結 |

### TronClass 學習空間（22 個）

> 此組工具均需本機 TronClass 登入。對學校端全部為唯讀操作；`get_course_file_download_link` 僅在本機建立短時下載憑證，不修改學校資料。

| 工具名稱 | 功能 |
| :--- | :--- |
| `list_semesters` | 取得帳號關聯的全部學期 |
| `list_courses` | 查詢進行中、已結課或全部課程，可按學期篩選 |
| `get_course_detail` | 取得課程元數據、開結課時間與教學大綱 |
| `list_course_instructors` | 查詢授課教師（自動脫敏手機等 PII） |
| `list_course_discussions` | 列出討論區話題版塊 |
| `list_discussion_topics` | 列出指定討論區版塊的帖子摘要，支援分頁與關鍵字篩選（內容轉純文字並脫敏） |
| `get_discussion_topic` | 讀取指定討論主題、回覆與留言（內容轉純文字並脫敏） |
| `list_course_classrooms` | 列出線下課堂安排 |
| `get_course_modules` | 取得章節模組與教材結構 |
| `list_course_materials` | 取得教學活動與學習教材明細 |
| `list_course_files` | 定位課程附件：章節／活動、`course_url`、`upload_id`、大小與 `allow_download` |
| `get_course_file_download_link` | 校驗課程歸屬與 `allow_download` 後，簽發 120 秒一次性下載連結 |
| `list_todos` | 匯總跨課程待辦與作業截止時間 |
| `list_course_assignments` | 取得指定課程作業列表（分頁） |
| `get_assignment_detail` | 取得作業要求、附件與個人提交狀態 |
| `list_announcements` | 讀取全校（`course_id=0`）或單門課程公告 |
| `list_notifications` | 讀取 TronClass 系統提醒與通知 |
| `list_active_rollcalls` | **只讀**查詢目前進行中的點名／雷達簽到狀態，不執行簽到；僅回傳課程、狀態、開始時間等白名單欄位 |
| `get_course_attendance` | **只讀**查詢單門課程原生出席率、計入／未計入點名次數、缺勤與折算規則，以及每節出席狀態（只回傳白名單欄位，不暴露內部帳號 ID） |
| `get_course_learning_analytics` | 查詢指定課程的學習分析摘要（學習進度、班級平均、作業／教材／點名等指標，已脫敏） |
| `list_course_grades` | 讀取單門課程的測驗／平時成績紀錄 |
| `list_course_exams` | 讀取單門課程的考試安排 |

> **出席率欄位說明：** `attendance_rate`／`attendance_rate_display` 才是 TronClass 原生出席率；`score_summary.grade_weight_percentage` 是出席佔課程總成績的比重（例如 15%／20%），不是出席率。未計入 (`scored=false`) 的點名只會列在 `records` 中，不影響出席率。MCP 的分母、缺勤與折算公式與 TronClass 原生頁面一致；若課程尚未有計入紀錄但 `rollcall_count > 0`，會按原生公式顯示 100.0% 並在 `calculation_note` 說明。

### URP 教務與校園應用（21 個）

> 此組工具需要登入；除 `list_campus_apps` 使用 TronClass 會話外，URP 工具另需 `urp.cityu.edu.mo` 會話。建議先以 `login-browser` 完成 SSO 預熱。除 `book_seminar_room` 會提交研討室借用申請外，其餘均為唯讀；教學評價與其他服務申請只提供查詢，不代填或代為提交。

| 工具名稱 | 功能 |
| :--- | :--- |
| `list_campus_apps` | 取得應用中心（`:8082`）已脫敏的校園系統入口 |
| `get_my_timetable` | 讀取真實課表；預設本週，可用 `start_date`／`end_date` 只抓月份重疊週，整學期用 `scope="semester"` 搭配分頁 |
| `get_academic_records` | 讀取分學期成績、學分、待評定數與官方／計算 GPA（已脫敏） |
| `get_course_selection_list` | 讀取本學期選課清單、學分、教師與教室（已脫敏） |
| `get_course_selection_announcement` | 查詢目前選課階段、時間、公告與可選對象（只讀，不提交選課） |
| `search_teacher_tutoring` | 查詢任課教師或全校教師 Office Hours（回傳內容會脫敏） |
| `get_study_map` | 讀取培養方案修讀進度與課程結構 |
| `get_tuition_bills` | **唯讀**查看學費帳單與已上傳繳費憑證狀態，不提交表單、不上傳檔案 |
| `get_student_status` | 讀取學籍註冊紀錄、在學／學籍狀態與網上成績單可下載狀態（不返回聯絡資料等敏感欄位） |
| `get_thesis_plan` | 讀取 URP 論文計劃清單（無計劃時回傳目前暫無計畫） |
| `list_thesis_categories` | 列出論文庫可用學院與學科分類及論文數量 |
| `search_thesis_base` | 以 `faculty`／`subject` 瀏覽論文庫，或以 `query` 嘗試關鍵字查詢並分頁回傳結果 |
| `get_thesis_detail` | 讀取指定論文題目、作者、指導教授、摘要與電子全文狀態 |
| `get_graduation_documents` | 查詢畢業文件下載資格與可下載文件類型（如畢業成績單、電子畢業證書） |
| `get_graduation_document_download_link` | 僅在符合資格且用戶明確要求時，為指定畢業文件取得 URP 短時下載連結 |
| `get_teaching_evaluations` | 查詢目前可填寫的教學評價問卷（只讀，不代填答案；歷史問卷端點不可用時會如實標示） |
| `get_seminar_room_availability` | **唯讀**查詢指定校區（`taipa` 氹仔／`golden_dragon` 金龍）研討室的開放時間、可預約日期範圍、各房間容量、繁忙與空閒時段；提供 `start_time`/`end_time` 時回傳該時段可用房間 |
| `book_seminar_room` | **寫入操作**：提交 URP 服務申請中的研討室借用表單（氹仔模板 4145／金龍模板 4089）；僅在用戶明確要求時呼叫，提交前核對即時可用狀態，不自動重試，提交後仍需學校審批 |
| `list_service_application_templates` | 列出 URP 服務申請的表單範本（名稱、說明與 `template_id`） |
| `get_service_application_template` | 檢視指定服務申請表單的欄位定義、必填項與選項（不返回申請人個資） |
| `list_my_service_applications` | 列出已提交的服務申請與審批狀態（不返回姓名與學號） |

> **研討室預約說明：** 開放時段、可預約日期範圍、最短／最長租借時間（目前為 30–180 分鐘）與單日限租一次規則均直接讀取 URP 頁面設定；目前可預約範圍通常為即日起 7 天內，實際以工具回傳的 `booking_window` 為準。`book_seminar_room` 只負責提交申請，不代表已獲批准；結果請到 URP「我發起的申請」查看。
>
> **論文庫與畢業文件說明：** 論文庫的學院／學科瀏覽已於真實站點驗證；URP 的關鍵字查詢端點可能回傳系統錯誤，遇到時請改用 `faculty`／`subject` 瀏覽。畢業文件下載連結只會在 URP 判定符合資格時簽發，且連結含短時憑證，請勿分享或長期保存。

### 本地 `.ics` 日曆匯出（3 個）

> 此三個工具是全部工具中唯一允許使用者指定輸出路徑並寫檔者。僅允許寫入系統下載目錄或 `CITYU_TRONCLASS_MCP_EXPORT_DIR` 之下，副檔名必須為 `.ics`；`overwrite=False` 為預設值。

| 工具名稱 | 權限／前提 | 功能 |
| :--- | :--- | :--- |
| `export_my_timetable_to_ics` | 需登入；本地寫檔 | 抓取整學期 URP 真實課表，合併相鄰課節、跳過「停課」、保留補課標題，生成 RFC 5545 `.ics` |
| `export_todos_to_ics` | 需登入；本地寫檔 | 將 TronClass 有截止時間的待辦作業生成 DDL 提醒 `.ics` |
| `export_timetable_to_ics` | 免登入；本地寫檔 | 把結構化重複課程時段展開成整學期事件，可手動排除日期 |

**`.ics` 工具的寫檔細節：**

- `output_path=""` 時不寫檔，直接把 `ics_content` 回傳給 Agent。
- 有 `output_path` 時，檔案必須以 `.ics` 結尾；相對路徑會解析到系統下載目錄之下；越界路徑、檔案系統根目錄、非 `.ics`、既有目錄都會被拒絕。
- 目標檔案已存在且 `overwrite=false` 時回傳 `file_exists`，不會覆蓋。
- 成功寫檔後預設回傳 `ics_content_omitted: true`；如需完整內容，顯式傳 `include_content=true`。
- 預設導出時區為 `Asia/Macau`，含 `VTIMEZONE` 和穩定 UID。

---

> **限速與重試說明：** 預設 TronClass 與 URP 各自 120 RPM（每次請求至少間隔 0.5 秒）；可用 `CITYU_TRONCLASS_MCP_RPM`、`CITYU_TRONCLASS_MCP_URP_RPM` 設定 1–600。連續 3 次收到 HTTP 429／403 會在該主機熔斷 60 秒，狀態可在 `status` 或 `get_capabilities` 的 `circuit_breakers` 查看；URP 的唯讀 GET／POST 會進行 429／5xx 退避重試，但 `book_seminar_room` 與 `renew_library_loans` 的最終提交**不重試**，避免重複建立借用申請或重複續借；若提交途中連線中斷，請先檢查 URP「我發起的申請」或重新查詢目前借閱清單再決定是否重試。URP 會先使用已保存的 `tcidentity.cityu.edu.mo` Cookie 完成 CAS 跳轉，僅於實際被導向 Microsoft 登入頁時才要求重新執行 `login-browser`。

<a id="faq"></a>

## 常見問題（FAQ）

**1. 為何直接輸入學號密碼會顯示「帳號被禁用」？**

澳門城市大學的校園帳號已由 Microsoft Entra ID 與 Authenticator 接管，傳統 Keycloak 帳號密碼登入已非主要方式。請使用頁面的「統一身份認證登入」，或直接執行：

```bash
cityu-tronclass-mcp login-browser
```

**2. 長效登入可維持多久？是否仍需重新登入？**

在校方會話有效期間，MCP 會持續使用加密保存的 Cookie，並自動寫回校方輪換後的新 Cookie。專用 `browser-profile` 會保存 Microsoft／CityU SSO，因此學校會話過期後再次執行 `login-browser` 時，通常可減少重複驗證。需注意 `browser-profile` 內含 Microsoft SSO 會話，僅依賴系統帳號權限與瀏覽器自身保護，不像 `session.enc` 經 Fernet／Keyring 加密，保護強度較低；共用電腦請使用 `--ephemeral` 或 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。

若校方撤銷會話、變更安全策略、要求重新完成 MFA，或 Microsoft SSO 本身過期，仍需重新驗證。此為學校安全策略，本專案不會繞過。MCP 不會在背景開啟登入視窗，也不會保存密碼。

**3. 密碼、Cookie 與學務資料如何保護？**

- 密碼不保存；Cookie 經 Fernet 加密後存於本機，金鑰優先儲存於 OS Keyring；`login-browser` 的持久化 `browser-profile` 僅允許目前系統使用者讀取，但**其內含 Microsoft SSO 會話、未經 Fernet／Keyring 加密，保護強度低於 `session.enc`**；`logout` 會刪除該配置。
- MCP 工具不接受亦不回傳 Cookie、密碼或 Session Token；工作 Agent 僅取得單一課件的短時一次性下載 URL。
- **工具回傳的課表、成績、作業、學費帳單等內容會傳送至所選的 AI 客戶端與模型服務商**，因此請僅連接可信任的模型服務。
- 完整資料流與威脅模型請見 [SECURITY.md](SECURITY.md)。

**4. 課件下載連結失敗的常見原因**

常見原因如下：

1. 連結已超過 **120 秒**或已使用過一次；請重新呼叫 `get_course_file_download_link`。
2. 教師已把 `allow_download` 設為 `false`；MCP 在簽發與實際領取時都會檢查，禁止下載的附件不會繞過。
3. 檔案超過 **25 MB** 上限。
4. Streamable HTTP 部署沒設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL`，或設成遠端 Agent 無法連線的 `127.0.0.1` 地址。

此外，Agent 必須以 `GET` 存取 `download_url`，且不需要學校 Cookie 或主 MCP Bearer Token。

**5. 為何 MCP 不再直接解析 PDF／PPT／Word 課件？**

為避免大型文件內容佔用 MCP 上下文並降低文件解析風險，MCP 現在僅負責定位課件與簽發一次性下載連結；工作 Agent 下載後可使用自身的文件工具處理。CLI 的 `read-file --course-id ...` 仍保留作本機除錯與文字提取，並具 ZIP 解壓大小、PDF／PPT 頁數與字元上限。

**6. 如何將匯出的 `.ics` 匯入 Apple 日曆、Google 日曆或 Outlook？**

- **macOS／iPhone**：雙擊或透過 AirDrop 打開 `.ics`，選擇加入新日曆。
- **Google Calendar**：左側「其他日曆 +」→「匯入」→ 選擇 `.ics` 並指定目標日曆。
- **Outlook**：日曆視圖 →「添加日曆」→「從檔案上傳」。

**7. 遠端 HTTP 啟動被拒絕時如何處理？**

預設安全策略不允許非本機位址直接開啟明文服務。請確認同時符合：

1. 設定至少 16 字元的高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`；
2. 加上 `--allow-remote`；
3. 使用 `--ssl-certfile`／`--ssl-keyfile`，或在已確認 HTTPS 的反向代理後加上 `--trust-proxy`；
4. 僅於明確接受明文風險時使用 `--insecure-http`。

**8. 支援的 MCP 客戶端**

任何支援 stdio 或 Streamable HTTP 的 MCP 客戶端均可使用。`connect` 子命令內建 `claude-desktop`、`cursor`、`codex`、`cherry-studio`、`generic` 配置生成。搭配既有的專案級 `skills/cityu-tronclass/SKILL.md`，可讓 Agent 更穩定地遵循課程、課表與課件下載流程。

**9. TronClass 顯示的百分比是不是出席率？**

不一定。`get_course_attendance` 會分開回傳：`attendance_rate` 是出席率；`score_summary.grade_weight_percentage` 是該出席項目佔課程總成績的比重（例如 15%／20%）。部分課程尚未有計入點名但 `rollcall_count > 0` 時，TronClass 原生公式會顯示 100.0%，MCP 保持一致並附上 `calculation_note`。

**10. 透過 Agent 預約研討室後是否已批准？**

不是。MCP 只在你明確指定校區、日期、時間與房間後，代為向 URP 服務申請提交借用表單；仍需圖書館審批。若提交途中網絡中斷，系統不會自動重試，以免重複建立申請；請先到 URP「我發起的申請」檢查。

**11. 為什麼圖書館個人帳戶工具提示尚未登入？**

圖書館 Primo VE 個人帳戶與 TronClass／URP 使用不同的會話 Cookie。請先在本機執行 `cityu-tronclass-mcp login-library` 完成圖書館登入；MCP 只會保存加密後的 Primo／CAS Cookie，不會接收或返回密碼。`renew_library_loans` 屬於寫入操作，只會在你明確指定要續借的項目或全部可續借項目時執行，且提交不自動重試。

---

## 開發、測試與授權

參與開發或二次開發時，請安裝開發依賴並執行：

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
python scripts/build_release.py --verify-checksums --verify-install
```

相關文件：

- [SECURITY.md](SECURITY.md) — 憑據儲存、PII 脫敏、下載邊界與遠端 HTTP 安全模型
- [CONTRIBUTING.md](CONTRIBUTING.md) — 代碼規範、探針脫敏要求與貢獻流程
- [CHANGELOG.md](CHANGELOG.md) — 版本變更紀錄
- [skills/cityu-tronclass/SKILL.md](skills/cityu-tronclass/SKILL.md) — 給 AI Agent 的教務作業與課件下載工作流

> **免責聲明**：本專案為個人開源學習與效率工具，與澳門城市大學官方（City University of Macau）及 TronClass 廠商無隸屬關係。請僅用於個人合法學習與日程整理，遵守學校使用規範，不得繞過下載權限或高頻請求校園伺服器。

本專案採用 [MIT License](LICENSE) 開源。
