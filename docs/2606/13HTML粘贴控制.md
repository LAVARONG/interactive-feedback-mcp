# HTML 粘贴控制 (方案 1 + 2)

为了防止在日常使用中将带有 HTML 格式（例如网页的字体样式、背景色、超链接等）的富文本误粘贴进 MCP 反馈弹窗，我们对此进行了优化。

## 功能特性

1. **默认纯文本粘贴**：
   - 默认情况下，弹窗反馈框中的粘贴（通过 `Ctrl + V` 或右键菜单）会自动过滤掉所有富文本格式，仅插入纯文本。
2. **“Support HTML Paste” 物理开关**：
   - 在弹窗底部的发送按钮左侧，新增了一个 `Support HTML Paste` 的复选框（QCheckBox）。
   - **未勾选（默认）**：普通粘贴为纯文本。
   - **已勾选**：普通粘贴保留原始 HTML 富文本格式。
3. **设置自动保存 (QSettings)**：
   - 开关的状态会自动保存在用户的全局设置中（`MainWindow_General/support_html`）。
   - 下次启动任何项目的反馈弹窗时，都会自动载入用户上次的选择，无需反复勾选。
4. **快捷键双模智能转换**：
   - 无论开关处于何种状态，用户均可通过组合快捷键 `Ctrl + Shift + V` 粘贴出与当前模式**相反**的格式：
     - 若开关**未勾选**：`Ctrl + V` 粘贴纯文本，`Ctrl + Shift + V` 粘贴 HTML。
     - 若开关**已勾选**：`Ctrl + V` 粘贴 HTML，`Ctrl + Shift + V` 粘贴纯文本。

## 技术实现逻辑

### 1. `FeedbackTextEdit` 粘贴拦截
重写 `QTextEdit` 的 `insertFromMimeData(self, source)` 和 `keyPressEvent(self, event)`：
- 当用户按下 `Ctrl + Shift + V` 时，我们通过设置私有标志 `self._force_mode` 来标记强制采用相反的行为，随后调用 `super().paste()` 触发粘贴流程。
- 在 `insertFromMimeData` 内部拦截该操作：
  - 如果最终计算结果是纯文本，则调用 `self.insertPlainText(source.text())`。
  - 如果是 HTML，则调用 `super().insertFromMimeData(source)`。
  - 完成拦截后重置 `self._force_mode`。

### 2. `FeedbackUI` 配置加载与界面呈现
- 在 `__init__` 中使用 `QSettings` 全局加载配置：
  ```python
  self.support_html = self.settings.value("support_html", False, type=bool)
  ```
- 在 `_create_ui` 中使用 `QHBoxLayout` 横向组合 `QCheckBox("Support HTML Paste")` 与原先的 `QPushButton("&Send Feedback")`。
- 连接槽函数：
  ```python
  self.html_paste_check.stateChanged.connect(self._on_html_paste_changed)
  ```
- 槽函数负责将状态同步给 `self.feedback_text.support_html` 并持久化到配置文件。
