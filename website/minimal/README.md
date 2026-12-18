# CityU-Tronclass-MCP 网站提案 · Minimal

收敛后的单版首页 Demo。直接打开 `index.html` 即可预览，无需构建或启动服务。

## 参考方向

- [Replay](https://replay.ai/)：克制的衬线标题、低饱和产品示意与大量留白。
- [Notara](https://notara.ai/)：一句直白主张、一个主要 CTA、一个可信的产品主视觉。
- [Mistral](https://mistral.ai/)：近白底、清晰层级、很少的高饱和强调。
- [Aonnoy Sengupta](https://aonnoysengupta.com/)：编辑式排版与局部暖橙点缀。
- [AutoRouter / Auto](https://autorouter.com/)：深色区域的安静对比与简化信息层级。
- [Griffin](https://griffin.com/)：深色安全说明段、衬线标题与细分隔线。

## 这一版只保留

1. 首屏：`CityU 的校園資料，直接問你的 Agent。`
2. Claude 网页版界面示意：左侧 Recent 对话可切换課表 / DDL / 課件，右侧显示真实 Claude 风格的对话、表格与 MCP 工具调用；非官方截图。
3. 三类日常场景。
4. 三步工作流。
5. 一段深色本机安全说明。
6. 极简版本条、安装 Prompt、4 个折叠 FAQ 与页脚。

全页约 4.4 个桌面视口。去掉了上一版的英文微标签、编号墙、印章、巨型字、红黑海报、荧光绿终端与装饰性动画。

## 事实基准

- v0.6.2，MIT License，Python 3.11+，38 个 MCP 工具。
- 5 个校园来源：TronClass、URP、图书馆 Primo VE、教务处、官方校历。
- 校方端只读；Fernet 加密本机会话，金钥优先存 OS Keyring。
- 课件下载为 120 秒、一次性、单文件 URL，领用时重新检查 `allow_download`。
- `.ics` 仅写入 Downloads 或 `CITYU_TRONCLASS_MCP_EXPORT_DIR`。
- 非澳门城市大学官方服务；查询结果仍会进入使用者选择的 AI 服务商。

## 文件

- `index.html`：完整单页 Demo。
- `assets/minimal.js`：示例切换、复制 Prompt、轻量入场动画。
- `assets/fonts/`：Inter、Instrument Serif（本地字体；中文使用系统 Noto 字体回退）。
- `assets/previews/desktop.png`：首屏预览。
