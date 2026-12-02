# Interactive Feedback MCP
# Developed by Fábio Ferreira (https://x.com/fabiomlferreira)
# Inspired by/related to dotcursorrules.com (https://dotcursorrules.com/)
import asyncio
import os
import sys
import json
import time
import tempfile
from typing import Annotated, Dict, Optional

from fastmcp import FastMCP, Context
from pydantic import Field

# log_level="ERROR" 避免标准输出杂音影响 MCP 协议解析
mcp = FastMCP("Interactive Feedback MCP", log_level="ERROR")

# 反馈界面全局最长等待时间（秒）。默认 30 分钟，作为防止无限挂起的安全网；
# 可通过环境变量 INTERACTIVE_FEEDBACK_TIMEOUT 调整。
try:
    FEEDBACK_TIMEOUT = int(os.environ.get("INTERACTIVE_FEEDBACK_TIMEOUT", "1800"))
except ValueError:
    FEEDBACK_TIMEOUT = 1800

# 单轮保活接力等待阈值（秒）。默认 60 秒（1 分钟），可通过环境变量覆盖。
_RELAY_TIMEOUT_ENV = os.environ.get("INTERACTIVE_FEEDBACK_RELAY_TIMEOUT")
_HAS_EXPLICIT_RELAY_TIMEOUT = _RELAY_TIMEOUT_ENV is not None
try:
    RELAY_TIMEOUT = int(_RELAY_TIMEOUT_ENV) if _RELAY_TIMEOUT_ENV is not None else 60
except ValueError:
    RELAY_TIMEOUT = 60
    _HAS_EXPLICIT_RELAY_TIMEOUT = False

# 是否启用防超时安全接力机制（默认开启；若设为 false 或 RELAY_TIMEOUT <= 0 则不接力）
RELAY_ENABLED = (
    os.environ.get("INTERACTIVE_FEEDBACK_RELAY", "true").lower() in ("true", "1", "yes")
    and RELAY_TIMEOUT > 0
)

# 心跳通知发送间隔（秒），用于向客户端发送标准 MCP 进度与日志通知
try:
    HEARTBEAT_INTERVAL = max(1, int(os.environ.get("INTERACTIVE_FEEDBACK_HEARTBEAT_INTERVAL", "5")))
except ValueError:
    HEARTBEAT_INTERVAL = 5


class ActiveUISession:
    """正在运行或刚提交待消费的前台反馈窗口会话管理类，支持跨工具调用的长生命周期零丢稿接力"""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        output_file: str,
        stderr_task: asyncio.Task[bytes],
        start_time: float,
    ):
        self.process = process
        self.output_file = output_file
        self.stderr_task = stderr_task
        self.start_time = start_time
        # 子进程退出事件：只要反馈窗口退出，后台监听任务会立即置位，消除轮询真空期盲区
        self.exit_event = asyncio.Event()
        self.watch_task = asyncio.create_task(self._watch_exit())
        # 当前是否有工具调用协程正在等待此会话，用于防止并发调用重复弹窗或互相删除结果文件
        self.has_active_waiter = False
        self.waiter_released_event = asyncio.Event()
        self.waiter_released_event.set()
        # 标记本轮提交的结果是否已被消费并返回给 AI，防止重复消费或误判
        self.consumed = False

    async def _watch_exit(self) -> None:
        """单协程持续监听子进程退出，保证在保活交接真空期内提交也能立刻捕获状态"""
        try:
            await self.process.wait()
        finally:
            self.exit_event.set()


# 全局单例会话状态与异步锁
_active_session: Optional[ActiveUISession] = None
_session_lock = asyncio.Lock()


async def _read_stream(stream: asyncio.StreamReader) -> bytes:
    """安全读取子进程标准错误输出流，防止管道缓冲满导致死锁"""
    try:
        return await stream.read()
    except Exception:
        return b""


def _cleanup_file(path: str) -> None:
    """静默清理临时文件"""
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def _resolve_relay_limit(ctx: Optional[Context], remaining_total_time: float) -> float:
    """根据客户端能力与用户配置计算本轮安全等待上限（秒）"""
    if not RELAY_ENABLED:
        return remaining_total_time

    relay_limit = float(RELAY_TIMEOUT)
    # 若用户未通过环境变量强行指定接力时长，则自适应检测客户端能力：
    # 当客户端既未提供 progressToken，且识别为存在 60 秒硬超时的 Cursor 时，主动留出 8 秒安全裕度避免卡 60 秒边界断开
    if not _HAS_EXPLICIT_RELAY_TIMEOUT and ctx is not None:
        has_progress_token = False
        client_name = ""
        try:
            req_ctx = ctx.request_context
            if req_ctx and req_ctx.meta and req_ctx.meta.progressToken is not None:
                has_progress_token = True
            session_obj = getattr(req_ctx, "session", None)
            client_params = getattr(session_obj, "client_params", None)
            client_info = getattr(client_params, "clientInfo", None)
            if client_info and getattr(client_info, "name", None):
                client_name = str(client_info.name).lower()
        except Exception:
            pass

        if not has_progress_token and "cursor" in client_name:
            relay_limit = min(relay_limit, 52.0)

    return min(relay_limit, remaining_total_time)


