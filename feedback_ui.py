# Interactive Feedback MCP UI
# Developed by Fábio Ferreira (https://x.com/fabiomlferreira)
# Inspired by/related to dotcursorrules.com (https://dotcursorrules.com/)
import os
import sys
import json
import time
import psutil
import argparse
import subprocess
import threading
import hashlib
import tempfile
from typing import Optional, TypedDict

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QCheckBox, QTextEdit, QGroupBox
)
from PySide6.QtCore import Qt, Signal, QObject, QTimer, QSettings
from PySide6.QtGui import QTextCursor, QIcon, QKeyEvent, QFont, QFontDatabase, QPalette, QColor

# 草稿自动保存有效期限（秒），默认保留 24 小时内的未提交草稿
DRAFT_TTL_SECONDS = 24 * 3600

class FeedbackResult(TypedDict):
    command_logs: str
    interactive_feedback: str

class FeedbackConfig(TypedDict):
    run_command: str
    execute_automatically: bool

def set_dark_title_bar(widget: QWidget, dark_title_bar: bool) -> None:
    # Ensure we're on Windows
    if sys.platform != "win32":
        return

    from ctypes import windll, c_uint32, byref

    # Get Windows build number
    build_number = sys.getwindowsversion().build
    if build_number < 17763:  # Windows 10 1809 minimum
        return

    # Check if the widget's property already matches the setting
    dark_prop = widget.property("DarkTitleBar")
    if dark_prop is not None and dark_prop == dark_title_bar:
        return

    # Set the property (True if dark_title_bar != 0, False otherwise)
    widget.setProperty("DarkTitleBar", dark_title_bar)

    # Load dwmapi.dll and call DwmSetWindowAttribute
    dwmapi = windll.dwmapi
    hwnd = widget.winId()  # Get the window handle
    attribute = 20 if build_number >= 18985 else 19  # Use newer attribute for newer builds
    c_dark_title_bar = c_uint32(dark_title_bar)  # Convert to C-compatible uint32
    dwmapi.DwmSetWindowAttribute(hwnd, attribute, byref(c_dark_title_bar), 4)

    # HACK: Create a 1x1 pixel frameless window to force redraw
    temp_widget = QWidget(None, Qt.FramelessWindowHint)
    temp_widget.resize(1, 1)
    temp_widget.move(widget.pos())
    temp_widget.show()
    temp_widget.deleteLater()  # Safe deletion in Qt event loop

def get_dark_mode_palette(app: QApplication):
    darkPalette = app.palette()
    darkPalette.setColor(QPalette.Window, QColor(53, 53, 53))
    darkPalette.setColor(QPalette.WindowText, Qt.white)
    darkPalette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(127, 127, 127))
    darkPalette.setColor(QPalette.Base, QColor(42, 42, 42))
    darkPalette.setColor(QPalette.AlternateBase, QColor(66, 66, 66))
    darkPalette.setColor(QPalette.ToolTipBase, QColor(53, 53, 53))
    darkPalette.setColor(QPalette.ToolTipText, Qt.white)
    darkPalette.setColor(QPalette.Text, Qt.white)
    darkPalette.setColor(QPalette.Disabled, QPalette.Text, QColor(127, 127, 127))
    darkPalette.setColor(QPalette.Dark, QColor(35, 35, 35))
    darkPalette.setColor(QPalette.Shadow, QColor(20, 20, 20))
    darkPalette.setColor(QPalette.Button, QColor(53, 53, 53))
    darkPalette.setColor(QPalette.ButtonText, Qt.white)
    darkPalette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(127, 127, 127))
    darkPalette.setColor(QPalette.BrightText, Qt.red)
    darkPalette.setColor(QPalette.Link, QColor(42, 130, 218))
    darkPalette.setColor(QPalette.Highlight, QColor(42, 130, 218))
    darkPalette.setColor(QPalette.Disabled, QPalette.Highlight, QColor(80, 80, 80))
    darkPalette.setColor(QPalette.HighlightedText, Qt.white)
    darkPalette.setColor(QPalette.Disabled, QPalette.HighlightedText, QColor(127, 127, 127))
    darkPalette.setColor(QPalette.PlaceholderText, QColor(127, 127, 127))
    return darkPalette

