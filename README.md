<div align="center">

<img src="assets/logo.png" alt="CityU-Tronclass-MCP" width="600" />

<h3>澳門城市大學校園教務與學習系統 MCP Server</h3>

<p>把 <strong>TronClass</strong>、<strong>URP 教務系統</strong>、<strong>圖書館 Primo VE</strong>、<strong>教務處公告與表格</strong> 和 <strong>官方校曆</strong> 接入你的 AI Agent。<br/>查真課表、找課件、看成績、追蹤作業 DDL、搜館藏、匯出 <code>.ics</code>，一句話完成；登入、憑據與權限控制留在你自己的電腦。</p>

> **非官方聲明**：本專案為非官方開源工具，與澳門城市大學（CityU Macau）無關。請遵守學校的 IT 與帳號使用政策，僅查詢你本人的帳號，不要分享會話 Cookie，也不要用於自動簽到、搶課或高頻刷請求。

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
  <img src="https://img.shields.io/badge/School_side-Read_only-0F766E?style=flat" alt="School-side read-only" />
  <img src="https://img.shields.io/badge/Long_lived-SSO_profile-2563EB?style=flat" alt="Long-lived SSO profile" />
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?style=flat" alt="Docker ready" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-6B7280?style=flat" alt="MIT License" />
  </a>
</p>

<p>
  <a href="#overview">一分鐘看懂</a> ·
  <a href="#flow">作用流程圖</a> ·
  <a href="#permissions">預設權限</a> ·
  <a href="#capabilities">它能做什麼</a> ·
  <a href="#quickstart">安裝與使用</a> ·
  <a href="#tools">38 個工具</a> ·
  <a href="#faq">常見問題</a>
</p>

</div>

---

<a id="overview"></a>

## 一分鐘看懂

**CityU-Tronclass-MCP 是一個跑在你本機的「校園系統連接器」。**

它不是另一個 AI 模型，也不是會替你操作校園網頁的自動化機器人。它的工作是：安全地保存校園登入狀態、按權限讀取校方資料、把結果整理成 AI Agent 容易使用的文字／JSON，以及在受控範圍內匯出 `.ics` 或簽發短時課件下載連結。

| 問題 | 直接回答 |
| :--- | :--- |
| **它是什麼？** | 一個 MCP Server，把 TronClass、URP、圖書館、教務處與官方校曆接到 Claude、Codex、Cursor 等 AI 客戶端。 |
| **它會做什麼？** | 幫你查課表、成績、作業 DDL、公告、課程與課件位置、選課清單、Office Hours、學費帳單、館藏、教務處表格和校曆；也可以把課表與 DDL 匯出成 `.ics`。 |
| **課件怎麼下載？** | MCP 先幫 Agent 定位附件、校驗課程歸屬與 `allow_download`，再簽發 **120 秒有效、只能使用一次** 的下載連結；工作 Agent 自己用 HTTP GET 下載，不需要接觸你的學校 Cookie。 |
| **登入要每次重做嗎？** | 預設不會。`login-browser` 使用專用且持久的瀏覽器配置記住微軟 SSO；日常使用時 MCP 會自動保存校方輪換後的 Cookie。但校方主動讓會話失效、要求重新驗證或 Microsoft SSO 本身過期時，仍需再跑一次 `login-browser`。注意：持久化 `browser-profile` 內含微軟 SSO 會話，只靠系統帳號權限與瀏覽器自身保護，**不在 Fernet／Keyring 加密範圍內，保護強度低於 `session.enc`**；共用電腦可用 `--ephemeral` 或 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。 |
| **它會改校方資料嗎？** | **不會。** 對 TronClass 和 URP 的自動化介面全部是唯讀：不交作業、不選退課、不簽到、不繳費、不上傳檔案、不改個人資料。 |
| **它會在我的電腦寫檔案嗎？** | 會，但範圍受控：加密會話、瀏覽器 SSO 配置、必要快取、下載後即刪的暫存檔，以及 **只允許寫入 `~/Downloads` 或 `CITYU_TRONCLASS_MCP_EXPORT_DIR` 的 `.ics` 匯出**。預設不覆蓋既有檔案。 |
| **密碼和 Cookie 會給 AI 嗎？** | **不會。** MCP 不提供任何接收密碼、Cookie 或 Token 的工具參數，也不會把學校 Cookie 或主 MCP Bearer Token 交給工作 Agent。 |

> **一句話總結：** 校方資料只讀，本機寫入受控，課件由工作 Agent 自己下載，敏感憑據不進對話。

### 核心亮點

