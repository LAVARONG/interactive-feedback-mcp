# 变更日志 (Changelog)

## [2026-12-02]
### 修复与增强
- **彻底解决保活真空期提交丢稿重弹问题（零丢稿状态机）**：
  - 在 [server.py](../server.py) 中为 `ActiveUISession` 引入后台退出监听任务与 `exit_event` / `consumed` 状态标记。即使在保活握手返回后至下一轮接力请求到达前的真空期内点击提交，新到达的调用也会自动接住并消费已写入的反馈结果，不再丢弃旧文件或重新弹出空白窗口。
  - 增加等待权互斥与并发调用防重入协调（`has_active_waiter` 与 `waiter_released_event`），消除多并发调用同时等待时互相删除临时文件或重复弹窗的隐患，并在 `finally` 中保证 `CancelledError` 场景下安全释放等待权。
  - 在等待循环结束边界补充 `asyncio.sleep(0)` 即时检查，消除临界毫秒级误判。
- **修复 `ctx.report_progress` 心跳静默失效缺陷并调整为 1 分钟自适应保活**：
  - 移除 `fastmcp 2.3.0` 的 `Context.report_progress` 不支持的 `message` 参数，使标准 MCP `notifications/progress` 进度心跳真正正常发出（单调递增上报至 `FEEDBACK_TIMEOUT`）。
  - 将 `INTERACTIVE_FEEDBACK_RELAY_TIMEOUT` 默认值从 `45` 秒调整为 `60` 秒（1 分钟），并在未显式覆盖且客户端无 `progressToken` 的 Cursor 环境下自动保留 52 秒安全裕度；同时优化保活提示文案，明确要求 AI 单次静默续接、禁止并发重复调用。
- **UI 草稿防丢失保险箱与结果原子写入**：
  - 在 [feedback_ui.py](../feedback_ui.py) 中增加按项目隔离的本地草稿自动防抖保存（500ms）与 24 小时内恢复提示条（点击 `Send Feedback` 立即清除草稿，异常中断或未提交关闭时自动保留）。
  - 输出结果文件改为显式 `utf-8` 编码并通过 `.tmp` + `os.replace` 原子写入，防止读写竞争。
- **重写自用版 README 并完成全仓脱敏检查**：
  - 更新 [README.md](../README.md)，明确本仓库为面向 Cursor 老版本 500 次/月按次套餐的自用分支（仅减少请求次数、不节省 Tokens、对新版按量计费套餐无实际作用），补充所有增强特性与环境变量说明，并清理示例中的个人与本地路径信息。
- **新增文档**：
  - 详细设计与故障根因分析见 [docs/2612/02保活防丢稿与草稿恢复机制.md](2612/02保活防丢稿与草稿恢复机制.md)。

## [2026-11-20]
### 新增与修复
- **Cursor MCP 60 秒硬超时双保险保活机制 (方案 3)**：
  - **协议层心跳**：在弹窗等待期间，每隔 5 秒（`INTERACTIVE_FEEDBACK_HEARTBEAT_INTERVAL`）通过 FastMCP `ctx.report_progress` 和 `ctx.info` 发送通知，维持 stdio 通道数据活跃。
  - **安全接力握手（Relay Pattern）**：针对 Cursor TS SDK 硬编码 60 秒超时限制，设置 45 秒安全接力等待（`INTERACTIVE_FEEDBACK_RELAY_TIMEOUT`）。若用户仍在输入，服务端先行安全握手促使 Cursor Agent 无缝再次发起工具调用以重置客户端倒计时；前台 GUI 窗口保持常驻、焦点与草稿内容完整保留，彻底根除 `Connection closed` 和 `Not connected` 错误。
- **Feedback 提示内容展示与复制体验增强 (方案 B)**：
  - **舒适展现 5~6 行**：修复原自适应逻辑对无 `\n` 纯单行长文本误判为 2 行的 Bug，根据字体行距设定最小高度约 140px（至少舒适容纳 5~6 行文字），最大限制 260px，普通长句一眼看完、无需滚动。
  - **多维复制支持**：采用只读 `QTextEdit`，支持鼠标划选、`Ctrl+C` 与系统右键菜单复制；右上角提供 **“📋 复制提示内容”** 按钮一键全量复制并带有临时状态微反馈。
- **窗口弹出系统音效提醒**：
  - 弹窗弹出置顶并激活焦点时，自动调用 Windows 原生 `winsound.MessageBeep` 播放清脆提示音，防止用户漏看反馈窗口。可通过环境变量 `INTERACTIVE_FEEDBACK_SOUND=false` 控制静音。
- **新增文档**：
  - 详细设计与使用说明详见 [docs/2611/20超时保活与交互增强.md](2611/20超时保活与交互增强.md)。

## [2026-06-13]
### 新增
- **HTML 粘贴控制特性 (方案 1 + 2)**：
  - 默认情况下，在反馈框进行内容粘贴时将自动过滤为**纯文本**。
  - 在弹窗底部的操作区中新增了一个 `Support HTML Paste` 的开关。若勾选，则粘贴时会保留 HTML 格式。
  - 此开关状态会自动通过 `QSettings` 全局持久化，下次开启时保持用户上次的选择。
  - 支持快捷键双模粘贴逻辑：当开关未勾选时，`Ctrl+Shift+V` 可用于粘贴并保留 HTML 格式；当开关已勾选时，`Ctrl+Shift+V` 可用于粘贴纯文本。