def play_popup_sound():
    """在反馈窗口弹出并置顶激活时播放清脆提示音，提醒用户有交互反馈窗口"""
    if os.environ.get("INTERACTIVE_FEEDBACK_SOUND", "true").lower() in ("false", "0", "no"):
        return
    try:
        if sys.platform == "win32":
            import winsound
            # 播放 Windows 原生标准信息提示音（清脆友好、不刺耳）
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            return
    except Exception:
        pass
    try:
        QApplication.beep()
    except Exception:
        pass

def kill_tree(process: subprocess.Popen):
    killed: list[psutil.Process] = []
    parent = psutil.Process(process.pid)
    for proc in parent.children(recursive=True):
        try:
            proc.kill()
            killed.append(proc)
        except psutil.Error:
            pass
    try:
        parent.kill()
    except psutil.Error:
        pass
    killed.append(parent)

    # Terminate any remaining processes
    for proc in killed:
        try:
            if proc.is_running():
                proc.terminate()
        except psutil.Error:
            pass

def get_user_environment() -> dict[str, str]:
    if sys.platform != "win32":
        return os.environ.copy()

    import ctypes
    from ctypes import wintypes

    # Load required DLLs
    advapi32 = ctypes.WinDLL("advapi32")
    userenv = ctypes.WinDLL("userenv")
    kernel32 = ctypes.WinDLL("kernel32")

    # Constants
    TOKEN_QUERY = 0x0008

    # Function prototypes
    OpenProcessToken = advapi32.OpenProcessToken
    OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    OpenProcessToken.restype = wintypes.BOOL

    CreateEnvironmentBlock = userenv.CreateEnvironmentBlock
    CreateEnvironmentBlock.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.BOOL]
    CreateEnvironmentBlock.restype = wintypes.BOOL

    DestroyEnvironmentBlock = userenv.DestroyEnvironmentBlock
    DestroyEnvironmentBlock.argtypes = [wintypes.LPVOID]
    DestroyEnvironmentBlock.restype = wintypes.BOOL

    GetCurrentProcess = kernel32.GetCurrentProcess
    GetCurrentProcess.argtypes = []
    GetCurrentProcess.restype = wintypes.HANDLE

    CloseHandle = kernel32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]
    CloseHandle.restype = wintypes.BOOL

    # Get process token
    token = wintypes.HANDLE()
    if not OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise RuntimeError("Failed to open process token")

    try:
        # Create environment block
        environment = ctypes.c_void_p()
        if not CreateEnvironmentBlock(ctypes.byref(environment), token, False):
            raise RuntimeError("Failed to create environment block")

        try:
            # Convert environment block to list of strings
            result = {}
            env_ptr = ctypes.cast(environment, ctypes.POINTER(ctypes.c_wchar))
            offset = 0

            while True:
                # Get string at current offset
                current_string = ""
                while env_ptr[offset] != "\0":
                    current_string += env_ptr[offset]
                    offset += 1

                # Skip null terminator
                offset += 1

                # Break if we hit double null terminator
                if not current_string:
                    break

                equal_index = current_string.index("=")
                if equal_index == -1:
                    continue

                key = current_string[:equal_index]
                value = current_string[equal_index + 1:]
                result[key] = value

            return result

        finally:
            DestroyEnvironmentBlock(environment)

    finally:
        CloseHandle(token)