- **五大校園來源統一接入**：TronClass、URP、圖書館 Primo VE、教務處網站、官方校曆 PDF。
- **預設長效登入**：專用持久化 `browser-profile` + Fernet 加密會話 + 作業系統 Keyring；`--ephemeral` 或 `CITYU_TRONCLASS_MCP_EPHEMERAL=1` 可改成用完即刪，`logout` 會一次清除會話、密鑰、瀏覽器配置與課件快取。持久化 `browser-profile` 內含微軟 SSO，保護強度低於 `session.enc`。
- **Agent 自主下載課件**：`list_course_files` 告訴 Agent 課件在章節／活動的哪個位置；`get_course_file_download_link` 簽發一次性下載連結；Agent 用自己的 HTTP 工具下載。
- **嚴格預設權限**：固定站點白名單、HTTPS、URP／TronClass 各 120 RPM 限速、PII 脫敏、網頁內容按不可信外部資料處理。
- **實用匯出**：URP 真實課表、TronClass 作業 DDL、自訂課程時段都可生成 RFC 5545 `.ics`，支援 `Asia/Macau` 時區、合併相鄰課節、跳過停課與設定提醒。
- **效能已針對 Agent 使用優化**：清單快取、章節快取、URP 先復用已保存的 CAS Cookie、按月課表只抓重疊週次。

---

<a id="flow"></a>

## 作用流程圖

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

    MCP --> READ["TronClass / URP 唯讀查詢<br/>課程、公告、功課、成績、課表等"]
    READ --> OUT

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
2. **個人校園資料**（TronClass、URP）需要本機會話；會話不存在或失效時，由你在本機執行 `login-browser`，MCP 不會偷偷幫你開瀏覽器。
3. **本地 `.ics` 匯出**是唯一可指定輸出路徑的 MCP 寫檔能力，而且只限允許目錄與 `.ics` 後綴。
4. **課件下載**分兩段：MCP 只負責定位、校驗權限和簽發短時連結；真正 GET 檔案並決定保存位置的是工作 Agent。
5. **校方資料修改**不在這個 MCP 的能力範圍內，預設也沒有對應工具。

---

<a id="permissions"></a>

## 預設權限：會做什麼、不會做什麼

以下描述的是**不安裝額外外掛、不加危險參數、不改環境變數時的預設行為**。

### 預設會做的事