async def _create_session(project_directory: str, summary: str) -> ActiveUISession:
    """创建新的 feedback_ui 子进程会话"""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        output_file = tmp.name

    script_dir = os.path.dirname(os.path.abspath(__file__))
    feedback_ui_path = os.path.join(script_dir, "feedback_ui.py")

    args = [
        sys.executable,
        "-u",
        feedback_ui_path,
        "--project-directory", project_directory,
        "--prompt", summary,
        "--output-file", output_file,
    ]

    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
    )

    assert process.stderr is not None
    stderr_task = asyncio.create_task(_read_stream(process.stderr))
    return ActiveUISession(
        process=process,
        output_file=output_file,
        stderr_task=stderr_task,
        start_time=time.time(),
    )


async def _read_session_result(session: ActiveUISession) -> dict[str, str]:
    """在会话已被独占消费后，安全读取 stderr 与最终结果文件并清理临时文件"""
    stderr_data = b""
    try:
        stderr_data = await asyncio.wait_for(session.stderr_task, timeout=2.0)
    except Exception:
        pass

    returncode = session.process.returncode
    if returncode != 0:
        err_text = stderr_data.decode("utf-8", errors="ignore").strip() if stderr_data else ""
        _cleanup_file(session.output_file)
        raise Exception(
            f"反馈界面启动或运行失败 (退出码 {returncode}): "
            f"{err_text or '无错误输出，可能缺少 PySide6 依赖或无法创建窗口'}"
        )

    try:
        with open(session.output_file, "r", encoding="utf-8") as f:
            result = json.load(f)
        return result
    finally:
        _cleanup_file(session.output_file)


async def _send_heartbeat(ctx: Optional[Context], elapsed_seconds: int) -> None:
    """向 MCP 客户端发送标准进度通知与日志心跳，维持长连接活跃"""
    if ctx is None:
        return

    msg = f"等待用户在反馈窗口中输入... (已等待 {elapsed_seconds} 秒)"
    # 注意：fastmcp 2.3.0 的 report_progress 仅接受 progress 和 total，传入 message 会触发 TypeError
    try:
        await ctx.report_progress(
            progress=min(elapsed_seconds, FEEDBACK_TIMEOUT),
            total=FEEDBACK_TIMEOUT,
        )
    except Exception:
        pass

    try:
        await ctx.info(msg)
    except Exception:
        pass


def _duplicate_call_notice() -> dict[str, str]:
    """并发重复调用时的安全合并提示，避免重复弹窗或竞争读取文件"""
    return {
        "command_logs": "",
        "interactive_feedback": (
            "[系统提示：当前已有另一个 interactive_feedback 调用正在前台等待用户输入，"
            "本次重复并发调用已自动忽略。请等待主调用返回结果，切勿在单轮中并发调用多个 interactive_feedback。]"
        ),
    }