class FeedbackTextEdit(QTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.support_html = False  # 默认不支持 HTML 粘贴（只粘贴纯文本）
        self._force_mode = None    # 临时覆盖模式：'html' 或 'plain'

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key_Return and event.modifiers() == Qt.ControlModifier:
            # 找到父级 FeedbackUI 实例并调用 submit
            parent = self.parent()
            while parent and not isinstance(parent, FeedbackUI):
                parent = parent.parent()
            if parent:
                parent._submit_feedback()
        elif event.key() == Qt.Key_V and event.modifiers() == (Qt.ControlModifier | Qt.ShiftModifier):
            # Ctrl+Shift+V: 强制以相反的模式粘贴
            self._force_mode = "plain" if self.support_html else "html"
            super().paste()
            self._force_mode = None
        else:
            super().keyPressEvent(event)

    def insertFromMimeData(self, source):
        # 决定当前粘贴模式
        mode = "html" if self.support_html else "plain"
        if self._force_mode is not None:
            mode = self._force_mode

        if mode == "html":
            super().insertFromMimeData(source)
        else:
            # 以纯文本形式插入
            self.insertPlainText(source.text())

class LogSignals(QObject):
    append_log = Signal(str)

class FeedbackUI(QMainWindow):
    def __init__(self, project_directory: str, prompt: str):
        super().__init__()
        self.project_directory = project_directory
        self.prompt = prompt

        self.process: Optional[subprocess.Popen] = None
        self.log_buffer = []
        self.feedback_result = None
        self.log_signals = LogSignals()
        self.log_signals.append_log.connect(self._append_log)

        self.setWindowTitle("Interactive Feedback MCP")
        script_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path = os.path.join(script_dir, "images", "feedback.png")
        self.setWindowIcon(QIcon(icon_path))
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
        
        self.settings = QSettings("InteractiveFeedbackMCP", "InteractiveFeedbackMCP")
        
        # Load general UI settings for the main window (geometry, state)
        self.settings.beginGroup("MainWindow_General")
        geometry = self.settings.value("geometry")
        if geometry:
            self.restoreGeometry(geometry)
        else:
            self.resize(800, 600)
            screen = QApplication.primaryScreen().geometry()
            x = (screen.width() - 800) // 2
            y = (screen.height() - 600) // 2
            self.move(x, y)
        state = self.settings.value("windowState")
        if state:
            self.restoreState(state)
        self.support_html = self.settings.value("support_html", False, type=bool)
        self.settings.endGroup() # End "MainWindow_General" group
        
        # Load project-specific settings (command, auto-execute, command section visibility)
        self.project_group_name = get_project_settings_group(self.project_directory)
        self.settings.beginGroup(self.project_group_name)
        loaded_run_command = self.settings.value("run_command", "", type=str)
        loaded_execute_auto = self.settings.value("execute_automatically", False, type=bool)
        command_section_visible = self.settings.value("commandSectionVisible", False, type=bool)
        self.settings.endGroup() # End project-specific group
        
        self.config: FeedbackConfig = {
            "run_command": loaded_run_command,
            "execute_automatically": loaded_execute_auto
        }

        self._create_ui() # self.config is used here to set initial values

        # 初始化草稿防抖定时器并尝试恢复上次未提交的草稿
        self._draft_save_timer = QTimer(self)
        self._draft_save_timer.setSingleShot(True)
        self._draft_save_timer.setInterval(500)
        self._draft_save_timer.timeout.connect(self._save_draft_now)
        self._restore_draft_if_any()

        # Set command section visibility AFTER _create_ui has created relevant widgets
        self.command_group.setVisible(command_section_visible)
        if command_section_visible:
            self.toggle_command_button.setText("Hide Command Section")
        else:
            self.toggle_command_button.setText("Show Command Section")

        set_dark_title_bar(self, True)

        if self.config.get("execute_automatically", False):
            self._run_command()

    def _format_windows_path(self, path: str) -> str:
        if sys.platform == "win32":
            # Convert forward slashes to backslashes
            path = path.replace("/", "\\")
            # Capitalize drive letter if path starts with x:\
            if len(path) >= 2 and path[1] == ":" and path[0].isalpha():
                path = path[0].upper() + path[1:]
        return path

    def _create_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)

        # Toggle Command Section Button
        self.toggle_command_button = QPushButton("Show Command Section")
        self.toggle_command_button.clicked.connect(self._toggle_command_section)
        layout.addWidget(self.toggle_command_button)

        # Command section
        self.command_group = QGroupBox("Command")
        command_layout = QVBoxLayout(self.command_group)

        # Working directory label
        formatted_path = self._format_windows_path(self.project_directory)
        working_dir_label = QLabel(f"Working directory: {formatted_path}")
        command_layout.addWidget(working_dir_label)

        # Command input row
        command_input_layout = QHBoxLayout()
        self.command_entry = QLineEdit()
        self.command_entry.setText(self.config["run_command"])
        self.command_entry.returnPressed.connect(self._run_command)
        self.command_entry.textChanged.connect(self._update_config)
        self.run_button = QPushButton("&Run")
        self.run_button.clicked.connect(self._run_command)

        command_input_layout.addWidget(self.command_entry)
        command_input_layout.addWidget(self.run_button)
        command_layout.addLayout(command_input_layout)

        # Auto-execute and save config row
        auto_layout = QHBoxLayout()
        self.auto_check = QCheckBox("Execute automatically on next run")
        self.auto_check.setChecked(self.config.get("execute_automatically", False))
        self.auto_check.stateChanged.connect(self._update_config)

        save_button = QPushButton("&Save Configuration")
        save_button.clicked.connect(self._save_config)

        auto_layout.addWidget(self.auto_check)
        auto_layout.addStretch()
        auto_layout.addWidget(save_button)
        command_layout.addLayout(auto_layout)

        # Console section (now part of command_group)
        console_group = QGroupBox("Console")
        console_layout_internal = QVBoxLayout(console_group)
        console_group.setMinimumHeight(200)

        # Log text area
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        font = QFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        font.setPointSize(9)
        self.log_text.setFont(font)
        console_layout_internal.addWidget(self.log_text)

        # Clear button
        button_layout = QHBoxLayout()
        self.clear_button = QPushButton("&Clear")
        self.clear_button.clicked.connect(self.clear_logs)
        button_layout.addStretch()
        button_layout.addWidget(self.clear_button)
        console_layout_internal.addLayout(button_layout)
        
        command_layout.addWidget(console_group)

        self.command_group.setVisible(False) 
        layout.addWidget(self.command_group)

        # Feedback section with adjusted height
        self.feedback_group = QGroupBox("Feedback")
        feedback_layout = QVBoxLayout(self.feedback_group)

        # Prompt 提示区头部工具条（提示说明 + 一键复制按钮）
        prompt_header_layout = QHBoxLayout()
        prompt_title_label = QLabel("Prompt / AI 说明：")
        prompt_title_label.setStyleSheet("font-weight: bold; color: #b0b0b0;")

        self.copy_prompt_button = QPushButton("📋 复制提示内容")
        self.copy_prompt_button.setToolTip("复制 AI 提供的说明与提示内容到剪贴板")
        self.copy_prompt_button.setCursor(Qt.PointingHandCursor)
        self.copy_prompt_button.setStyleSheet(
            "QPushButton { padding: 3px 10px; font-size: 8.5pt; border-radius: 4px; background-color: #383838; color: #ffffff; border: 1px solid #505050; }"
            "QPushButton:hover { background-color: #484848; border-color: #007acc; color: #ffffff; }"
            "QPushButton:pressed { background-color: #282828; }"
        )
        self.copy_prompt_button.clicked.connect(self._copy_prompt_to_clipboard)

        prompt_header_layout.addWidget(prompt_title_label)
        prompt_header_layout.addStretch()
        prompt_header_layout.addWidget(self.copy_prompt_button)
        feedback_layout.addLayout(prompt_header_layout)

        # AI 提示内容只读文本框（支持鼠标划选、Ctrl+C、右键菜单、以及长内容优雅垂直滚动）
        self.prompt_display = QTextEdit()
        self.prompt_display.setReadOnly(True)
        self.prompt_display.setPlainText(self.prompt)
        self.prompt_display.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        prompt_font = QFont(QFontDatabase.systemFont(QFontDatabase.GeneralFont))
        prompt_font.setPointSize(9)
        self.prompt_display.setFont(prompt_font)
        self.prompt_display.setStyleSheet(
            "QTextEdit { background-color: #2b2b2b; color: #e0e0e0; border: 1px solid #3c3c3c; border-radius: 4px; padding: 4px; }"
        )
        # 计算至少展示 6 行文本的标准舒适高度（根据字体行距计算，至少约 140px，最大可自适应至 260px 支持平滑滚动）
        fm = self.prompt_display.fontMetrics()
        line_height = fm.lineSpacing()
        six_lines_height = max(140, int(line_height * 6 + 20))
        self.prompt_display.setMinimumHeight(six_lines_height)
        self.prompt_display.setMaximumHeight(260)
        feedback_layout.addWidget(self.prompt_display)

        # 草稿自动恢复提示条（默认隐藏，仅在检测到未提交草稿时显示）
        self.draft_banner = QWidget()
        self.draft_banner.setVisible(False)
        draft_banner_layout = QHBoxLayout(self.draft_banner)
        draft_banner_layout.setContentsMargins(6, 3, 6, 3)
        draft_banner_label = QLabel("💾 已自动恢复上次未提交的草稿")
        draft_banner_label.setStyleSheet("color: #d7ba7d; font-size: 8.5pt;")
        clear_draft_button = QPushButton("清空草稿")
        clear_draft_button.setCursor(Qt.PointingHandCursor)
        clear_draft_button.setStyleSheet(
            "QPushButton { padding: 2px 8px; font-size: 8pt; border-radius: 3px; background-color: #3a3a3a; color: #e0e0e0; border: 1px solid #555555; }"
            "QPushButton:hover { background-color: #4a4a4a; border-color: #d7ba7d; }"
        )
        clear_draft_button.clicked.connect(self._discard_restored_draft)
        draft_banner_layout.addWidget(draft_banner_label)
        draft_banner_layout.addStretch()
        draft_banner_layout.addWidget(clear_draft_button)
        self.draft_banner.setStyleSheet("background-color: #2f2c24; border: 1px solid #5c5033; border-radius: 4px;")

        self.feedback_text = FeedbackTextEdit()
        self.feedback_text.support_html = self.support_html
        self.feedback_text.textChanged.connect(self._on_feedback_text_changed)
        font_metrics = self.feedback_text.fontMetrics()
        row_height = font_metrics.height()
        # Calculate height for 5 lines + some padding for margins
        padding = self.feedback_text.contentsMargins().top() + self.feedback_text.contentsMargins().bottom() + 5 # 5 is extra vertical padding
        self.feedback_text.setMinimumHeight(5 * row_height + padding)

        self.feedback_text.setPlaceholderText("Enter your feedback here (Ctrl+Enter to submit)")

        # Action row with Support HTML Paste checkbox and Send Feedback button
        action_layout = QHBoxLayout()
        self.html_paste_check = QCheckBox("Support HTML Paste")
        self.html_paste_check.setChecked(self.support_html)
        self.html_paste_check.stateChanged.connect(self._on_html_paste_changed)

        submit_button = QPushButton("&Send Feedback (Ctrl+Enter)")
        submit_button.clicked.connect(self._submit_feedback)

        action_layout.addWidget(self.html_paste_check)
        action_layout.addStretch()
        action_layout.addWidget(submit_button)

        feedback_layout.addWidget(self.draft_banner)
        feedback_layout.addWidget(self.feedback_text)
        feedback_layout.addLayout(action_layout)

        # 设置 feedback_group 的合适最小高度
        self.feedback_group.setMinimumHeight(
            self.prompt_display.minimumHeight() + self.feedback_text.minimumHeight() +
            max(self.html_paste_check.sizeHint().height(), submit_button.sizeHint().height()) +
            feedback_layout.spacing() * 3 + feedback_layout.contentsMargins().top() +
            feedback_layout.contentsMargins().bottom() + 20
        )

        # Add widgets in a specific order
        layout.addWidget(self.feedback_group)

        # Credits/Contact Label
        contact_label = QLabel('Need to improve? Contact Fábio Ferreira on <a href="https://x.com/fabiomlferreira">X.com</a> or visit <a href="https://dotcursorrules.com/">dotcursorrules.com</a>')
        contact_label.setOpenExternalLinks(True)
        contact_label.setAlignment(Qt.AlignCenter)
        # Optionally, make font a bit smaller and less prominent
        # contact_label_font = contact_label.font()
        # contact_label_font.setPointSize(contact_label_font.pointSize() - 1)
        # contact_label.setFont(contact_label_font)
        contact_label.setStyleSheet("font-size: 9pt; color: #cccccc;") # Light gray for dark theme
        layout.addWidget(contact_label)

    def _toggle_command_section(self):
        is_visible = self.command_group.isVisible()
        self.command_group.setVisible(not is_visible)
        if not is_visible:
            self.toggle_command_button.setText("Hide Command Section")
        else:
            self.toggle_command_button.setText("Show Command Section")
        
        # Immediately save the visibility state for this project
        self.settings.beginGroup(self.project_group_name)
        self.settings.setValue("commandSectionVisible", self.command_group.isVisible())
        self.settings.endGroup()

        # Adjust window height only
        new_height = self.centralWidget().sizeHint().height()
        if self.command_group.isVisible() and self.command_group.layout().sizeHint().height() > 0 :
             # if command group became visible and has content, ensure enough height
             min_content_height = self.command_group.layout().sizeHint().height() + self.feedback_group.minimumHeight() + self.toggle_command_button.height() + layout().spacing() * 2
             new_height = max(new_height, min_content_height)

        current_width = self.width()
        self.resize(current_width, new_height)

    def _update_config(self):
        self.config["run_command"] = self.command_entry.text()
        self.config["execute_automatically"] = self.auto_check.isChecked()

    def _append_log(self, text: str):
        self.log_buffer.append(text)
        self.log_text.append(text.rstrip())
        cursor = self.log_text.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.log_text.setTextCursor(cursor)

    def _check_process_status(self):
        if self.process and self.process.poll() is not None:
            # Process has terminated
            exit_code = self.process.poll()
            self._append_log(f"\nProcess exited with code {exit_code}\n")
            self.run_button.setText("&Run")
            self.process = None
            self.activateWindow()
            self.feedback_text.setFocus()

    def _run_command(self):
        if self.process:
            kill_tree(self.process)
            self.process = None
            self.run_button.setText("&Run")
            return

        # Clear the log buffer but keep UI logs visible
        self.log_buffer = []

        command = self.command_entry.text()
        if not command:
            self._append_log("Please enter a command to run\n")
            return

        self._append_log(f"$ {command}\n")
        self.run_button.setText("Sto&p")

        try:
            self.process = subprocess.Popen(
                command,
                shell=True,
                cwd=self.project_directory,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=get_user_environment(),
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="ignore",
                close_fds=True,
            )

            def read_output(pipe):
                for line in iter(pipe.readline, ""):
                    self.log_signals.append_log.emit(line)

            threading.Thread(
                target=read_output,
                args=(self.process.stdout,),
                daemon=True
            ).start()

            threading.Thread(
                target=read_output,
                args=(self.process.stderr,),
                daemon=True
            ).start()

            # Start process status checking
            self.status_timer = QTimer()
            self.status_timer.timeout.connect(self._check_process_status)
            self.status_timer.start(100)  # Check every 100ms

        except Exception as e:
            self._append_log(f"Error running command: {str(e)}\n")
            self.run_button.setText("&Run")

    def _copy_prompt_to_clipboard(self):
        """将 AI 提供的说明与提示内容一键复制到剪贴板，并提供临时视觉反馈"""
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(self.prompt)
            self.copy_prompt_button.setText("✓ 已复制")
            self.copy_prompt_button.setEnabled(False)
            QTimer.singleShot(1800, self._reset_copy_prompt_button)

    def _reset_copy_prompt_button(self):
        """恢复复制按钮文字与状态"""
        self.copy_prompt_button.setText("📋 复制提示内容")
        self.copy_prompt_button.setEnabled(True)

    def _on_html_paste_changed(self, state):
        is_checked = (state == 2 or state == Qt.Checked)
        self.support_html = is_checked
        self.feedback_text.support_html = is_checked

        # 保存设置到 QSettings
        self.settings.beginGroup("MainWindow_General")
        self.settings.setValue("support_html", is_checked)
        self.settings.endGroup()

    def _get_draft_file_path(self) -> str:
        """获取当前项目专属草稿文件路径（按项目目录隔离）"""
        draft_dir = os.path.join(tempfile.gettempdir(), "interactive_feedback_drafts")
        return os.path.join(draft_dir, f"{self.project_group_name}.json")

    def _on_feedback_text_changed(self):
        """输入变化时防抖触发草稿自动保存"""
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.start()

    def _save_draft_now(self):
        """将当前未提交文本以原子方式写入本地草稿文件；若内容为空则清理草稿"""
        text = self.feedback_text.toPlainText()
        if not text.strip():
            self._clear_draft()
            return

        draft_path = self._get_draft_file_path()
        try:
            os.makedirs(os.path.dirname(draft_path), exist_ok=True)
            tmp_path = f"{draft_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump({"text": text, "updated_at": time.time()}, f, ensure_ascii=False)
            os.replace(tmp_path, draft_path)
        except OSError:
            pass

    def _clear_draft(self):
        """删除当前项目的草稿缓存文件"""
        draft_path = self._get_draft_file_path()
        if os.path.exists(draft_path):
            try:
                os.unlink(draft_path)
            except OSError:
                pass

    def _restore_draft_if_any(self):
        """启动窗口时尝试恢复有效期内未提交的草稿，防止异常关闭或重启导致内容丢失"""
        draft_path = self._get_draft_file_path()
        if not os.path.exists(draft_path):
            return

        try:
            with open(draft_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            text = data.get("text", "")
            updated_at = float(data.get("updated_at", 0))
        except Exception:
            self._clear_draft()
            return

        if not text.strip() or (time.time() - updated_at) > DRAFT_TTL_SECONDS:
            self._clear_draft()
            return

        self.feedback_text.blockSignals(True)
        self.feedback_text.setPlainText(text)
        cursor = self.feedback_text.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.feedback_text.setTextCursor(cursor)
        self.feedback_text.blockSignals(False)
        self.draft_banner.setVisible(True)

    def _discard_restored_draft(self):
        """用户手动点击清空已恢复的草稿"""
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.stop()
        self.feedback_text.clear()
        self._clear_draft()
        self.draft_banner.setVisible(False)
        self.feedback_text.setFocus()

    def _submit_feedback(self):
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.stop()
        self._clear_draft()
        self.feedback_result = FeedbackResult(
            command_logs="".join(self.log_buffer),
            interactive_feedback=self.feedback_text.toPlainText().strip(),
        )
        self.close()

    def clear_logs(self):
        self.log_buffer = []
        self.log_text.clear()

    def _save_config(self):
        # Save run_command and execute_automatically to QSettings under project group
        self.settings.beginGroup(self.project_group_name)
        self.settings.setValue("run_command", self.config["run_command"])
        self.settings.setValue("execute_automatically", self.config["execute_automatically"])
        self.settings.endGroup()
        self._append_log("Configuration saved for this project.\n")

    def closeEvent(self, event):
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.stop()
        if self.feedback_result is None:
            # 非点击提交关闭窗口时保留非空草稿，防止误关闭或异常退出丢失录入内容
            self._save_draft_now()

        # Save general UI settings for the main window (geometry, state)
        self.settings.beginGroup("MainWindow_General")
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("windowState", self.saveState())
        self.settings.endGroup()

        # Save project-specific command section visibility (this is now slightly redundant due to immediate save in toggle, but harmless)
        self.settings.beginGroup(self.project_group_name)
        self.settings.setValue("commandSectionVisible", self.command_group.isVisible())
        self.settings.endGroup()

        if self.process:
            kill_tree(self.process)
        super().closeEvent(event)

    def _ensure_on_screen(self):
        # 防止从 QSettings 恢复的窗口坐标落在所有屏幕之外（例如上次使用的副屏已断开）。
        # 一旦窗口不可见，用户就无法关闭它，会导致 MCP 调用永远挂起、无法返回。
        frame = self.frameGeometry()
        for screen in QApplication.screens():
            if screen.availableGeometry().intersects(frame):
                return
        # 没有任何屏幕能显示该窗口 → 重新居中到主屏
        area = QApplication.primaryScreen().availableGeometry()
        self.resize(min(800, area.width()), min(600, area.height()))
        self.move(
            area.x() + (area.width() - self.width()) // 2,
            area.y() + (area.height() - self.height()) // 2,
        )

    def run(self) -> FeedbackResult:
        self.show()
        # 校正屏幕外坐标，并强制把窗口提到前台，避免“看不见的窗口”导致永不返回
        self._ensure_on_screen()
        self.raise_()
        self.activateWindow()
        # 窗口弹出并激活时播放清脆提示音，提醒用户输入
        play_popup_sound()
        QApplication.instance().exec()

        if self.process:
            kill_tree(self.process)

        if not self.feedback_result:
            return FeedbackResult(command_logs="".join(self.log_buffer), interactive_feedback="")

        return self.feedback_result

def get_project_settings_group(project_dir: str) -> str:
    # Create a safe, unique group name from the project directory path
    # Using only the last component + hash of full path to keep it somewhat readable but unique
    basename = os.path.basename(os.path.normpath(project_dir))
    full_hash = hashlib.md5(project_dir.encode('utf-8')).hexdigest()[:8]
    return f"{basename}_{full_hash}"

def feedback_ui(project_directory: str, prompt: str, output_file: Optional[str] = None) -> Optional[FeedbackResult]:
    app = QApplication.instance() or QApplication()
    app.setPalette(get_dark_mode_palette(app))
    app.setStyle("Fusion")
    ui = FeedbackUI(project_directory, prompt)
    result = ui.run()

    if output_file and result:
        # Ensure the directory exists
        os.makedirs(os.path.dirname(output_file) if os.path.dirname(output_file) else ".", exist_ok=True)
        # 使用 UTF-8 编码和临时文件原子替换写入结果，避免服务端读取到半写入文件
        tmp_output = f"{output_file}.tmp"
        with open(tmp_output, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False)
        os.replace(tmp_output, output_file)
        return None

    return result

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the feedback UI")
    parser.add_argument("--project-directory", default=os.getcwd(), help="The project directory to run the command in")
    parser.add_argument("--prompt", default="I implemented the changes you requested.", help="The prompt to show to the user")
    parser.add_argument("--output-file", help="Path to save the feedback result as JSON")
    args = parser.parse_args()

    result = feedback_ui(args.project_directory, args.prompt, args.output_file)
    if result:
        print(f"\nLogs collected: \n{result['logs']}")
        print(f"\nFeedback received:\n{result['interactive_feedback']}")
    sys.exit(0)