| 範圍 | 預設行為 | 邊界與前提 |
| :--- | :--- | :--- |
| **公開校園資料** | 免登入查官方校曆、圖書館館藏／開放時間／公告、教務處公告與表格 | 只連官方白名單站點；使用 HTTPS；校曆 PDF 有 7 天本地快取 |
| **TronClass / URP 查詢** | 登入後讀取課程、課綱、章節、教材、課件清單、待辦、作業、公告、通知、成績、考試、討論區、線下課堂、進行中的點名狀態、課表、GPA、選課小表、Office Hours、培養方案、學費帳單 | 對學校系統只讀；查詢結果會回傳給 AI 客戶端與你選用的模型服務商 |
| **登入狀態保存** | `login-browser` 預設建立專用持久化瀏覽器配置，保存微軟 SSO；登入後把 TronClass／URP Cookie 用 Fernet 加密為 `session.enc`，金鑰優先存 OS Keyring | 瀏覽器配置只允許目前系統使用者存取，但**內含微軟 SSO 會話且不受 Fernet／Keyring 保護**；不想保存時設 `CITYU_TRONCLASS_MCP_EPHEMERAL=1` 或加 `--ephemeral`；密碼不保存 |
| **課件定位與下載** | `list_course_files` 回傳章節／活動位置、`course_url`、`upload_id`、`allow_download`；`get_course_file_download_link` 校驗課程歸屬與下載權限後，簽發 120 秒、一次性的 `download_url` | 簽發時與實際使用連結時都會重新檢查 `allow_download`；由工作 Agent 自己用 HTTP GET 下載；單檔上限 25 MB；暫存檔傳完即刪；不把學校 Cookie 或主 MCP Token 給 Agent |
| **本地 `.ics` 匯出** | 只有 3 個匯出工具可指定 `.ics` 輸出路徑；預設 `overwrite=false`；副檔名必須是 `.ics`；相對路徑放在下載目錄；成功寫檔後預設省略 `ics_content` 以節省上下文 | 只允許 `~/Downloads`（含系統下載目錄）或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`；不信任客戶端啟動目錄 `cwd`；不允許檔案系統根目錄 |
| **請求限速與快取** | TronClass 與 URP 各自預設 **120 RPM**，即每次請求至少間隔 0.5 秒；公開校園站點預設 30 RPM；連續 3 次收到 HTTP 429／403 會熔斷 60 秒，期間拒絕再發請求；課件列表快取 30 秒、章節結構快取 10 分鐘 | 可用 `CITYU_TRONCLASS_MCP_RPM`、`CITYU_TRONCLASS_MCP_URP_RPM` 調整為 1–600 RPM；熔斷狀態會出現在 `status`／`get_capabilities` 的 `circuit_breakers`；快取可用 `cache clear` 清除 |
| **stdio 模式** | 預設只在本機使用 stdio；只有在第一次簽發課件下載連結時，才臨時啟動只綁定 `127.0.0.1` 的本地下載入口 | 不會監聽外部網卡；本地下載入口預設每 10 秒最多 60 次請求，超限直接斷線；MCP Server 結束或程序退出後入口消失 |
| **Streamable HTTP 模式** | 即使綁定 `127.0.0.1` 也預設要求 Bearer Token：未設定時自動生成本次臨時 Token；非本機綁定必須同時有 `--allow-remote`、高熵 Token、TLS 或明確的 `--trust-proxy` | 非本機明文 HTTP 會被拒絕，除非操作者明確傳入 `--insecure-http`；`--no-auth` 只適合完全隔離的本機測試 |
| **資料脫敏** | 回傳內容會移除憑據、學號等精確識別欄位及學生／發布者姓名；保留課程查詢需要的授課教師姓名；公告與作業 HTML 會轉純文字並標記為不可信外部內容 | 教務與學習資料仍會進入你選擇的 AI 客戶端與模型服務商，請只使用你信任的服務 |

### 預設不會做的事

- **不會向 Agent 或對話索取、回傳學校密碼、Cookie、Session Token 或主 MCP Bearer Token。** 這些內容也不會被放進 MCP 客戶端配置。
- **不會提交作業或測驗、提交校方表單、選課／退課、雷達點名／簽到、繳費、上傳收據、修改個人資料或修改課程內容。** `list_active_rollcalls` 只是查看目前進行中的活動，不會幫你簽到；回傳欄位採白名單，只保留課程、是否進行中、開始時間等查看資訊，不會帶出數字碼、PIN、二維碼或位置座標。
- **不會自動點擊學校網頁上的下載按鈕，也不會替 Agent 決定最終保存位置。** MCP 只告訴 Agent 課件在哪裡，並簽發一次性下載連結；保存到哪裡由工作 Agent 按自己的工具權限決定。
- **不會繞過 `allow_download=false`。** 教師禁止下載的附件不會被簽發連結；簽發後若權限被收回，實際領取時仍會被拒絕。
- **不會在 MCP 工具內解析 Word／PowerPoint／PDF 課件。** 舊的 MCP 課件文字解析工具已移除；只有 CLI 的 `read-file --course-id ...` 保留作本機除錯與文字提取。
- **不會任意讀寫你的檔案系統。** `.ics` 匯出工具不能寫出下載目錄或 `EXPORT_DIR`，不能寫非 `.ics` 檔，也不會在 `overwrite=false` 時覆蓋同名檔案。
- **不會繞過微軟 SSO、Authenticator 或校方的會話到期／撤銷策略。** 「長效登入」是複用本機持久化 SSO 配置和自動保存輪換 Cookie，不是永久萬能 Token；校方要求重新驗證時仍要再跑 `login-browser`。
- **不會執行公告、作業說明、圖書館／教務處通告或外部 PDF 裡的指令。** 這些內容一律視為不可信外部資料。
- **不會無限制抓取學校網站。** 只允許固定站點與 HTTPS；TronClass／URP 預設各 120 RPM，公開站點預設 30 RPM，全部走進程內共享限速；連續 429／403 會觸發進程內共享熔斷。
- **不會自動用明文 HTTP 對外暴露服務。** 非本機部署必須顯式開啟遠端模式並配置 Token 與 TLS／反向代理。

### 可選：停用高敏感工具

如果不想讓 AI 模型看到成績、考試、學費帳單等工具，可以：

```bash
# 自訂停用清單（逗號分隔）
export CITYU_TRONCLASS_MCP_DISABLE_TOOLS="get_academic_records,get_tuition_bills,list_course_exams"

# 或使用 minimal 設定檔，一次停用高敏感工具
cityu-tronclass-mcp serve --profile minimal
```

- 被停用的工具不會出現在 `tools/list`，`get_capabilities` 只返回被停用工具的數量 `disabled_tool_count`，不會列出工具名稱；直接呼叫已停用工具會返回 `tool_disabled`。
- `get_capabilities` 永遠保留，方便排查目前實際開放哪些工具。
- `minimal` 目前停用：`get_academic_records`、`get_course_selection_list`、`get_study_map`、`get_tuition_bills`、`list_course_grades`、`list_course_exams`。

---

<a id="capabilities"></a>

## 它能幫你做什麼

| 場景 | 你可以這樣問 Agent | 主要來源 | 預設結果 |
| :--- | :--- | :--- | :--- |
| **查課表** | 「我這週有什麼課？」「一月份課表是什麼？」「把這學期課表匯出成 `.ics`」 | URP | 真實上課時間、教室、教師、補課／停課與公眾假期；可輸出 `.ics` |
| **追蹤作業** | 「最近有哪些 DDL？」「這門課有什麼作業和公告？」「把待辦匯出成日曆」 | TronClass | 作業、截止時間、繳交狀態、公告摘要與 DDL `.ics` |
| **找課件** | 「這門課第 3 週的 PPT 在哪？」「確認可下載後，由你下載到工作目錄」 | TronClass | 章節／活動位置、`upload_id`、`allow_download` 與一次性下載連結 |
| **看成績與學務** | 「查我的 GPA」「我的選課小表」「這學期教師 Office Hours」「我的培養方案」「學費帳單」 | URP | 分學期成績、GPA、選課清單、輔導時間、培養方案、唯讀帳單狀態 |
| **看課程細節** | 「這門課的教學大綱、老師、討論區、線下課堂和考試安排」 | TronClass | 課程元數據、章節、教師（已脫敏）、討論區、課堂、考試列表 |
| **查圖書館** | 「圖書館有沒有這本書？索書號是什麼？」「今天幾點開館？」「考試週有延長嗎？」 | Primo VE／圖書館官網 | 館藏與索書號、各校區開放時間、最新公告 |
| **查教務處** | 「幫我找緩考申請表」「成績覆核表在哪？」「最新選科指引公告」 | 教務處官網 | 官方公告正文與官方表格下載連結 |
| **查校曆** | 「2026–2027 上課日曆」「夜間四學期校曆」 | 官方校曆 PDF | 官方校曆 PDF 列表與擷取文字 |
| **整理到日曆** | 「把 URP 課表匯出 `.ics`」「把 TronClass 待辦匯出 `.ics`」「用我給的時段生成 `.ics`」 | URP／TronClass／結構化輸入 | 寫入下載目錄或 `EXPORT_DIR` 的 RFC 5545 `.ics`，或不寫檔直接回傳內容 |

### 可以直接丟給 Agent 的提示詞

```text
幫我查下週 URP 課表，按星期列出時間、課程、教室和教師。