async def launch_feedback_ui(project_directory: str, summary: str, ctx: Optional[Context] = None) -> dict[str, str]:
    """启动、复用或消费反馈 UI 窗口，实现心跳保活与零丢稿安全接力"""
    global _active_session

    session: Optional[ActiveUISession] = None
    observed_session: Optional[ActiveUISession] = None
    holding_waiter = False

    # 1. 获取、复用或创建会话；若上轮接力期间用户已完成提交，直接消费并返回真实反馈
    for attempt in range(2):
        wait_for_release: Optional[asyncio.Event] = None

        async with _session_lock:
            current = _active_session

            # 若上一轮等待的同一个会话刚刚被另一并发调用消费完成，直接作为重复调用返回
            if observed_session is not None and observed_session.consumed:
                return _duplicate_call_notice()

            # 情况 A：存在已退出但尚未消费结果的会话（典型场景：用户在保活真空期点击了提交）
            if current is not None and current.exit_event.is_set() and not current.consumed:
                current.consumed = True
                _active_session = None
                session = current
                break

            # 情况 B：存在仍在运行中的窗口
            if current is not None and not current.exit_event.is_set():
                if not current.has_active_waiter:
                    current.has_active_waiter = True
                    current.waiter_released_event.clear()
                    holding_waiter = True
                    session = current
                    break
                # 已有其他协程正在等待该窗口（可能是并行重复调用，也可能是刚结束的一瞬间）
                observed_session = current
                wait_for_release = current.waiter_released_event
            else:
                # 情况 C：无可用会话，启动新的反馈窗口
                created = await _create_session(project_directory, summary)
                _active_session = created
                created.has_active_waiter = True
                created.waiter_released_event.clear()
                holding_waiter = True
                session = created
                break

        # 锁外短暂等待 0.5 秒以区分“极短交接重叠”与“真正的并发重复调用”
        if attempt == 0 and wait_for_release is not None:
            try:
                await asyncio.wait_for(wait_for_release.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                return _duplicate_call_notice()
        else:
            return _duplicate_call_notice()

    assert session is not None

    # 如果在入口阶段直接拿到了待消费的已完成会话，立即读取结果并返回
    if session.consumed:
        return await _read_session_result(session)

    try:
        # 2. 确定本轮等待的最大安全时长（先检查是否已完成，避免边界处误杀）
        if session.exit_event.is_set():
            async with _session_lock:
                if not session.consumed:
                    session.consumed = True
                    if _active_session is session:
                        _active_session = None
                    session.has_active_waiter = False
                    session.waiter_released_event.set()
                    holding_waiter = False
                    should_read = True
                else:
                    should_read = False
            return await _read_session_result(session) if should_read else _duplicate_call_notice()

        total_elapsed = time.time() - session.start_time
        remaining_total_time = FEEDBACK_TIMEOUT - total_elapsed

        if remaining_total_time <= 0:
            holding_waiter = False
            await _terminate_session(session)
            raise Exception(
                f"反馈界面在 {FEEDBACK_TIMEOUT}s 内未返回，已自动超时结束"
                "（可设置环境变量 INTERACTIVE_FEEDBACK_TIMEOUT 调整总时长）"
            )

        current_wait_limit = _resolve_relay_limit(ctx, remaining_total_time)

        # 3. 带心跳的循环等待
        cycle_start = time.time()
        while True:
            if session.exit_event.is_set():
                break

            time_spent_in_cycle = time.time() - cycle_start
            remaining_in_cycle = current_wait_limit - time_spent_in_cycle

            if remaining_in_cycle <= 0:
                break

            wait_slice = min(float(HEARTBEAT_INTERVAL), remaining_in_cycle)
            try:
                await asyncio.wait_for(session.exit_event.wait(), timeout=wait_slice)
                break  # 进程已退出
            except asyncio.TimeoutError:
                now_total_elapsed = int(time.time() - session.start_time)
                await _send_heartbeat(ctx, now_total_elapsed)

        # 边界零延时让出事件循环，确保在超时临界点刚退出的子进程状态也被立即感知
        if not session.exit_event.is_set():
            await asyncio.sleep(0)

        # 4. 判断进程是否已经结束（用户提交或关闭窗口）
        if session.exit_event.is_set():
            async with _session_lock:
                if not session.consumed:
                    session.consumed = True
                    if _active_session is session:
                        _active_session = None
                    session.has_active_waiter = False
                    session.waiter_released_event.set()
                    holding_waiter = False
                    should_read = True
                else:
                    should_read = False
            return await _read_session_result(session) if should_read else _duplicate_call_notice()

        # 5. 若进程仍未结束且开启接力：释放本轮等待权但保留 _active_session（不关闭窗口、不丢内容）
        if RELAY_ENABLED:
            async with _session_lock:
                session.has_active_waiter = False
                session.waiter_released_event.set()
                holding_waiter = False

            total_waiting_seconds = int(time.time() - session.start_time)
            return {
                "command_logs": "",
                "interactive_feedback": (
                    f"[保活握手：用户仍在反馈窗口中思考或编辑（窗口保持打开、草稿已保留，已等待 {total_waiting_seconds} 秒）。"
                    f"请仅发起唯一一次 interactive_feedback 调用继续等待用户提交（严禁同时并发多个调用，也无需输出多余说明）。]"
                ),
            }

        # 未开启接力且到达总超时，终止会话
        holding_waiter = False
        await _terminate_session(session)
        raise Exception(
            f"反馈界面在 {FEEDBACK_TIMEOUT}s 内未返回，已自动结束"
            "（可设置环境变量 INTERACTIVE_FEEDBACK_TIMEOUT 调整时长）"
        )
    finally:
        # 即使协程被外部取消（CancelledError），也必须同步释放等待权，让后续调用无缝接管原窗口
        if holding_waiter:
            session.has_active_waiter = False
            session.waiter_released_event.set()
            holding_waiter = False


async def _terminate_session(session: ActiveUISession) -> None:
    """安全终止会话并清理资源"""
    global _active_session
    async with _session_lock:
        session.consumed = True
        if _active_session is session:
            _active_session = None
        session.has_active_waiter = False
        session.waiter_released_event.set()

    try:
        session.process.kill()
    except (ProcessLookupError, OSError):
        pass

    try:
        await session.process.wait()
    except Exception:
        pass

    _cleanup_file(session.output_file)


def first_line(text: str) -> str:
    """提取首行文本并去除首尾空白"""
    return text.split("\n")[0].strip()


@mcp.tool()
async def interactive_feedback(
    project_directory: Annotated[str, Field(description="Full path to the project directory")],
    summary: Annotated[str, Field(description="Short, one-line summary of the changes")],
    ctx: Context,
) -> Dict[str, str]:
    """Request interactive feedback for a given project directory and summary"""
    return await launch_feedback_ui(first_line(project_directory), first_line(summary), ctx=ctx)


if __name__ == "__main__":
    mcp.run(transport="stdio")