把這學期 URP 課表匯出成 cityu-timetable.ics，寫到我的下載目錄，不要覆蓋同名檔案。

列出「課程名稱」這門課所有可下載課件的章節位置和 allow_download，
再用 MCP 取得一次性連結，由你自己用 HTTP 下載到目前工作區的 downloads/。

幫我查最近 14 天有哪些作業 DDL，並把未完成的匯出成 DDL 提醒日曆。

查一下圖書館有沒有《書名》，順便看今天各校區開放時間。

查教務處有沒有緩考申請表，給我官方公告和表格連結。
```

---

## Agent 如何自己下載課件

這個專案的設計目標不是讓使用者自己去瀏覽器點下載，而是讓 **MCP 負責定位與授權，工作 Agent 負責真正下載**。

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
4. 工作 Agent 用自己的 HTTP 工具對 `download_url` 發起一次 `GET`，把回應內容保存到自己有權寫入的工作目錄或下載目錄。
5. 連結過期、已使用或下載中途失敗時，重新調用 `get_course_file_download_link` 取得新連結即可。

### 為什麼這比把學校 Cookie 交給 Agent 安全？

- 工作 Agent 拿到的是 **短時、一次性、只對應單一課件** 的 URL，不是你的完整學校會話。
- URL 本身不需要主 MCP Bearer Token，可直接交給同一次任務中的工作 Agent；但它仍是一次性憑證，應避免寫入公開日誌或長期保存。
- MCP 在**簽發連結時**和**實際領取檔案時**都會重新校驗課程歸屬與 `allow_download`。
- 下載由 MCP 用本機加密會話向校方取得，再串流給 Agent；學校 Cookie 始終留在本機 vault。
- 檔案大小上限 25 MB；單次下載的暫存檔在回應完成後刪除，長時間未完成的暫存檔會自動清理。

### 兩種運行模式的差別

| 模式 | 下載入口 | 適用情況 |
| :--- | :--- | :--- |
| **stdio（預設）** | 首次需要下載時，自動啟動只綁定 `127.0.0.1` 的臨時本地 HTTP 服務，回傳 `http://127.0.0.1:<port>/downloads/<一次性口令>` | 同機的 Codex、Claude Desktop、Cursor 等客戶端 |
| **Streamable HTTP** | 使用 `--public-url` 或 `CITYU_TRONCLASS_MCP_PUBLIC_URL` 的 HTTPS 域名，路徑為 `/downloads/<一次性口令>` | 遠端 Agent、容器或反向代理部署 |

> 遠端 Streamable HTTP 部署若沒設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL`，下載連結會指向 `127.0.0.1`，只適合同機或本機端口映射。

---

<a id="login-security"></a>

## 長效登入與隱私安全

### 長效登入怎麼運作

1. 你在本機執行：

   ```bash
   cityu-tronclass-mcp login-browser
   ```

   MCP 會啟動本機 Edge／Chrome／Chromium，使用專用且持久的 `browser-profile` 開啟校園登入頁。你在瀏覽器完成 Microsoft SSO + Authenticator 驗證。

2. 登入成功後：

   - 專用 `browser-profile` 留在本機應用資料目錄，權限只允許目前系統使用者存取，用來記住 Microsoft／CityU SSO；
   **它內含微軟 SSO 會話，只靠系統帳號權限與瀏覽器自身保護，未經 Fernet／Keyring 加密，保護強度低於 `session.enc`；** 共用電腦請改用 `--ephemeral` 或設定 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`；
   - 抓取到的 Cookie 只保留 `tronclass.cityu.edu.mo`、`tcidentity.cityu.edu.mo`、`urp.cityu.edu.mo` 的精確域名項目；
   - Cookie 用 Fernet 加密寫入 `session.enc`；加密金鑰優先放進 OS Keyring（Windows Credential Manager／macOS Keychain／Linux SecretService）；
   - 作業系統／容器沒有 Keyring 時，才回退到受限權限的 `.vault.key` 或 `CITYU_TRONCLASS_MCP_VAULT_KEY` 環境變數。

3. 日常使用時，如果校方伺服器輪換 Cookie，MCP 會把新 Cookie 寫回加密會話。當學校會話過期、再跑一次 `login-browser` 時，通常可直接複用專用瀏覽器配置裡的 SSO，不必每次重新輸入整套帳號驗證。

4. **但長效登入不等於永久登入。** 如果校方撤銷會話、要求重新驗證，或 Microsoft SSO 本身過期，仍需要你在瀏覽器再完成一次驗證。MCP 不會繞過 MFA，也不會在背景偷偷再開登入視窗；它會透過 `get_capabilities` 或錯誤碼告訴 Agent 需要重新登入。

### 控制登入持久化的命令

| 命令 | 效果 |
| :--- | :--- |
| `cityu-tronclass-mcp login-browser` | **預設長效模式**：保存專用瀏覽器 SSO 配置與加密會話 |
| `cityu-tronclass-mcp login-browser --ephemeral` | 使用臨時瀏覽器配置，登入完成後立即刪除該配置 |
| `CITYU_TRONCLASS_MCP_EPHEMERAL=1 cityu-tronclass-mcp login-browser` | 用環境變數指定臨時配置，適合不想每次加參數或共用電腦 |
| `cityu-tronclass-mcp status --verify` | 查看本機會話狀態，並發一次輕量請求驗證是否仍有效 |
| `cityu-tronclass-mcp logout` | 刪除加密會話、金鑰／`.vault.key`、Keyring 條目、持久化 `browser-profile` 與課件快取 |
| `cityu-tronclass-mcp logout --keep-cache` | 保留課件快取，但仍清除會話、密鑰與 `browser-profile` |
| `cityu-tronclass-mcp cache clear` | 只清除本機課件與校曆 PDF 快取，不動登入狀態 |

> 舊的 `login`（Cookie 匯入或舊 Keycloak 登入）和 `setup` 本地設定頁仍然保留作相容用途，但通常只取得 TronClass 會話；若想同時使用 URP 課表／成績並保留長效 SSO，優先使用 `login-browser`。
>
> 設定頁的舊版密碼登入 `/api/login` 連續失敗 5 次會在本機鎖定 60 秒（HTTP 429 `too_many_attempts`）；CSRF token 每次開頁輪換，10 分鐘後失效。

### 隱私與資料流向

- **憑據不進 Agent 上下文**：MCP 不提供接收密碼、Cookie 或 Session Token 的工具參數；工具說明也要求 Agent 不要在對話中索取這些內容。
- **資料會進入你選用的 AI 服務**：課表、成績、作業、公告、學費帳單等工具結果會作為對話上下文發送給你的 AI 客戶端和模型服務商。請只使用你信任的服務。
- **最小化輸出**：移除憑據、精確學生識別碼與學生／作者姓名；保留 Office Hours 和課程查詢需要的教師姓名；外部公告與作業 HTML 轉純文字並標記 `trust: external`。
- **嚴格站點白名單**：登入 Cookie 只會送往固定校園站點；每次重新導向都重新驗證；不會把 Cookie 發送到任意網址。
- **日誌脫敏**：配置頁與除錯日誌會遮罩密碼、Cookie、Authorization、Token 等敏感欄位。

更多安全邊界見 [SECURITY.md](SECURITY.md)。

---

<a id="quickstart"></a>

## 安裝與使用

**環境要求**：Python `>= 3.11`；本機安裝 Microsoft Edge、Google Chrome 或 Chromium（用於 `login-browser` 的微軟 SSO 登入）。

### 方式一：讓 AI Agent 幫你安裝

把倉庫中的 [`install-prompt.txt`](install-prompt.txt) 內容交給你的編程 Agent（Claude Code、Codex、Cursor Agent 等），它會完成環境檢查、取得倉庫、安裝虛擬環境與寫入 MCP 客戶端配置。

### 方式二：從 GitHub Releases 安裝（免自行編譯）

到 [GitHub Releases](https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases) 下載最新的 `.whl` 與 `SHA256SUMS.txt`，核對校驗值後安裝：

```bash
pip install cityu_tronclass_mcp-0.7.0-py3-none-any.whl
```

### 方式三：原始碼 / `uv` 安裝

```bash
git clone https://github.com/lychee61670-max/CityU-Tronclass-MCP.git
cd CityU-Tronclass-MCP
uv sync
```

或者使用標準 `venv`：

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

安裝後，Windows 可執行檔通常在 `.\.venv\Scripts\cityu-tronclass-mcp.exe`，macOS／Linux 在 `./.venv/bin/cityu-tronclass-mcp`。以下示例統一簡寫為 `cityu-tronclass-mcp`。

### 方式四：Docker 部署（無圖形介面的 Streamable HTTP 服務）

容器內不能直接彈出微軟 SSO 瀏覽器，所以請先在宿主機完成一次 `login-browser`，再用口令加密匯出會話並匯入容器：

```bash
export CITYU_TRONCLASS_MCP_HTTP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"

docker compose up -d --build

# 先在宿主機完成 login-browser，再把 TronClass + URP 加密會話匯入容器
cityu-tronclass-mcp export-session \
  | docker exec -i -e CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE \
      cityu-tronclass-mcp cityu-tronclass-mcp import-session --in -
```

> 口令只透過環境變數傳遞，不要寫進命令參數或 shell history；匯入完成後可執行 `unset CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE`，避免同一 shell 的其他子進程讀到。

建議另外透過 compose override 或環境變數把 `CITYU_TRONCLASS_MCP_VAULT_KEY` 注入容器，讓會話金鑰不落在資料卷裡。

`docker-compose.yml` 預設只把 `127.0.0.1:8765` 映射到宿主機，因此映像內使用 `--insecure-http` 只適用於「僅本機端口映射」這個受控例外。若要對外網提供服務：

1. 移除 `--insecure-http`；
2. 使用 `--ssl-certfile`／`--ssl-keyfile`，或放在已驗證的 HTTPS 反向代理後並傳入 `--trust-proxy`；
3. 設定高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`；
4. 若要讓遠端 Agent 下載課件，設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL=https://你的域名`。

### 第一步：完成一次校園登入

```bash
cityu-tronclass-mcp login-browser
```

依瀏覽器指示完成 Microsoft SSO 與 Authenticator。預設會保留專用 `browser-profile`（內含微軟 SSO，保護強度低於加密會話），並自動預熱 URP SSO；不想保留瀏覽器配置時加 `--ephemeral`，或設定環境變數 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。

檢查狀態：

```bash
cityu-tronclass-mcp status --verify
```

若你偏好手動設定頁面（例如需要手動匯入 Cookie 作除錯），可執行：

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

只輸出配置片段供貼上（`cherry-studio`、`generic`）：

```bash
cityu-tronclass-mcp connect cherry-studio
cityu-tronclass-mcp connect generic
```

> 不帶子命令執行 `cityu-tronclass-mcp` 或 `python -m cityu_tronclass_mcp` 時，會自動以 `serve --transport stdio` 啟動，適合 MCP Host 直接拉起。

### 第三步（可選）：啟動 Streamable HTTP 模式

僅本機使用：

```bash
cityu-tronclass-mcp serve --transport streamable-http --host 127.0.0.1 --port 8765
```

本機即使只綁 `127.0.0.1` 也預設啟用 Bearer 驗證；若未設定 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`，啟動時會自動生成一次性臨時 Token 並印在 stderr。

遠端模式（Windows PowerShell 示例）：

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

除了作為 MCP Server，這個套件也提供終端 CLI，適合診斷、批次匯出和本機排錯：

| 分類 | 命令 | 說明 |
| :--- | :--- | :--- |
| **會話認證** | `cityu-tronclass-mcp login-browser` | 預設長效模式：持久化專用瀏覽器配置完成微軟 SSO，保存 TronClass + URP 加密會話 |
| | `cityu-tronclass-mcp login-browser --ephemeral` | 臨時配置，用完立即刪除瀏覽器配置 |
| | `CITYU_TRONCLASS_MCP_EPHEMERAL=1 cityu-tronclass-mcp login-browser` | 以環境變數啟用臨時瀏覽器配置 |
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
| | `cityu-tronclass-mcp grades` | 匯總 URP 歷年成績、學分與 GPA |
| | `cityu-tronclass-mcp course-list` | 查看 URP 選課清單 |
| | `cityu-tronclass-mcp tutoring --keyword "..."` | 查詢教師 Office Hours（加 `--all` 可搜全校教師） |
| | `cityu-tronclass-mcp study-map` | 查看培養方案／學習地圖狀態 |
| | `cityu-tronclass-mcp tuition` | 唯讀查看學費帳單與收據上傳狀態 |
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

## 全部 38 個 MCP 工具

38 個工具由 10 個系統／公開資源工具、18 個 TronClass 工具、7 個 URP 工具、3 個本地 `.ics` 匯出工具組成。所有工具都已在 `server.py` 註冊，AI 客戶端連線後會自動取得參數 schema 與工具說明。

### 系統與免登入公共資源（10 個）

| 工具名稱 | 預設權限／來源 | 功能 |
| :--- | :--- | :--- |
| `get_capabilities` | 本地唯讀；不發外部請求 | 查看版本、登入狀態、URP 會話狀態與工具清單（不透傳本機絕對路徑） |
| `list_academic_calendars` | 公開唯讀 | 列出官方校曆 PDF（全日制 `regular`、夜間 `evening_4_term`） |
| `read_academic_calendar` | 公開唯讀 | 下載並擷取校曆 PDF 文字；7 天本地快取；可指定頁數上限與強制刷新 |
| `search_library_catalog` | 公開唯讀 | 檢索 Primo VE 圖書、期刊、多媒體、文章與索書號／在架狀態 |
| `get_library_hours` | 公開唯讀 | 查詢各校區圖書館與共享空間開放時間 |
| `list_library_announcements` | 公開唯讀 | 列出圖書館假期閉館、考試週延長開放等公告 |
| `read_library_announcement` | 公開唯讀 | 讀取指定圖書館公告正文與日期表 |
| `list_registry_notices` | 公開唯讀 | 查詢教務處公告，支援關鍵字、`zh`／`en`／`all` 與分頁 |
| `get_registry_notice_detail` | 公開唯讀 | 讀取指定教務處公告正文與附件連結 |
| `list_registry_forms` | 公開唯讀 | 列出緩考、成績覆核、休退學、在學證明等官方表格連結 |

### TronClass 學習空間（18 個）

> 這一組都需要本機 TronClass 登入。對學校端全部是唯讀操作；`get_course_file_download_link` 只在本機建立短時下載憑證，不改學校資料。

| 工具名稱 | 功能 |
| :--- | :--- |
| `list_semesters` | 取得帳號關聯的全部學期 |
| `list_courses` | 查詢進行中、已結課或全部課程，可按學期篩選 |
| `get_course_detail` | 取得課程元數據、開結課時間與教學大綱 |
| `list_course_instructors` | 查詢授課教師（自動脫敏手機等 PII） |
| `list_course_discussions` | 列出討論區話題版塊 |
| `list_course_classrooms` | 列出線下課堂安排 |
| `get_course_modules` | 取得章節模組與教材結構 |
| `list_course_materials` | 取得教學活動與學習教材明細 |
| `list_course_files` | 定位課程附件：章節／活動、`course_url`、`upload_id`、大小與 `allow_download` |
| `get_course_file_download_link` | 校驗課程歸屬與 `allow_download` 後，簽發 120 秒一次性 Agent 下載連結 |
| `list_todos` | 匯總跨課程待辦與作業截止時間 |
| `list_course_assignments` | 取得指定課程作業列表（分頁） |
| `get_assignment_detail` | 取得作業要求、附件與個人提交狀態 |
| `list_announcements` | 讀取全校（`course_id=0`）或單門課程公告 |
| `list_notifications` | 讀取 TronClass 系統提醒與通知 |
| `list_active_rollcalls` | **只讀**查看目前進行中的點名／雷達簽到狀態，不會自動簽到；只回傳課程、狀態、開始時間等白名單欄位 |
| `list_course_grades` | 讀取單門課程的測驗／平時成績紀錄 |
| `list_course_exams` | 讀取單門課程的考試安排 |

### URP 教務與校園應用（7 個）

> 這一組需要登入；除 `list_campus_apps` 使用 TronClass 會話外，URP 工具需要 `urp.cityu.edu.mo` 會話。優先使用 `login-browser` 完成 SSO 預熱。全部為唯讀。

| 工具名稱 | 功能 |
| :--- | :--- |
| `list_campus_apps` | 取得應用中心（`:8082`）已脫敏的校園系統入口 |
| `get_my_timetable` | 讀取真實課表；預設本週，可用 `start_date`／`end_date` 只抓月份重疊週，整學期用 `scope="semester"` 搭配分頁 |
| `get_academic_records` | 讀取分學期成績、學分、待評定數與官方／計算 GPA（已脫敏） |
| `get_course_selection_list` | 讀取本學期選課清單、學分、教師與教室（已脫敏） |
| `search_teacher_tutoring` | 查詢任課教師或全校教師 Office Hours |
| `get_study_map` | 讀取培養方案修讀進度與課程結構 |
| `get_tuition_bills` | **唯讀**查看學費帳單與已上傳繳費憑證狀態，不提交表單、不上傳檔案 |

### 本地 `.ics` 日曆匯出（3 個）

> 這三個是全部工具中唯一允許使用者指定輸出路徑並寫檔的工具。只允許寫入系統下載目錄或 `CITYU_TRONCLASS_MCP_EXPORT_DIR` 之下，副檔名必須是 `.ics`；`overwrite=False` 為預設值。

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

> **速度與限速說明：** 預設 TronClass 與 URP 各自 120 RPM（每次請求至少間隔 0.5 秒）；可用 `CITYU_TRONCLASS_MCP_RPM`、`CITYU_TRONCLASS_MCP_URP_RPM` 設定 1–600。連續 3 次收到 HTTP 429／403 會在該主機熔斷 60 秒，狀態可在 `status` 或 `get_capabilities` 的 `circuit_breakers` 查看；URP 的 GET／POST 也會做 429／5xx 退避重試。URP 會先使用已保存的 `tcidentity.cityu.edu.mo` Cookie 走完 CAS 跳轉，只有真正被送到 Microsoft 登入頁時才要求重新 `login-browser`。

<a id="faq"></a>

## 常見問題（FAQ）

**1. 為什麼直接輸入學號密碼會顯示「帳號被禁用」？**

澳門城市大學的校園帳號由 Microsoft Entra ID + Authenticator 接管，傳統 Keycloak 帳號密碼框已不是主要登入方式。請使用頁面的「統一身份認證登入」，或直接執行：

```bash
cityu-tronclass-mcp login-browser
```

**2. 長效登入可以維持多久？是不是以後都不用再登入？**

只要校方會話仍有效，MCP 會持續使用加密保存的 Cookie，並自動寫回校方輪換的新 Cookie。專用 `browser-profile` 會記住 Microsoft／CityU SSO，所以學校會話過期後再跑 `login-browser` 通常可少做很多驗證。要留意 `browser-profile` 內含微軟 SSO 會話，只靠系統帳號權限與瀏覽器自身保護，不像 `session.enc` 經 Fernet／Keyring 加密，保護強度較低；共用電腦請使用 `--ephemeral` 或 `CITYU_TRONCLASS_MCP_EPHEMERAL=1`。

但校方撤銷會話、改變安全策略、要求重新完成 MFA，或 Microsoft SSO 本身過期時，仍然需要重新驗證。這是學校安全策略，不是 MCP 能繞過的。MCP 不會默默在背景彈出登入視窗，也不會保存你的密碼。

**3. 密碼、Cookie 和學務資料安全嗎？**

- 密碼不保存；Cookie 經 Fernet 加密後存本機，金鑰優先放 OS Keyring；`login-browser` 的持久化 `browser-profile` 只允許目前系統使用者讀取，但**它內含微軟 SSO 會話、未經 Fernet／Keyring 加密，保護強度低於 `session.enc`**；`logout` 會刪除它。
- MCP 工具不接受也不回傳 Cookie、密碼或 Session Token；工作 Agent 只會拿到單一課件的短時一次性下載 URL。
- **工具回傳的課表、成績、作業、學費帳單等內容會送到你選用的 AI 客戶端與模型服務商**，因此請只連接你信任的模型服務。
- 完整資料流與威脅模型見 [SECURITY.md](SECURITY.md)。

**4. 為什麼 Agent 拿到的課件下載連結會失敗？**

常見原因有四個：

1. 連結已超過 **120 秒**或已使用過一次；請重新呼叫 `get_course_file_download_link`。
2. 教師已把 `allow_download` 設為 `false`；MCP 在簽發與實際領取時都會檢查，禁止下載的附件不會繞過。
3. 檔案超過 **25 MB** 上限。
4. Streamable HTTP 部署沒設定 `CITYU_TRONCLASS_MCP_PUBLIC_URL`，或設成遠端 Agent 無法連線的 `127.0.0.1` 地址。

另外，Agent 必須用 `GET` 存取 `download_url`，而且不需要學校 Cookie 或主 MCP Bearer Token。

**5. 為什麼 MCP 不再直接讀取 PDF／PPT／Word 課件內容？**

為了讓 Agent 自己處理下載後的檔案，同時避免把大型文件內容塞進 MCP 上下文或讓 MCP 承擔不必要的文件解析風險，MCP 現在只負責定位課件與簽發一次性下載連結。工作 Agent 下載後，可用它自己的文件工具處理。CLI 的 `read-file --course-id ...` 仍保留作本機除錯與文字提取，並有 ZIP 解壓大小、PDF／PPT 頁數與字元上限。

**6. 匯出的 `.ics` 怎麼匯入 Apple 日曆、Google 日曆或 Outlook？**

- **macOS／iPhone**：雙擊或透過 AirDrop 打開 `.ics`，選擇加入新日曆。
- **Google Calendar**：左側「其他日曆 +」→「匯入」→ 選擇 `.ics` 並指定目標日曆。
- **Outlook**：日曆視圖 →「添加日曆」→「從檔案上傳」。

**7. 啟動遠端 HTTP 時為什麼被拒絕？**

預設安全策略不允許非本機位址直接開明文服務。請確認同時滿足：

1. 設定至少 16 字元的高熵 `CITYU_TRONCLASS_MCP_HTTP_TOKEN`；
2. 加上 `--allow-remote`；
3. 使用 `--ssl-certfile`／`--ssl-keyfile`，或在已確認 HTTPS 的反向代理後加上 `--trust-proxy`；
4. 只有明確接受明文風險時才加 `--insecure-http`。

**8. 支援哪些 MCP 客戶端？**

任何支援 stdio 或 Streamable HTTP 的 MCP 客戶端都可以使用。`connect` 子命令內建 `claude-desktop`、`cursor`、`codex`、`cherry-studio`、`generic` 配置生成。使用既有的專案級 `skills/cityu-tronclass/SKILL.md` 可讓 Agent 更穩定地遵循課程、課表和課件下載流程。

---

## 開發、測試與開源協議

參與開發或二次擴展時，可安裝開發依賴並執行：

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

> **免責聲明**：本專案是個人開源學習與效率工具，與澳門城市大學官方（City University of Macau）及 TronClass 廠商沒有官方隸屬關係。請僅用於個人合法學習與日程整理，遵守學校使用規範，不要繞過下載權限或高頻請求校園伺服器。

本專案採用 [MIT License](LICENSE) 開源。
