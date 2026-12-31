#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mouse Clicker / 鼠标点击助手.

A small, dependency-free Windows desktop tool that moves the cursor to a list of
points, clicks at each point, waits for the configured delay, and repeats the
whole sequence for the configured number of rounds.

一个无需第三方库的 Windows 桌面鼠标点击工具：按顺序移动到各个坐标点并点击，
按设定秒数等待，然后自动进入下一轮。
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, simpledialog, ttk
from typing import Callable, Sequence


# --------------------------------------------------------------------------- #
# Win32 mouse / keyboard primitives
# --------------------------------------------------------------------------- #

IS_WINDOWS = os.name == "nt"

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

# Timing of a single click. Many targets (games, canvas apps) poll the mouse
# every frame instead of reading queued button events, so a near-instant
# press is silently missed; a short settle + a 70 ms hold makes the click
# behave like a real one while the clicker window sits in the background.
CLICK_MOVE_SETTLE = 0.035   # seconds between moving the cursor and pressing
CLICK_HOLD = 0.070          # seconds the left button stays down
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_ESCAPE = 0x1B
VK_F8 = 0x77
VK_F9 = 0x78

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
else:  # pragma: no cover - the app is Windows-only
    user32 = kernel32 = advapi32 = shell32 = None

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", INPUTUNION)]


def _configure_win_api() -> None:
    if user32 is None:
        return
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL

    shell32.IsUserAnAdmin.argtypes = []
    shell32.IsUserAnAdmin.restype = wintypes.BOOL
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.LPCWSTR, ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = wintypes.HINSTANCE


_configure_win_api()


def enable_dpi_awareness() -> None:
    """Keep mouse coordinates in real screen pixels on scaled displays."""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def get_cursor_pos() -> tuple[int, int]:
    if user32 is None:
        return (0, 0)
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        return (0, 0)
    return (int(point.x), int(point.y))


def move_cursor(x: int, y: int) -> bool:
    if user32 is None:
        return False
    return bool(user32.SetCursorPos(int(x), int(y)))


def _send_mouse(flags: int, dx: int = 0, dy: int = 0) -> bool:
    if user32 is None:
        return False
    event = INPUT()
    event.type = INPUT_MOUSE
    event.mi = MOUSEINPUT(dx, dy, 0, flags, 0, 0)
    sent = user32.SendInput(1, ctypes.pointer(event), ctypes.sizeof(INPUT))
    return sent == 1


def _absolute_mouse_move(x: int, y: int) -> bool:
    """Send a real absolute mouse-move input event to (x, y).

    Unlike ``SetCursorPos`` alone, this also produces mouse-move input that
    widgets and games listen for before a click arrives.
    """
    if user32 is None:
        return False
    left, top, width, height = virtual_screen_rect()
    if width <= 0 or height <= 0:
        left = top = 0
        width = max(1, int(user32.GetSystemMetrics(0)))
        height = max(1, int(user32.GetSystemMetrics(1)))
    nx = int(round((int(x) - left) * 65535.0 / max(1, width - 1)))
    ny = int(round((int(y) - top) * 65535.0 / max(1, height - 1)))
    nx = max(0, min(65535, nx))
    ny = max(0, min(65535, ny))
    return _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def _place_cursor(target: tuple[int, int]) -> bool:
    """Move the cursor to ``target`` and confirm it really is there."""
    for _attempt in range(2):
        if move_cursor(*target):
            time.sleep(0.01)
            if get_cursor_pos() == target:
                return True
    return False


def left_click(x: int, y: int) -> bool:
    """Move the cursor to (x, y) and perform one left click.

    The cursor position is verified before every press so the app never sends
    a click to a different place if the system clamped or ignored the move.
    The click sends a real mouse-move first and holds the button for
    ``CLICK_HOLD`` seconds so polling targets register it.
    """
    _click_info.block = ""
    if user32 is None:
        return False
    target = (int(x), int(y))
    # Windows rejects synthetic input aimed at an elevated window; detect it
    # up front so the caller can tell the user to run as administrator.
    if target_blocked_by_uipi(*target):
        _click_info.block = "elevation"
        return False
    if not _place_cursor(target):
        return False

    # Emit an actual move input (and snap back if the normalized coordinates
    # rounded a pixel away from the requested point).
    _absolute_mouse_move(*target)
    if not _place_cursor(target):
        return False

    # Let hover / focus state settle before pressing.
    time.sleep(CLICK_MOVE_SETTLE)
    if get_cursor_pos() != target:
        # The physical mouse moved in the meantime: re-place so the click
        # cannot land somewhere else.
        if not _place_cursor(target):
            return False

    if not _send_mouse(MOUSEEVENTF_LEFTDOWN):
        time.sleep(0.02)
        if not _send_mouse(MOUSEEVENTF_LEFTDOWN):
            return False
    time.sleep(CLICK_HOLD)
    ok = _send_mouse(MOUSEEVENTF_LEFTUP)
    if not ok:
        time.sleep(0.02)
        ok = _send_mouse(MOUSEEVENTF_LEFTUP)  # best effort: never leave the button held
    return ok


def key_down(vk: int) -> bool:
    if user32 is None:
        return False
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


# --------------------------------------------------------------------------- #
# Elevation / UIPI awareness
# --------------------------------------------------------------------------- #
# Windows blocks synthetic input (SendInput) from a lower-integrity process to
# a higher-integrity window (UIPI). In that case the cursor still moves, but
# the click is silently dropped and SendInput does not say why. To explain it
# instead of failing mysteriously, each click checks the integrity level of
# the window under the point before pressing the button.

_click_info = threading.local()


def last_click_block() -> str:
    """Reason the last left_click() was refused: "" or "elevation"."""
    return str(getattr(_click_info, "block", ""))


def _token_integrity(token) -> int | None:
    size = wintypes.DWORD(0)
    advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
    if size.value <= 0:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if not advapi32.GetTokenInformation(
        token, TOKEN_INTEGRITY_LEVEL, buf, size, ctypes.byref(size)
    ):
        return None
    sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
    if not sid:
        return None
    # SID layout: revision(1) + sub-authority count(1) + authority(6) + DWORD sub-authorities.
    count = ctypes.cast(sid, ctypes.POINTER(ctypes.c_ubyte))[1]
    if count < 1:
        return None
    raw = ctypes.string_at(sid, 8 + 4 * count)
    return int.from_bytes(raw[8 + 4 * (count - 1):], "little")


def process_integrity(pid: int) -> int | None:
    """Integrity RID of a process (0x2000 = normal user, 0x3000 = elevated / admin)."""
    if not IS_WINDOWS or not pid:
        return None
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            return _token_integrity(token)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(handle)


def window_pid_at(x: int, y: int) -> int | None:
    """Process id owning the window under the screen point (x, y)."""
    if not IS_WINDOWS:
        return None
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    if not hwnd:
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value) or None


def target_blocked_by_uipi(x: int, y: int) -> bool:
    """True when the window under (x, y) runs at a higher integrity level than us."""
    if not IS_WINDOWS:
        return False
    pid = window_pid_at(x, y)
    if not pid or pid == os.getpid():
        return False
    own = process_integrity(os.getpid())
    if own is None:
        return False
    other = process_integrity(pid)
    if other is None:
        # Elevated / protected processes (some games and launchers) refuse
        # token queries from a non-admin caller. Only assume a block when we
        # are not already elevated; an elevated app should just try the click.
        return own < 0x3000
    return other > own


def is_user_admin() -> bool:
    """True when this process already runs elevated."""
    if not IS_WINDOWS:
        return False
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_command() -> tuple[str, str, str]:
    """(executable, parameters, working directory) to start an elevated copy."""
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        return str(exe_path), "", str(exe_path.parent)
    script = Path(__file__).resolve()
    exe = sys.executable
    sibling = Path(exe).with_name("pythonw.exe")
    if sibling.exists():
        exe = str(sibling)
    return exe, f'"{script}"', str(script.parent)


def relaunch_as_admin() -> bool:
    """Start an elevated copy of this app; returns False if the UAC launch failed."""
    if not IS_WINDOWS:
        return False
    exe, params, workdir = relaunch_command()
    result = shell32.ShellExecuteW(None, "runas", exe, params, workdir, 1)
    return int(result or 0) > 32


def virtual_screen_rect() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the whole desktop in screen pixels.

    Returns zeros when the metrics are unavailable; callers fall back to the
    primary screen in that case.
    """
    if not IS_WINDOWS or user32 is None:
        return 0, 0, 0, 0
    try:
        left = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        top = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        width = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        height = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
    except Exception:
        return 0, 0, 0, 0
    if width <= 0 or height <= 0:
        return 0, 0, 0, 0
    return left, top, width, height


# --------------------------------------------------------------------------- #
# Plan model, validation and execution engine (no GUI dependencies)
# --------------------------------------------------------------------------- #

MAX_STEPS = 200
COORD_LIMIT = 100_000
MAX_CLICKS_PER_STEP = 100_000
MAX_LOOPS = 1_000_000
MAX_STEP_WAIT = 86_400.0
MAX_START_DELAY = 3_600.0
MAX_CLICK_GAP = 60.0
MAX_LOOP_GAP = 86_400.0

GRID_ALPHA = 0.62
GRID_ARM_DELAY = 0.2
GRID_MAJOR_STEPS = (50, 100, 200, 250, 500, 1000)

_INT_RE = re.compile(r"^[+-]?\d+$")


@dataclass(frozen=True)
class ClickStep:
    x: int
    y: int
    clicks: int = 1
    wait_after: float = 1.0


@dataclass(frozen=True)
class ClickPlan:
    steps: tuple[ClickStep, ...]
    loops: int  # 0 == unlimited / 0 表示无限循环
    start_delay: float = 0.0
    click_gap: float = 0.08
    loop_gap: float = 0.0

    @property
    def clicks_per_loop(self) -> int:
        return sum(step.clicks for step in self.steps)

    @property
    def planned_total_clicks(self) -> int | None:
        if self.loops == 0:
            return None
        return self.clicks_per_loop * self.loops


def _parse_int(raw: object, low: int, high: int) -> int | None:
    text = str(raw).strip()
    if not _INT_RE.match(text):
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if low <= value <= high else None


def _parse_float(raw: object, low: float, high: float) -> float | None:
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < low or value > high:
        return None
    return value


def choose_grid_steps(width: int, height: int) -> tuple[int, int]:
    """Pick (minor, major) grid spacing in screen pixels for a screen size."""
    span = max(1, int(width), int(height))
    target = span / 16.0
    major = GRID_MAJOR_STEPS[-1]
    for candidate in GRID_MAJOR_STEPS:
        if candidate >= target:
            major = candidate
            break
    if major <= 50:
        minor = major
    elif major <= 200:
        minor = major // 2
    else:
        minor = major // 5
    return minor, major


def axis_ticks(start: int, span: int, step: int) -> list[int]:
    """Screen-coordinate multiples of ``step`` inside [start, start + span]."""
    if step <= 0 or span <= 0:
        return []
    end = start + span
    first = int(math.ceil(start / step)) * step
    return list(range(first, end + 1, step))


def build_plan(
    raw_steps: Sequence[dict[str, str]],
    loops_raw: object,
    start_delay_raw: object,
    click_gap_raw: object,
    loop_gap_raw: object,
) -> tuple[ClickPlan | None, list[str]]:
    """Validate raw form values and return a ClickPlan or bilingual errors."""
    errors: list[str] = []
    steps: list[ClickStep] = []

    if not raw_steps:
        errors.append("Add at least one click step / 请至少添加一个点击步骤。")

    for index, raw in enumerate(raw_steps, start=1):
        x = _parse_int(raw.get("x", ""), -COORD_LIMIT, COORD_LIMIT)
        y = _parse_int(raw.get("y", ""), -COORD_LIMIT, COORD_LIMIT)
        clicks = _parse_int(raw.get("clicks", ""), 1, MAX_CLICKS_PER_STEP)
        wait_after = _parse_float(raw.get("wait", ""), 0.0, MAX_STEP_WAIT)

        if x is None:
            errors.append(
                f"Step {index} X must be a whole number from {-COORD_LIMIT} to {COORD_LIMIT} "
                f"/ 步骤 {index} 的 X 必须是 {-COORD_LIMIT} 到 {COORD_LIMIT} 之间的整数。"
            )
        if y is None:
            errors.append(
                f"Step {index} Y must be a whole number from {-COORD_LIMIT} to {COORD_LIMIT} "
                f"/ 步骤 {index} 的 Y 必须是 {-COORD_LIMIT} 到 {COORD_LIMIT} 之间的整数。"
            )
        if clicks is None:
            errors.append(
                f"Step {index} clicks must be a whole number from 1 to {MAX_CLICKS_PER_STEP} "
                f"/ 步骤 {index} 的点击次数必须是 1 到 {MAX_CLICKS_PER_STEP} 之间的整数。"
            )
        if wait_after is None:
            errors.append(
                f"Step {index} wait after must be a number from 0 to {MAX_STEP_WAIT:g} seconds "
                f"/ 步骤 {index} 的“之后等待”必须是 0 到 {MAX_STEP_WAIT:g} 之间的秒数。"
            )
        if x is not None and y is not None and clicks is not None and wait_after is not None:
            steps.append(ClickStep(x=x, y=y, clicks=clicks, wait_after=wait_after))

    loops = _parse_int(loops_raw, 0, MAX_LOOPS)
    if loops is None:
        errors.append(
            f"Loop count must be a whole number from 0 to {MAX_LOOPS} (0 = unlimited) "
            f"/ 循环次数必须是 0 到 {MAX_LOOPS} 之间的整数（0 表示无限循环）。"
        )

    start_delay = _parse_float(start_delay_raw, 0.0, MAX_START_DELAY)
    if start_delay is None:
        errors.append(
            f"Start delay must be a number from 0 to {MAX_START_DELAY:g} seconds "
            f"/ 启动倒计时必须是 0 到 {MAX_START_DELAY:g} 之间的秒数。"
        )

    click_gap = _parse_float(click_gap_raw, 0.0, MAX_CLICK_GAP)
    if click_gap is None:
        errors.append(
            f"Click gap must be a number from 0 to {MAX_CLICK_GAP:g} seconds "
            f"/ 同点连击间隔必须是 0 到 {MAX_CLICK_GAP:g} 之间的秒数。"
        )

    loop_gap = _parse_float(loop_gap_raw, 0.0, MAX_LOOP_GAP)
    if loop_gap is None:
        errors.append(
            f"Loop gap must be a number from 0 to {MAX_LOOP_GAP:g} seconds "
            f"/ 轮间额外间隔必须是 0 到 {MAX_LOOP_GAP:g} 之间的秒数。"
        )

    if errors:
        return None, errors
    return (
        ClickPlan(
            steps=tuple(steps),
            loops=int(loops),  # type: ignore[arg-type]
            start_delay=float(start_delay),  # type: ignore[arg-type]
            click_gap=float(click_gap),  # type: ignore[arg-type]
            loop_gap=float(loop_gap),  # type: ignore[arg-type]
        ),
        [],
    )


def format_summary(plan: ClickPlan | None) -> str:
    """One-line bilingual summary of what the current settings will do."""
    if plan is None:
        return "Complete the settings above to see the run summary. / 补全以上设置后显示运行摘要。"

    count = len(plan.steps)
    per_round = plan.clicks_per_loop
    steps_en = "1 step" if count == 1 else f"{count} steps"
    per_en = "1 click" if per_round == 1 else f"{per_round} clicks"

    if plan.loops == 0:
        return (
            f"{steps_en} · {per_en} per round · unlimited rounds "
            f"/ {count} 个步骤 · 每轮 {per_round} 次点击 · 无限循环"
        )

    total = per_round * plan.loops
    total_en = "1 click" if total == 1 else f"{total} clicks"
    rounds_en = "1 round" if plan.loops == 1 else f"{plan.loops} rounds"
    return (
        f"{steps_en} · {per_en} per round × {rounds_en} = {total_en} "
        f"/ {count} 个步骤 · 每轮 {per_round} 次 × {plan.loops} 轮 = 共 {total} 次点击"
    )


def execute_plan(
    plan: ClickPlan,
    stop_event: threading.Event,
    emit: Callable[[dict], None],
    click_fn: Callable[[int, int], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Execute a plan, emitting progress dictionaries through ``emit``.

    Events:
      {"type": "state", "state": "countdown"|"running", "status": str, "detail": str}
      {"type": "finished", "outcome": "completed"|"stopped"|"error", "clicks": int,
       "rounds": int, "elapsed": float, "error": str}

    ``click_fn`` is injectable so the engine can be tested without touching the
    real mouse. Returns the final ``finished`` event.
    """
    if not plan.steps:
        raise ValueError("plan has no steps / 执行计划中没有点击步骤")
    if click_fn is None:
        click_fn = left_click

    click_started: float | None = None
    clicks = 0

    def finish(outcome: str, *, rounds_done: int = 0, error: str = "", block: str = "") -> dict:
        elapsed = 0.0 if click_started is None else max(0.0, clock() - click_started)
        payload = {
            "type": "finished",
            "outcome": outcome,
            "clicks": clicks,
            "rounds": rounds_done,
            "elapsed": elapsed,
            "error": error,
            "block": block,
        }
        emit(payload)
        return payload

    def post_state(state: str, status: str, detail: str) -> None:
        emit({"type": "state", "state": state, "status": status, "detail": detail})

    # Start countdown ------------------------------------------------------ #
    if plan.start_delay > 0:
        deadline = clock() + plan.start_delay
        last_label: str | None = None
        while True:
            if stop_event.is_set():
                return finish("stopped")
            remaining = deadline - clock()
            if remaining <= 0:
                break
            label = f"{remaining:.1f}"
            if label != last_label:
                post_state(
                    "countdown",
                    f"Starting in {label} s — get ready / {label} 秒后开始 — 请做好准备",
                    "Move the cursor away from the target area. Press F9 or click Stop to cancel. "
                    "/ 请将光标移开目标区域；按 F9 或点击“停止”可取消。",
                )
                last_label = label
            stop_event.wait(min(0.02, remaining))

    if stop_event.is_set():
        return finish("stopped")

    click_started = clock()
    step_count = len(plan.steps)
    rounds_label = "∞" if plan.loops == 0 else str(plan.loops)

    # Click rounds --------------------------------------------------------- #
    round_no = 0
    while True:
        if plan.loops != 0 and round_no >= plan.loops:
            break
        round_no += 1

        for step_index, step in enumerate(plan.steps, start=1):
            if stop_event.is_set():
                return finish("stopped")

            location = f"({step.x}, {step.y})"
            step_status = (
                f"Round {round_no}/{rounds_label} · Step {step_index}/{step_count} — "
                f"clicking {location} × {step.clicks} "
                f"/ 第 {round_no}/{rounds_label} 轮 · 步骤 {step_index}/{step_count} — "
                f"点击 {location} {step.clicks} 次"
            )
            post_state(
                "running",
                step_status,
                f"Clicks completed: {clicks} / 已点击：{clicks} 次 · Press F9 to stop / 按 F9 停止",
            )

            for click_index in range(step.clicks):
                if stop_event.is_set():
                    return finish("stopped")
                try:
                    ok = bool(click_fn(step.x, step.y))
                except Exception:
                    ok = False
                if not ok:
                    block = last_click_block()
                    if block == "elevation":
                        return finish(
                            "error",
                            block="elevation",
                            error=(
                                f"Blocked by Windows: the window at {location} runs as administrator. "
                                f"Restart this app as administrator, then run the plan again. "
                                f"/ 被 Windows 权限隔离拦截：{location} 处的目标窗口以管理员身份运行，"
                                f"请以管理员身份重新启动本工具后再运行。"
                            ),
                        )
                    return finish(
                        "error",
                        error=(
                            f"Could not move the cursor or send a click at {location}. Keep the mouse still while the plan runs. "
                            f"/ 无法将光标移动到 {location} 或在该位置发送点击；运行期间请不要移动鼠标。"
                        ),
                    )
                clicks += 1
                post_state(
                    "running",
                    step_status,
                    f"Clicks completed: {clicks} / 已点击：{clicks} 次 · Press F9 to stop / 按 F9 停止",
                )
                if click_index < step.clicks - 1 and plan.click_gap > 0:
                    if stop_event.wait(plan.click_gap):
                        return finish("stopped")

            if stop_event.is_set():
                return finish("stopped")

            is_last_step = step_index == step_count
            is_final_round = plan.loops != 0 and round_no >= plan.loops
            if is_last_step and is_final_round:
                # The very last click of the final round needs no trailing wait.
                continue

            if step.wait_after > 0:
                wait_label = f"{step.wait_after:g}"
                if is_last_step:
                    next_text = (
                        f"next round ({round_no + 1}/{rounds_label}) "
                        f"/ 下一轮（第 {round_no + 1}/{rounds_label} 轮）"
                    )
                else:
                    nxt = plan.steps[step_index]
                    next_text = (
                        f"Step {step_index + 1}/{step_count} at ({nxt.x}, {nxt.y}) "
                        f"/ 步骤 {step_index + 1}/{step_count}（{nxt.x}, {nxt.y}）"
                    )
                post_state(
                    "running",
                    f"Round {round_no}/{rounds_label} · Step {step_index}/{step_count} — "
                    f"waiting {wait_label} s / 第 {round_no}/{rounds_label} 轮 · "
                    f"步骤 {step_index}/{step_count} — 等待 {wait_label} 秒",
                    f"Next / 下一步：{next_text} · Clicks completed / 已点击：{clicks} 次",
                )
                if stop_event.wait(step.wait_after):
                    return finish("stopped")

            if stop_event.is_set():
                return finish("stopped")

            if is_last_step and plan.loop_gap > 0:
                gap_label = f"{plan.loop_gap:g}"
                post_state(
                    "running",
                    f"Round {round_no}/{rounds_label} — waiting {gap_label} s before the next round "
                    f"/ 第 {round_no}/{rounds_label} 轮 — 等待 {gap_label} 秒后进入下一轮",
                    f"Clicks completed / 已点击：{clicks} 次 · Next / 下一步：Round {round_no + 1}/{rounds_label} "
                    f"/ 第 {round_no + 1}/{rounds_label} 轮",
                )
                if stop_event.wait(plan.loop_gap):
                    return finish("stopped")

        if plan.loops != 0 and round_no >= plan.loops:
            break
        if stop_event.is_set():
            return finish("stopped")

    return finish("completed", rounds_done=round_no)


# --------------------------------------------------------------------------- #
# Palette — one fixed white-minimal look
# --------------------------------------------------------------------------- #

# Every colour the interface uses lives here; the rest of the code reads them
# as plain module-level names such as BG / CARD / PRIMARY.
PALETTE: dict[str, str] = {
    # Surfaces & text
    "BG": "#F6F7F9",
    "CARD": "#FFFFFF",
    "INK": "#111827",
    "MUTED": "#6B7280",
    "SUBTLE": "#9CA3AF",
    "BORDER": "#E8EAEE",
    "BORDER_STRONG": "#D8DCE3",
    "FIELD_BG": "#FFFFFF",
    # Actions: one quiet near-black primary, everything else soft neutral grey.
    "PRIMARY": "#111827",
    "PRIMARY_HOVER": "#1F2937",
    "PRIMARY_SOFT": "#F3F4F6",
    "PRIMARY_SOFT_HOVER": "#E8EAEE",
    "PRIMARY_DISABLED_BG": "#D1D5DB",
    "PRIMARY_DISABLED_FG": "#F9FAFB",
    "TEXT_ON_PRIMARY": "#FFFFFF",
    "DANGER": "#DC2626",
    "DANGER_HOVER": "#B91C1C",
    "DANGER_SOFT": "#FEF2F2",
    "DANGER_SOFT_HOVER": "#FEE2E2",
    "SUCCESS": "#374151",
    "SUCCESS_SOFT": "#F3F4F6",
    "SUCCESS_SOFT_HOVER": "#E8EAEE",
    # Header
    "HEADER_BG": "#FFFFFF",
    "HEADER_EYEBROW": "#9CA3AF",
    "HEADER_TITLE": "#0F172A",
    "HEADER_SUB": "#6B7280",
    "HEADER_HINT": "#9CA3AF",
    # Status badge
    "BADGE_BG": "#FFFFFF",
    "BADGE_BORDER": "#E5E7EB",
    "BADGE_TEXT": "#374151",
    "BADGE_GRAY": "#9CA3AF",
    "BADGE_AMBER": "#D97706",
    "BADGE_GREEN": "#16A34A",
    "BADGE_RED": "#DC2626",
    "BAR_BG": "#FAFAFB",
    "SOFT_NEUTRAL_BG": "#F3F4F6",
    "SOFT_NEUTRAL_HOVER": "#E8EAEE",
    "TEXT_NEUTRAL": "#374151",
    "TEXT_NEUTRAL_2": "#4B5563",
    "TEXT_NEUTRAL_3": "#6B7280",
    "DISABLED_BG": "#F3F4F6",
    "DISABLED_FG": "#B4BBC6",
    "DISABLED_FG_SOFT": "#D1D5DB",
    "STEP_INDEX_BG": "#FFFFFF",
    "STEP_INDEX_FG": "#9CA3AF",
    "SCROLLBAR_BG": "#D9DCE2",
    "SCROLLBAR_HOVER": "#AEB5C0",
    "SCROLLBAR_TROUGH": "#FFFFFF",
    "SCROLLBAR_ARROW": "#6B7280",
    "ICON_BG": "#111827",
    "ICON_FG": "#FFFFFF",
    "COMBO_BG": "#FFFFFF",
    "COMBO_DISABLED_BG": "#F3F4F6",
    "BUSY_BG": "#F3F4F6",
    "BUSY_FG": "#111827",
    # Full-screen XY grid overlay (paper-light backdrop, dark ink)
    "GRID_BACKDROP": "#F8FAFC",
    "GRID_MINOR_LINE": "#D3DAE4",
    "GRID_MAJOR_LINE": "#8FA0B5",
    "GRID_AXIS_LINE": "#111827",
    "GRID_LABEL_BG": "#FFFFFF",
    "GRID_LABEL_FG": "#334155",
    "GRID_AXIS_FG": "#111827",
    "GRID_MARKER": "#16A34A",
    "GRID_MARKER_BG": "#FFFFFF",
    "GRID_POINTER": "#2563EB",
    "GRID_HUD_BG": "#111827",
    "GRID_HUD_FG": "#FFFFFF",
    "GRID_HUD_SUB": "#CBD5E1",
    "GRID_BANNER_BG": "#FFFFFF",
    "GRID_BANNER_LINE": "#E2E8F0",
    "GRID_BANNER_TITLE": "#111827",
    "GRID_BANNER_BODY": "#6B7280",
    "GRID_TAG_BG": "#FFFFFF",
}
globals().update(PALETTE)
UI_BORDER = 1

READY_TEXT = "Ready — press F8 or click Start / 就绪 — 按 F8 或点击“开始”"
READY_BADGE = "READY / 就绪"

SETTING_FIELDS = [
    ("loops", "LOOPS (0 = ∞) / 循环次数"),
    ("start_delay", "START DELAY (s) / 启动倒计时"),
    ("click_gap", "CLICK GAP (s) / 同点连击间隔"),
    ("loop_gap", "LOOP GAP (s) / 轮间额外间隔"),
]

FONT_FAMILY = "Microsoft YaHei UI"


def ui_font(size: int, weight: str = "normal") -> tuple[str, int, str]:
    return (FONT_FAMILY, size, weight)


def default_config_path() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home()
    return root / "MouseClicker" / "config.json"


# --------------------------------------------------------------------------- #
# Click-step archive (named presets)
# --------------------------------------------------------------------------- #

PROFILE_NAME_MAX = 48
ARCHIVE_VERSION = 1
ARCHIVE_KEYS = ("loops", "start_delay", "click_gap", "loop_gap")
ARCHIVE_DEFAULTS: dict[str, object] = {
    "loops": "1",
    "start_delay": "3.0",
    "click_gap": "0.08",
    "loop_gap": "0.0",
    "steps": [],
}


def normalize_profile_name(raw: object) -> str | None:
    """Return a clean one-line archive name, or None when unusable."""
    if not isinstance(raw, str):
        return None
    text = " ".join(raw.replace("\u3000", " ").split())
    if not text:
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    if len(text) > PROFILE_NAME_MAX:
        text = text[:PROFILE_NAME_MAX].rstrip()
    return text or None


def sanitize_steps(raw_steps: object) -> list[dict[str, str]]:
    """Keep only valid step rows with string values, capped at MAX_STEPS."""
    cleaned: list[dict[str, str]] = []
    if not isinstance(raw_steps, list):
        return cleaned
    for item in raw_steps[:MAX_STEPS]:
        if not isinstance(item, dict):
            continue
        row: dict[str, str] = {}
        for key in ("x", "y", "clicks", "wait"):
            value = item.get(key, "")
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                row[key] = str(value)
            else:
                row[key] = ""
        cleaned.append(row)
    return cleaned


def sanitize_archive_config(data: object) -> dict:
    """Complete a possibly partial saved config with defaults and safe values."""
    cfg: dict = {
        "loops": ARCHIVE_DEFAULTS["loops"],
        "start_delay": ARCHIVE_DEFAULTS["start_delay"],
        "click_gap": ARCHIVE_DEFAULTS["click_gap"],
        "loop_gap": ARCHIVE_DEFAULTS["loop_gap"],
        "steps": [],
    }
    if not isinstance(data, dict):
        return cfg
    for key in ARCHIVE_KEYS:
        value = data.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            cfg[key] = str(value)
    if isinstance(data.get("steps"), list):
        cfg["steps"] = sanitize_steps(data["steps"])
    return cfg


class ProfileStore:
    """Named snapshots of click steps + settings, stored in one JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._profiles: dict[str, dict] = {}
        self._active = ""
        self._load()

    # -- persistence ---------------------------------------------------- #

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = {}
        profiles: dict[str, dict] = {}
        active = ""
        if isinstance(data, dict):
            raw_profiles = data.get("profiles")
            if isinstance(raw_profiles, dict):
                for raw_name, payload in raw_profiles.items():
                    name = normalize_profile_name(raw_name)
                    if name is None or not isinstance(payload, dict):
                        continue
                    entry = sanitize_archive_config(payload)
                    saved_at = payload.get("saved_at")
                    entry["saved_at"] = saved_at if isinstance(saved_at, str) else ""
                    profiles[name] = entry
            raw_active = data.get("active")
            if isinstance(raw_active, str) and raw_active in profiles:
                active = raw_active
        self._profiles = profiles
        self._active = active

    def _flush(self) -> bool:
        payload = {"version": ARCHIVE_VERSION, "active": self._active, "profiles": self._profiles}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.path)
            return True
        except OSError:
            return False

    # -- queries -------------------------------------------------------- #

    @property
    def active(self) -> str:
        return self._active

    def names(self) -> list[str]:
        return sorted(self._profiles)

    def has(self, name: str) -> bool:
        return name in self._profiles

    def get(self, name: str) -> dict | None:
        entry = self._profiles.get(name)
        if entry is None:
            return None
        copy = {key: entry[key] for key in ARCHIVE_KEYS}
        copy["steps"] = [dict(row) for row in entry.get("steps", [])]
        copy["saved_at"] = entry.get("saved_at", "")
        return copy

    # -- mutations ------------------------------------------------------ #

    def set_active(self, name: str) -> bool:
        if name not in self._profiles:
            return False
        if self._active != name:
            self._active = name
            self._flush()
        return True

    def put(self, raw_name: object, config: dict) -> tuple[bool, str]:
        """Create or overwrite an archive; returns (ok, name_or_error)."""
        name = normalize_profile_name(raw_name)
        if name is None:
            return False, "Archive name is empty or invalid / 存档名称不能为空或包含无效字符"
        entry = sanitize_archive_config(config)
        entry["saved_at"] = time.strftime("%Y-%m-%d %H:%M")
        self._profiles[name] = entry
        self._active = name
        if not self._flush():
            return False, "Could not write the archive file / 无法写入存档文件"
        return True, name

    def remove(self, name: str) -> tuple[bool, str]:
        if name not in self._profiles:
            return False, "Archive not found / 未找到该存档"
        del self._profiles[name]
        if self._active == name:
            self._active = ""
        if not self._flush():
            return False, "Could not write the archive file / 无法写入存档文件"
        return True, name


class HoverButton(tk.Button):
    """Flat tk.Button with hover colours and a clean disabled look."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        bg: str,
        hover_bg: str,
        fg: str,
        disabled_bg: str | None = None,
        disabled_fg: str | None = None,
        hover_fg: str | None = None,
        **kwargs,
    ) -> None:
        disabled_bg = disabled_bg or DISABLED_BG
        disabled_fg = disabled_fg or DISABLED_FG
        self._normal_bg = bg
        self._hover_bg = hover_bg
        self._normal_fg = fg
        self._hover_fg = hover_fg or fg
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._enabled = True
        self._base_text = kwargs.get("text", "")
        kwargs.setdefault("relief", "flat")
        kwargs.setdefault("bd", 0)
        kwargs.setdefault("highlightthickness", 0)
        kwargs.setdefault("cursor", "hand2")
        kwargs.setdefault("takefocus", 0)
        kwargs.setdefault("disabledforeground", disabled_fg)
        super().__init__(
            master,
            bg=bg,
            fg=fg,
            activebackground=hover_bg,
            activeforeground=self._hover_fg,
            **kwargs,
        )
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")

    def _on_enter(self, _event=None) -> None:
        if self._enabled:
            self.configure(bg=self._hover_bg, fg=self._hover_fg)

    def _on_leave(self, _event=None) -> None:
        if self._enabled:
            self.configure(bg=self._normal_bg, fg=self._normal_fg)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        if enabled:
            self.configure(
                state="normal",
                bg=self._normal_bg,
                fg=self._normal_fg,
                cursor="hand2",
            )
        else:
            self.configure(
                state="disabled",
                bg=self._disabled_bg,
                fg=self._disabled_fg,
                disabledforeground=self._disabled_fg,
                cursor="arrow",
            )

    def set_busy(self, busy: bool, text: str | None = None) -> None:
        """Blue 'working' look used while capturing a cursor position."""
        if busy:
            self._enabled = False
            self.configure(
                state="disabled",
                text=text or self._base_text,
                bg=BUSY_BG,
                fg=BUSY_FG,
                disabledforeground=BUSY_FG,
                cursor="arrow",
            )
        else:
            self.configure(text=self._base_text)


class StepRow:
    """One editable click point."""

    def __init__(self, app: "MouseClickerApp", data: dict[str, str]) -> None:
        self.app = app
        s = app.s

        self.x_var = tk.StringVar(master=app.root, value=str(data.get("x", "")))
        self.y_var = tk.StringVar(master=app.root, value=str(data.get("y", "")))
        self.clicks_var = tk.StringVar(master=app.root, value=str(data.get("clicks", "1")))
        self.wait_var = tk.StringVar(master=app.root, value=str(data.get("wait", "1.0")))

        self.frame = tk.Frame(
            app.inner,
            bg=CARD,
            highlightbackground=BORDER,
            highlightcolor=BORDER,
            highlightthickness=s(UI_BORDER),
        )
        app._configure_step_columns(self.frame)

        self.index_label = tk.Label(
            self.frame,
            text="00",
            bg=STEP_INDEX_BG,
            fg=STEP_INDEX_FG,
            font=ui_font(9, "bold"),
            padx=s(7),
            pady=s(3),
        )
        self.index_label.grid(row=0, column=0, padx=(s(6), s(2)), pady=s(8))

        self.entries: list[tk.Entry] = []
        for column, var in (
            (1, self.x_var),
            (2, self.y_var),
            (3, self.clicks_var),
            (4, self.wait_var),
        ):
            entry = app._make_entry(self.frame, var)
            entry.grid(row=0, column=column, sticky="ew", padx=s(4), pady=s(8), ipady=s(3))
            self.entries.append(entry)

        self.pick_btn = HoverButton(
            self.frame,
            text="Pick / 拾取",
            command=lambda: app.start_pick(self),
            bg=SOFT_NEUTRAL_BG,
            hover_bg=SOFT_NEUTRAL_HOVER,
            fg=TEXT_NEUTRAL,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(8),
            pady=s(5),
        )
        self.pick_btn.grid(row=0, column=5, sticky="ew", padx=(s(8), s(2)), pady=s(8))

        button_kwargs = dict(
            bg=CARD,
            hover_bg=SOFT_NEUTRAL_BG,
            fg=TEXT_NEUTRAL_2,
            hover_fg=INK,
            disabled_bg=CARD,
            disabled_fg=DISABLED_FG_SOFT,
            font=ui_font(9, "bold"),
            padx=s(4),
            pady=s(5),
        )
        self.up_btn = HoverButton(self.frame, text="↑", command=lambda: app.move_row(self, -1), **button_kwargs)
        self.up_btn.grid(row=0, column=6, padx=s(1), pady=s(8))
        self.down_btn = HoverButton(self.frame, text="↓", command=lambda: app.move_row(self, 1), **button_kwargs)
        self.down_btn.grid(row=0, column=7, padx=s(1), pady=s(8))
        self.del_btn = HoverButton(
            self.frame,
            text="×",
            command=lambda: app.delete_row(self),
            bg=CARD,
            hover_bg=DANGER_SOFT_HOVER,
            fg=TEXT_NEUTRAL_3,
            hover_fg=DANGER,
            disabled_bg=CARD,
            disabled_fg=DISABLED_FG_SOFT,
            font=ui_font(10, "bold"),
            padx=s(5),
            pady=s(4),
        )
        self.del_btn.grid(row=0, column=8, padx=(s(1), s(7)), pady=s(8))

        for var in (self.x_var, self.y_var, self.clicks_var, self.wait_var):
            app._track_var(var)

    def set_index(self, index: int) -> None:
        self.index_label.configure(text=f"{index:02d}")

    def as_raw(self) -> dict[str, str]:
        return {
            "x": self.x_var.get(),
            "y": self.y_var.get(),
            "clicks": self.clicks_var.get(),
            "wait": self.wait_var.get(),
        }

    def set_editing(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for entry in self.entries:
            entry.configure(state=state)
        for button in (self.up_btn, self.down_btn, self.del_btn, self.pick_btn):
            button.set_enabled(enabled)

    def destroy(self) -> None:
        self.frame.destroy()


# --------------------------------------------------------------------------- #
# Full-screen XY grid overlay
# --------------------------------------------------------------------------- #


class GridOverlay:
    """Topmost translucent XY grid used to confirm a click point.

    全屏半透明 XY 坐标网格：显示真实屏幕像素刻度，用户直接点击网格确认要点击的位置。
    """

    # Fallback values; each instance adopts the palette on open.
    BACKDROP = "#F8FAFC"
    MINOR_LINE = "#D3DAE4"
    MAJOR_LINE = "#8FA0B5"
    AXIS_LINE = "#111827"
    LABEL_BG = "#FFFFFF"
    LABEL_FG = "#334155"
    AXIS_FG = "#111827"
    MARKER = "#16A34A"
    MARKER_BG = "#FFFFFF"
    POINTER = "#2563EB"
    HUD_BG = "#111827"
    HUD_FG = "#FFFFFF"
    HUD_SUB = "#CBD5E1"
    BANNER_BG = "#FFFFFF"
    BANNER_LINE = "#E2E8F0"
    BANNER_TITLE = "#111827"
    BANNER_BODY = "#6B7280"
    TAG_BG = "#FFFFFF"

    def _adopt_palette(self) -> None:
        """Read the palette into instance attributes."""
        self.BACKDROP = GRID_BACKDROP
        self.MINOR_LINE = GRID_MINOR_LINE
        self.MAJOR_LINE = GRID_MAJOR_LINE
        self.AXIS_LINE = GRID_AXIS_LINE
        self.LABEL_BG = GRID_LABEL_BG
        self.LABEL_FG = GRID_LABEL_FG
        self.AXIS_FG = GRID_AXIS_FG
        self.MARKER = GRID_MARKER
        self.MARKER_BG = GRID_MARKER_BG
        self.POINTER = GRID_POINTER
        self.HUD_BG = GRID_HUD_BG
        self.HUD_FG = GRID_HUD_FG
        self.HUD_SUB = GRID_HUD_SUB
        self.BANNER_BG = GRID_BANNER_BG
        self.BANNER_LINE = GRID_BANNER_LINE
        self.BANNER_TITLE = GRID_BANNER_TITLE
        self.BANNER_BODY = GRID_BANNER_BODY
        self.TAG_BG = GRID_TAG_BG

    def __init__(
        self,
        master: tk.Misc,
        *,
        title: str,
        hint: str = (
            "Click the target point to confirm  ·  Right-click or Esc to cancel "
            "/ 在目标位置点击确认  ·  右键或 Esc 取消"
        ),
        existing_points: Sequence[tuple[int, int, str]] = (),
        on_confirm: Callable[[int, int], None],
        on_cancel: Callable[[], None],
        scale: float = 1.0,
        alpha: float = GRID_ALPHA,
        arm_delay: float = GRID_ARM_DELAY,
    ) -> None:
        self._adopt_palette()
        self._scale = max(1.0, float(scale))
        self._on_confirm = on_confirm
        self._on_cancel = on_cancel
        self._arm_at = time.monotonic() + max(0.0, float(arm_delay))
        self.closed = False
        self._pending: tuple[int, int] | None = None

        win = tk.Toplevel(master)
        self.win = win
        win.withdraw()
        win.title(title)
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        try:
            win.attributes("-alpha", max(0.05, min(1.0, float(alpha))))
        except tk.TclError:
            pass
        win.configure(bg=self.BACKDROP)

        vx, vy, vw, vh = virtual_screen_rect()
        if vw <= 0 or vh <= 0:
            vx, vy = 0, 0
            vw = int(master.winfo_screenwidth())
            vh = int(master.winfo_screenheight())
        win.geometry(f"{vw}x{vh}+{vx}+{vy}")

        self.canvas = tk.Canvas(
            win,
            bg=self.BACKDROP,
            bd=0,
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True)

        win.deiconify()
        win.update_idletasks()
        # Trust the real window origin/size so labels always match real pixels.
        self.ox = int(win.winfo_rootx())
        self.oy = int(win.winfo_rooty())
        self.w = max(1, int(win.winfo_width()))
        self.h = max(1, int(win.winfo_height()))

        self._font_title = tkfont.Font(root=master, family=FONT_FAMILY, size=11, weight="bold")
        self._font_body = tkfont.Font(root=master, family=FONT_FAMILY, size=9)
        self._font_tick = tkfont.Font(root=master, family=FONT_FAMILY, size=9, weight="bold")
        self._font_small = tkfont.Font(root=master, family=FONT_FAMILY, size=8, weight="bold")
        self._font_tiny = tkfont.Font(root=master, family=FONT_FAMILY, size=8)

        self._draw_grid(existing_points)
        self._draw_banner(title, hint, bool(existing_points))
        self._create_pointer_items()
        self._bind_events()

        try:
            win.lift()
            win.focus_force()
        except tk.TclError:
            pass
        self._update_pointer(*get_cursor_pos())

    # -- geometry helpers -------------------------------------------------- #

    def _s(self, px: float) -> int:
        return int(round(px * self._scale))

    def screen_to_canvas(self, x: int, y: int) -> tuple[int, int]:
        return int(x) - self.ox, int(y) - self.oy

    # -- drawing ----------------------------------------------------------- #

    def _draw_grid(self, existing_points: Sequence[tuple[int, int, str]]) -> None:
        c = self.canvas
        s = self._s
        ox, oy, w, h = self.ox, self.oy, self.w, self.h

        minor, major = choose_grid_steps(w, h)
        self._minor, self._major = minor, major

        for value in axis_ticks(ox, w, minor):
            if value % major == 0:
                continue
            x = value - ox
            c.create_line(x, 0, x, h, fill=self.MINOR_LINE, width=1)
        for value in axis_ticks(oy, h, minor):
            if value % major == 0:
                continue
            y = value - oy
            c.create_line(0, y, w, y, fill=self.MINOR_LINE, width=1)

        major_x = axis_ticks(ox, w, major)
        major_y = axis_ticks(oy, h, major)
        for value in major_x:
            x = value - ox
            c.create_line(x, 0, x, h, fill=self.MAJOR_LINE, width=2)
        for value in major_y:
            y = value - oy
            c.create_line(0, y, w, y, fill=self.MAJOR_LINE, width=2)

        # The real coordinate axes through the desktop origin (0, 0).
        if ox <= 0 <= ox + w:
            c.create_line(-ox, 0, -ox, h, fill=self.AXIS_LINE, width=3)
        if oy <= 0 <= oy + h:
            c.create_line(0, -oy, w, -oy, fill=self.AXIS_LINE, width=3)

        # Crosshair tracks the pointer; drawn under the labels below.
        self._v_line = c.create_line(0, 0, 0, h, fill=self.POINTER, width=1, dash=(6, 4))
        self._h_line = c.create_line(0, 0, w, 0, fill=self.POINTER, width=1, dash=(6, 4))

        # Tick labels: X along the bottom edge, Y along the left edge.
        bottom_caption_w = self._font_tick.measure("X (px) →") + s(16)
        left_caption_h = self._font_tick.metrics("linespace") + s(12)
        for value in major_x:
            x = value - ox
            if x < s(36) or x > w - bottom_caption_w - s(10):
                continue
            self._box_text(x, h - s(8), str(value), self.LABEL_FG, self._font_tick, anchor="s")
        for value in major_y:
            y = value - oy
            if y < left_caption_h + s(8) or y > h - s(38):
                continue
            self._box_text(s(8), y, str(value), self.LABEL_FG, self._font_tick, anchor="w")

        self._box_text(
            s(10), s(8), "↑ Y (px)", self.AXIS_FG, self._font_tick, anchor="nw", bg=self.TAG_BG, outline=self.AXIS_LINE
        )
        self._box_text(
            w - s(10),
            h - s(8),
            "X (px) →",
            self.AXIS_FG,
            self._font_tick,
            anchor="se",
            bg=self.TAG_BG,
            outline=self.AXIS_LINE,
        )

        # Markers for the other click steps so the new point can be aligned.
        for px, py, label in list(existing_points)[:60]:
            cx, cy = self.screen_to_canvas(px, py)
            if not (0 <= cx <= w and 0 <= cy <= h):
                continue
            radius = s(9)
            c.create_oval(
                cx - radius, cy - radius, cx + radius, cy + radius, outline=self.MARKER, width=2
            )
            c.create_oval(cx - s(2), cy - s(2), cx + s(2), cy + s(2), fill=self.MARKER, outline="")
            text = f"{label} ({px}, {py})"
            pad = s(3)
            text_w = self._font_small.measure(text) + pad * 2
            tx = cx + radius + s(5)
            anchor = "nw"
            if tx + text_w > w - s(6):
                tx = cx - radius - s(5)
                anchor = "ne"
            self._box_text(
                tx,
                cy - radius - s(2),
                text,
                self.MARKER,
                self._font_small,
                anchor=anchor,
                bg=self.MARKER_BG,
                outline=self.MARKER,
            )

    def _box_text(
        self,
        x: float,
        y: float,
        text: str,
        fg: str,
        font: tkfont.Font,
        *,
        anchor: str = "center",
        bg: str | None = None,
        outline: str = "",
        pad: int | None = None,
    ) -> tuple[int, int]:
        c = self.canvas
        pad = self._s(3) if pad is None else pad
        text_id = c.create_text(x, y, text=text, fill=fg, font=font, anchor=anchor)
        x0, y0, x1, y1 = c.bbox(text_id)
        rect_id = c.create_rectangle(
            x0 - pad, y0 - pad, x1 + pad, y1 + pad, fill=bg or self.LABEL_BG, outline=outline, width=1
        )
        c.tag_lower(rect_id, text_id)
        return text_id, rect_id

    def _draw_banner(self, title: str, hint: str, has_points: bool) -> None:
        c = self.canvas
        s = self._s
        pad_x, pad_y, gap = s(16), s(10), s(4)
        lines: list[tuple[str, tkfont.Font, str]] = [
            (title, self._font_title, self.BANNER_TITLE),
            (hint, self._font_body, self.BANNER_BODY),
        ]
        if has_points:
            lines.append(
                (
                    "Green rings = other click steps / 绿色圆环 = 其他步骤的点击点",
                    self._font_tiny,
                    self.MARKER,
                )
            )

        box_w = max(font.measure(text) for text, font, _ in lines) + pad_x * 2
        box_w = min(box_w, self.w - s(12))
        line_heights = [font.metrics("linespace") for _, font, _ in lines]
        box_h = sum(line_heights) + gap * (len(lines) - 1) + pad_y * 2
        x0 = max(s(6), (self.w - box_w) // 2)
        y0 = s(14)
        x1, y1 = x0 + box_w, y0 + box_h
        c.create_rectangle(x0, y0, x1, y1, fill=self.BANNER_BG, outline=self.BANNER_LINE, width=1)

        y = y0 + pad_y
        for (text, font, color), line_h in zip(lines, line_heights):
            c.create_text(x0 + box_w // 2, y + line_h // 2, text=text, fill=color, font=font, anchor="center")
            y += line_h + gap

    def _create_pointer_items(self) -> None:
        c = self.canvas
        self._ring = c.create_oval(0, 0, 0, 0, outline=self.POINTER, width=2)
        self._hud_rect = c.create_rectangle(0, 0, 0, 0, fill=self.HUD_BG, outline=self.POINTER, width=1)
        self._hud_text = c.create_text(0, 0, text="", fill=self.HUD_FG, font=self._font_title, anchor="nw")
        self._hud_sub = c.create_text(
            0,
            0,
            text="Click to confirm / 点击确认",
            fill=self.HUD_SUB,
            font=self._font_tiny,
            anchor="nw",
        )
        self._hud_sub_w = self._font_tiny.measure("Click to confirm / 点击确认")
        self._hud_sub_h = self._font_tiny.metrics("linespace")

    def _update_pointer(self, sx: int, sy: int) -> None:
        if self.closed:
            return
        c = self.canvas
        s = self._s
        cx, cy = self.screen_to_canvas(sx, sy)
        c.coords(self._v_line, cx, 0, cx, self.h)
        c.coords(self._h_line, 0, cy, self.w, cy)
        radius = s(8)
        c.coords(self._ring, cx - radius, cy - radius, cx + radius, cy + radius)

        text = f"X {int(sx)}    Y {int(sy)}"
        c.itemconfigure(self._hud_text, text=text)
        bbox = c.bbox(self._hud_text)
        text_w = (bbox[2] - bbox[0]) if bbox else self._font_title.measure(text)
        text_h = self._font_title.metrics("linespace")
        pad = s(8)
        box_w = max(text_w, self._hud_sub_w) + pad * 2
        box_h = text_h + self._hud_sub_h + s(2) + pad * 2

        bx = cx + s(18)
        by = cy + s(18)
        if bx + box_w > self.w - s(6):
            bx = cx - s(18) - box_w
        if by + box_h > self.h - s(6):
            by = cy - s(18) - box_h
        bx = max(s(4), min(bx, max(s(4), self.w - box_w - s(4))))
        by = max(s(4), min(by, max(s(4), self.h - box_h - s(4))))
        c.coords(self._hud_rect, bx, by, bx + box_w, by + box_h)
        c.coords(self._hud_text, bx + pad, by + pad)
        c.coords(self._hud_sub, bx + pad, by + pad + text_h + s(2))
        for item in (self._ring, self._hud_rect, self._hud_text, self._hud_sub):
            c.tag_raise(item)

    # -- events ------------------------------------------------------------ #

    def _bind_events(self) -> None:
        c = self.canvas
        c.bind("<Motion>", self._on_motion)
        c.bind("<Button-1>", self._on_press)
        c.bind("<ButtonRelease-1>", self._on_release)
        c.bind("<Button-3>", self._on_cancel_event)
        c.bind("<Escape>", self._on_cancel_event)
        self.win.bind("<Escape>", self._on_cancel_event)
        self.win.bind("<Button-3>", self._on_cancel_event)

    def _on_motion(self, event) -> None:
        self._update_pointer(int(event.x_root), int(event.y_root))

    def _on_press(self, event) -> str:
        if self.closed or time.monotonic() < self._arm_at:
            return "break"
        # Remember the press position and confirm on release, so the matching
        # button-up is swallowed by the overlay instead of leaking to the app below.
        self._pending = (int(event.x_root), int(event.y_root))
        self._update_pointer(*self._pending)
        self.canvas.itemconfigure(self._hud_sub, text="Release to confirm / 松开鼠标确认")
        return "break"

    def _on_release(self, event) -> str:
        pending = self._pending
        self._pending = None
        if pending is not None and not self.closed:
            self._confirm_now(*pending)
        return "break"

    def _on_cancel_event(self, _event=None) -> str:
        self.cancel()
        return "break"

    # -- public API -------------------------------------------------------- #

    def confirm_point(self, x: int, y: int) -> None:
        """Confirm a screen point; ignored while the overlay is still arming."""
        if self.closed or time.monotonic() < self._arm_at:
            return
        self._confirm_now(int(x), int(y))

    def _confirm_now(self, x: int, y: int) -> None:
        self.close()
        self._on_confirm(x, y)

    def cancel(self) -> None:
        if self.closed:
            return
        self.close()
        self._on_cancel()

    def close(self) -> None:
        """Close the overlay without invoking any callback."""
        if self.closed:
            return
        self.closed = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass


class NewArchiveDialog:
    """Modal window for creating a brand-new named archive.

    新建存档窗口：输入存档名称，选择初始内容（复制当前步骤 / 空白计划）。
    """

    COPIES_CURRENT = "current"
    BLANK = "blank"

    def __init__(self, app: "MouseClickerApp") -> None:
        self.app = app
        self.done = False
        self._submitting = False
        s = app.s

        win = tk.Toplevel(app.root)
        self.window = win
        win.withdraw()
        win.title("New archive / 新建存档")
        win.configure(bg=BG)
        win.resizable(False, False)
        win.transient(app.root)
        win.protocol("WM_DELETE_WINDOW", self.close)

        card = tk.Frame(win, bg=CARD, highlightbackground=BORDER, highlightthickness=s(1))
        card.pack(fill="both", expand=True, padx=s(18), pady=s(18))

        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=s(18), pady=s(16))

        tk.Label(
            inner,
            text="NEW ARCHIVE / 新建存档",
            bg=CARD,
            fg=INK,
            font=ui_font(13, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            inner,
            text="Name the archive, then choose what it starts with. / 为存档起名，并选择它的初始内容。",
            bg=CARD,
            fg=MUTED,
            font=ui_font(9),
            anchor="w",
        ).pack(fill="x", pady=(s(3), s(12)))

        tk.Label(
            inner,
            text="NAME / 名称",
            bg=CARD,
            fg=TEXT_NEUTRAL_2,
            font=ui_font(8, "bold"),
            anchor="w",
        ).pack(fill="x")
        self.name_var = tk.StringVar(master=win, value=self._suggest_name())
        self.entry = app._make_entry(inner, self.name_var, justify="left")
        self.entry.configure(width=34)
        self.entry.pack(fill="x", pady=(s(4), s(12)), ipady=s(5))
        self.name_var.trace_add("write", lambda *_: self._set_error(""))

        tk.Label(
            inner,
            text="START FROM / 初始内容",
            bg=CARD,
            fg=TEXT_NEUTRAL_2,
            font=ui_font(8, "bold"),
            anchor="w",
        ).pack(fill="x")
        self.source_var = tk.StringVar(master=win, value=self.COPIES_CURRENT)
        for value, label in (
            (self.COPIES_CURRENT, "Copy current steps & settings / 复制当前步骤和设置"),
            (self.BLANK, "Blank plan (default settings, no steps) / 空白计划（默认参数、无步骤）"),
        ):
            tk.Radiobutton(
                inner,
                text=label,
                value=value,
                variable=self.source_var,
                bg=CARD,
                fg=INK,
                selectcolor=CARD,
                activebackground=CARD,
                activeforeground=INK,
                highlightthickness=0,
                bd=0,
                font=ui_font(9),
                anchor="w",
                takefocus=0,
                cursor="hand2",
            ).pack(fill="x", pady=(s(5), 0))

        self.error_var = tk.StringVar(master=win, value="")
        tk.Label(
            inner,
            textvariable=self.error_var,
            bg=CARD,
            fg=DANGER,
            font=ui_font(9),
            anchor="w",
            justify="left",
            wraplength=s(360),
        ).pack(fill="x", pady=(s(8), 0))

        actions = tk.Frame(inner, bg=CARD)
        actions.pack(fill="x", pady=(s(10), 0))
        self.create_btn = HoverButton(
            actions,
            text="Create archive / 创建存档",
            command=self.submit,
            bg=PRIMARY,
            hover_bg=PRIMARY_HOVER,
            fg=TEXT_ON_PRIMARY,
            disabled_bg=PRIMARY_DISABLED_BG,
            disabled_fg=PRIMARY_DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(14),
            pady=s(8),
        )
        self.create_btn.pack(side="right")
        self.cancel_btn = HoverButton(
            actions,
            text="Cancel / 取消",
            command=self.close,
            bg=CARD,
            hover_bg=SOFT_NEUTRAL_BG,
            fg=MUTED,
            hover_fg=INK,
            disabled_bg=CARD,
            disabled_fg=DISABLED_FG_SOFT,
            font=ui_font(9, "bold"),
            padx=s(12),
            pady=s(8),
        )
        self.cancel_btn.pack(side="right", padx=(0, s(8)))

        win.bind("<Escape>", lambda _e: self.close())
        win.bind("<Return>", lambda _e: self.submit())

        # Centre over the main window.
        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        rx, ry = app.root.winfo_rootx(), app.root.winfo_rooty()
        rw, rh = app.root.winfo_width(), app.root.winfo_height()
        x = max(0, rx + (rw - w) // 2)
        y = max(0, ry + (rh - h) // 2)
        win.geometry(f"+{x}+{y}")
        win.deiconify()
        try:
            win.grab_set()
            win.focus_force()
        except tk.TclError:
            pass
        self.entry.focus_set()
        self.entry.select_range(0, "end")

    def _suggest_name(self) -> str:
        index = 1
        while self.app.profiles.has(f"Plan {index}"):
            index += 1
        return f"Plan {index}"

    def _set_error(self, message: str) -> None:
        if not self.done:
            self.error_var.set(message)

    def submit(self) -> None:
        """Validate the name and create the archive; keep the window open on errors."""
        if self.done or self._submitting:
            return
        clean = normalize_profile_name(self.name_var.get())
        if clean is None:
            self._set_error(
                "Please enter a name (not empty, no control characters). "
                "/ 请输入名称（不能为空，也不能包含控制字符）。"
            )
            self.entry.focus_set()
            return
        if self.app.profiles.has(clean):
            self._set_error(f"“{clean}” already exists — choose another name. / “{clean}”已存在，请换一个名称。")
            self.entry.focus_set()
            self.entry.select_range(0, "end")
            return

        source = self.source_var.get()
        self._submitting = True
        try:
            ok, result = self.app.create_profile(clean, source=source)
        finally:
            self._submitting = False
        if not ok:
            self._set_error(result)
            self.entry.focus_set()
            return

        self.done = True
        self._release_grab()
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.app._on_new_archive_created(result, source)

    def close(self) -> None:
        """Close the window without creating anything."""
        if self.done:
            return
        self.done = True
        self._release_grab()
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        if self.app.new_archive_dialog is self:
            self.app.new_archive_dialog = None

    def _release_grab(self) -> None:
        try:
            self.window.grab_release()
        except tk.TclError:
            pass


# --------------------------------------------------------------------------- #
# Main application
# --------------------------------------------------------------------------- #


class MouseClickerApp:
    def __init__(
        self,
        root: tk.Tk,
        *,
        config_file: Path | None = None,
        profiles_file: Path | None = None,
        click_fn: Callable[[int, int], bool] | None = None,
    ) -> None:
        self.root = root
        self.config_file = Path(config_file) if config_file else default_config_path()
        self.profiles_file = (
            Path(profiles_file) if profiles_file else self.config_file.with_name("profiles.json")
        )
        self.click_fn = click_fn or left_click

        # State
        self.rows: list[StepRow] = []
        self.setting_entries: list[tk.Entry] = []
        self.setting_vars: dict[str, tk.StringVar] = {}
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.run_state = "idle"  # idle | countdown | running
        self.stop_requested = False
        self.pick: dict | None = None
        self.pick_seq = 0
        self.detail_mode = "summary"  # summary | fixed
        self._ui_ready = False
        self._closing = False
        self._save_job: str | None = None
        self._poll_job: str | None = None
        self._scroll_sync_pending = False
        self._vsb_visible = True
        self._wrap_width = -1
        self.new_archive_dialog: NewArchiveDialog | None = None
        self._prev_f8 = key_down(VK_F8) if IS_WINDOWS else False
        self._prev_f9 = key_down(VK_F9) if IS_WINDOWS else False

        self._pick_font_family()
        self.scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        self._screen_w = int(self.root.winfo_screenwidth())
        self._screen_h = int(self.root.winfo_screenheight())
        self._win_rect = self._configure_window()
        self._config = self._load_config()
        self._apply_ttk_styles()
        self.profiles = ProfileStore(self.profiles_file)

        self._build_ui()

        for raw in self._config.get("steps", []):
            if isinstance(raw, dict):
                self._create_row(raw, repack=False)
        self._relayout_rows()
        self._ui_ready = True
        self._go_ready()

        self.root.bind("<Escape>", self._on_escape)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self._poll_job = self.root.after(25, self._poll)

    # ------------------------------------------------------------------ #
    # Scaling / window
    # ------------------------------------------------------------------ #

    def s(self, px: float) -> int:
        return int(round(px * self.scale))

    def _pick_font_family(self) -> None:
        global FONT_FAMILY
        try:
            families = set(tkfont.families(self.root))
        except tk.TclError:
            families = set()
        for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial"):
            if name in families:
                FONT_FAMILY = name
                return

    def _configure_window(self) -> tuple[int, int, int, int]:
        s = self.s
        sw, sh = self._screen_w, self._screen_h
        self.root.title("Mouse Clicker / 鼠标点击助手")
        self.root.configure(bg=BG)

        width = min(s(1010), max(s(720), sw - s(32)))
        height = min(s(690), max(s(520), sh - s(92)))
        x = max(0, (sw - width) // 2)
        y = max(0, min((sh - s(48) - height) // 2, sh - height - s(48)))
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(min(s(900), width), min(s(600), height))

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self._apply_ttk_styles()
        return (x, y, width, height)

    def _apply_ttk_styles(self) -> None:
        """Colour the ttk widgets to match the palette."""
        s = self.s
        style = ttk.Style(self.root)
        style.configure(
            "Click.Vertical.TScrollbar",
            gripcount=0,
            background=SCROLLBAR_BG,
            darkcolor=SCROLLBAR_BG,
            lightcolor=SCROLLBAR_BG,
            troughcolor=SCROLLBAR_TROUGH,
            bordercolor=SCROLLBAR_TROUGH,
            arrowcolor=SCROLLBAR_ARROW,
            arrowsize=s(10),
            relief="flat",
            borderwidth=0,
        )
        style.map("Click.Vertical.TScrollbar", background=[("active", SCROLLBAR_HOVER)])
        style.configure(
            "Archive.TCombobox",
            font=ui_font(9),
            padding=s(3),
            fieldbackground=COMBO_BG,
            background=COMBO_BG,
            foreground=INK,
            arrowcolor=TEXT_NEUTRAL_2,
            bordercolor=BORDER_STRONG,
            lightcolor=BORDER_STRONG,
            darkcolor=BORDER_STRONG,
        )
        style.map(
            "Archive.TCombobox",
            fieldbackground=[("readonly", COMBO_BG), ("disabled", COMBO_DISABLED_BG)],
            foreground=[("readonly", INK), ("disabled", MUTED)],
            selectbackground=[("readonly", COMBO_BG)],
            selectforeground=[("readonly", INK)],
        )
        for option, value in (
            ("*TCombobox*Listbox.font", ui_font(9)),
            ("*TCombobox*Listbox.background", CARD),
            ("*TCombobox*Listbox.foreground", INK),
            ("*TCombobox*Listbox.selectBackground", PRIMARY_SOFT),
            ("*TCombobox*Listbox.selectForeground", INK),
        ):
            self.root.option_add(option, value)

    def _make_icon(self) -> None:
        """Small generated target icon (rounded blue tile with a white bullseye)."""
        size = 32
        img = tk.PhotoImage(master=self.root, width=size, height=size)
        radius = 7.0
        for py in range(size):
            for px in range(size):
                fx, fy = px + 0.5, py + 0.5
                # Rounded square mask (2 px margin).
                cx = min(max(fx, 2.0 + radius), 30.0 - radius)
                cy = min(max(fy, 2.0 + radius), 30.0 - radius)
                if (fx - cx) ** 2 + (fy - cy) ** 2 > radius * radius:
                    continue
                color = ICON_BG
                distance = math.hypot(fx - 16.0, fy - 16.0)
                if 6.4 <= distance <= 9.0 or distance <= 2.6:
                    color = ICON_FG
                img.put(color, (px, py))
        self._icon = img
        try:
            self.root.iconphoto(True, img)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ #
    # Config
    # ------------------------------------------------------------------ #

    def _default_steps(self) -> list[dict[str, str]]:
        """First-run sample points placed beside the app window when possible."""
        sw, sh = self._screen_w, self._screen_h
        wx, wy, ww, wh = self._win_rect
        ty = wy + int(wh * 0.42)
        candidates = [wx - self.s(80), wx + ww + self.s(80), wx - self.s(170), wx + ww + self.s(170)]
        safe: list[int] = []
        for cx in candidates:
            if not (12 <= cx <= sw - 12):
                continue
            if not (12 <= ty <= sh - 70):
                continue
            if wx - 6 <= cx <= wx + ww + 6:
                continue
            if cx not in safe:
                safe.append(cx)
        coords = safe[:2] if len(safe) >= 2 else [None, None]
        steps: list[dict[str, str]] = []
        for cx in coords:
            steps.append(
                {
                    "x": "" if cx is None else str(cx),
                    "y": "" if cx is None else str(ty),
                    "clicks": "1",
                    "wait": "1.5",
                }
            )
        return steps

    def _default_config(self) -> dict:
        return {
            "loops": "1",
            "start_delay": "3.0",
            "click_gap": "0.08",
            "loop_gap": "0.0",
            "steps": self._default_steps(),
        }

    def _load_config(self) -> dict:
        cfg = self._default_config()
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return cfg
        if not isinstance(data, dict):
            return cfg

        for key in ("loops", "start_delay", "click_gap", "loop_gap"):
            value = data.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                cfg[key] = str(value)

        if isinstance(data.get("steps"), list):
            cfg["steps"] = sanitize_steps(data["steps"])
        return cfg

    def _collect_config(self) -> dict:
        return {
            "loops": self.setting_vars["loops"].get(),
            "start_delay": self.setting_vars["start_delay"].get(),
            "click_gap": self.setting_vars["click_gap"].get(),
            "loop_gap": self.setting_vars["loop_gap"].get(),
            "steps": [row.as_raw() for row in self.rows],
        }

    def _write_config(self) -> None:
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            temp = self.config_file.with_suffix(self.config_file.suffix + ".tmp")
            temp.write_text(json.dumps(self._collect_config(), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.config_file)
        except OSError:
            pass  # auto-save must never interrupt clicking

    def _schedule_save(self) -> None:
        if not self._ui_ready or self._closing:
            return
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except tk.TclError:
                pass
        self._save_job = self.root.after(500, self._run_scheduled_save)

    def _run_scheduled_save(self) -> None:
        self._save_job = None
        self._write_config()

    def _save_now(self) -> None:
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except tk.TclError:
                pass
            self._save_job = None
        self._write_config()

    # ------------------------------------------------------------------ #
    # UI construction
    # ------------------------------------------------------------------ #

    def _build_ui(self) -> None:
        self.status_var = tk.StringVar(master=self.root, value=READY_TEXT)
        self.detail_var = tk.StringVar(master=self.root, value="")
        self.badge_var = tk.StringVar(master=self.root, value=READY_BADGE)

        self._make_icon()
        self._build_header()

        self.main = tk.Frame(self.root, bg=BG)
        self.main.pack(fill="both", expand=True, padx=self.s(24), pady=(self.s(16), self.s(16)))
        self._build_settings_card()
        self._build_sequence_card()
        self._build_bottom_bar()

    def _build_header(self) -> None:
        s = self.s
        header = tk.Frame(self.root, bg=HEADER_BG)
        header.pack(fill="x")

        inner = tk.Frame(header, bg=HEADER_BG)
        inner.pack(fill="x", padx=s(24), pady=(s(15), s(12)))

        left = tk.Frame(inner, bg=HEADER_BG)
        left.pack(side="left", fill="y")
        tk.Label(
            left,
            text="DESKTOP AUTOMATION / 桌面自动化",
            bg=HEADER_BG,
            fg=HEADER_EYEBROW,
            font=ui_font(8, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="Mouse Clicker / 鼠标点击助手",
            bg=HEADER_BG,
            fg=HEADER_TITLE,
            font=ui_font(20, "bold"),
        ).pack(anchor="w", pady=(s(3), 0))
        tk.Label(
            left,
            text="Move → Click → Wait → Repeat, in the exact order you set / 按你设定的顺序：移动 → 点击 → 等待 → 循环",
            bg=HEADER_BG,
            fg=HEADER_SUB,
            font=ui_font(9),
        ).pack(anchor="w", pady=(s(3), 0))

        right = tk.Frame(inner, bg=HEADER_BG)
        right.pack(side="right", anchor="center")

        badge = tk.Frame(
            right, bg=BADGE_BG, highlightbackground=BADGE_BORDER, highlightthickness=s(1)
        )
        badge.pack(anchor="e")
        dot_size = s(8)
        self.badge_dot = tk.Canvas(
            badge,
            width=dot_size,
            height=dot_size,
            bg=BADGE_BG,
            highlightthickness=0,
            bd=0,
        )
        self.badge_dot.pack(side="left", padx=(s(11), s(6)), pady=s(7))
        self.badge_dot_id = self.badge_dot.create_oval(0, 0, dot_size, dot_size, fill=BADGE_GRAY, outline="")
        tk.Label(
            badge,
            textvariable=self.badge_var,
            bg=BADGE_BG,
            fg=BADGE_TEXT,
            font=ui_font(9, "bold"),
        ).pack(side="left", padx=(0, s(12)))

        tk.Label(
            right,
            text="F8  Start / 开始      F9  Stop / 停止",
            bg=HEADER_BG,
            fg=HEADER_HINT,
            font=ui_font(8),
        ).pack(anchor="e", pady=(s(8), 0))

        # Hairline that separates the header from the page.
        tk.Frame(self.root, bg=BORDER, height=s(1)).pack(fill="x")

    def _build_settings_card(self) -> None:
        s = self.s
        card = tk.Frame(self.main, bg=CARD, highlightbackground=BORDER, highlightthickness=s(UI_BORDER))
        card.pack(fill="x")
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=s(14), pady=s(10))

        for column in range(len(SETTING_FIELDS)):
            inner.grid_columnconfigure(column, weight=1, uniform="settings")

        for index, (key, label_text) in enumerate(SETTING_FIELDS):
            field = tk.Frame(inner, bg=CARD)
            field.grid(
                row=0,
                column=index,
                sticky="ew",
                padx=(0 if index == 0 else s(8), 0 if index == len(SETTING_FIELDS) - 1 else s(8)),
            )
            tk.Label(
                field,
                text=label_text,
                bg=CARD,
                fg=TEXT_NEUTRAL_2,
                font=ui_font(8, "bold"),
                anchor="w",
            ).pack(fill="x")
            var = tk.StringVar(master=self.root, value=str(self._config.get(key, "")))
            entry = self._make_entry(field, var, justify="left")
            entry.pack(fill="x", pady=(s(4), 0), ipady=s(4))
            self.setting_vars[key] = var
            self.setting_entries.append(entry)
            self._track_var(var)

    def _configure_step_columns(self, frame: tk.Frame) -> None:
        s = self.s
        frame.grid_columnconfigure(0, minsize=s(44), weight=0)
        for column in (1, 2, 3, 4):
            frame.grid_columnconfigure(column, weight=1, uniform="stepfield")
        for column, minsize in ((5, 132), (6, 28), (7, 28), (8, 30)):
            frame.grid_columnconfigure(column, minsize=s(minsize), weight=0)

    def _make_entry(self, parent: tk.Misc, var: tk.StringVar, justify: str = "center") -> tk.Entry:
        s = self.s
        return tk.Entry(
            parent,
            textvariable=var,
            font=ui_font(10),
            bg=FIELD_BG,
            fg=INK,
            disabledbackground=DISABLED_BG,
            disabledforeground=MUTED,
            relief="flat",
            bd=0,
            highlightthickness=s(1),
            highlightbackground=BORDER_STRONG,
            highlightcolor=PRIMARY,
            insertbackground=INK,
            justify=justify,
            width=6,
        )

    def _track_var(self, var: tk.StringVar) -> None:
        var.trace_add("write", self._on_any_var_changed)

    def _build_sequence_card(self) -> None:
        s = self.s
        self.seq_card = tk.Frame(
            self.main, bg=CARD, highlightbackground=BORDER, highlightthickness=s(UI_BORDER)
        )
        self.seq_card.pack(fill="both", expand=True, pady=(s(10), s(10)))

        top = tk.Frame(self.seq_card, bg=CARD)
        top.pack(fill="x", padx=s(14), pady=(s(10), s(6)))
        titles = tk.Frame(top, bg=CARD)
        titles.pack(side="left", fill="x", expand=True)
        tk.Label(titles, text="CLICK SEQUENCE / 点击步骤", bg=CARD, fg=INK, font=ui_font(11, "bold")).pack(anchor="w")
        tk.Label(
            titles,
            text="Steps run in order; no wait after the final click. / 按顺序执行；最后一次点击后不再等待。",
            bg=CARD,
            fg=MUTED,
            font=ui_font(9),
        ).pack(anchor="w", pady=(s(1), 0))

        actions = tk.Frame(top, bg=CARD)
        actions.pack(side="right", anchor="center")
        self.add_btn = HoverButton(
            actions,
            text="+ Add step / 添加步骤",
            command=self.add_row,
            bg=PRIMARY_SOFT,
            hover_bg=PRIMARY_SOFT_HOVER,
            fg=PRIMARY,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(12),
            pady=s(6),
        )
        self.add_btn.pack(side="right")
        self.clear_btn = HoverButton(
            actions,
            text="Clear / 清空",
            command=self.clear_rows,
            bg=CARD,
            hover_bg=SOFT_NEUTRAL_BG,
            fg=MUTED,
            hover_fg=DANGER,
            disabled_bg=CARD,
            disabled_fg=DISABLED_FG_SOFT,
            font=ui_font(9, "bold"),
            padx=s(10),
            pady=s(6),
        )
        self.clear_btn.pack(side="right", padx=(0, s(6)))

        self.grid_btn = HoverButton(
            actions,
            text="⊞ XY grid / 网格选点",
            command=self.start_grid_new,
            bg=SUCCESS_SOFT,
            hover_bg=SUCCESS_SOFT_HOVER,
            fg=SUCCESS,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(12),
            pady=s(6),
        )
        self.grid_btn.pack(side="right", padx=(0, s(6)))

        self._build_archive_bar()

        # Table header and canvas live in one grid so they stay aligned even
        # when the vertical scrollbar appears or disappears.
        self.step_area = tk.Frame(self.seq_card, bg=CARD)
        self.step_area.pack(fill="both", expand=True, padx=(s(14), s(4)), pady=(0, s(8)))
        self.step_area.grid_columnconfigure(0, weight=1)
        self.step_area.grid_rowconfigure(1, weight=1)

        self.table_header = tk.Frame(self.step_area, bg=CARD)
        self.table_header.grid(row=0, column=0, sticky="ew")
        self._configure_step_columns(self.table_header)
        header_cells = [
            ("#", 0, (s(8), 0), "w", 1),
            ("X (PX)", 1, (s(5), s(5)), "center", 1),
            ("Y (PX)", 2, (s(5), s(5)), "center", 1),
            ("CLICKS / 次数", 3, (s(5), s(5)), "center", 1),
            ("WAIT AFTER (s) / 之后等待", 4, (s(5), s(5)), "center", 1),
            ("PICK / 拾取", 5, (s(8), s(2)), "center", 1),
            ("ORDER / 操作", 6, (s(1), s(1)), "center", 3),
        ]
        for text, column, padx, anchor, span in header_cells:
            tk.Label(
                self.table_header,
                text=text,
                bg=CARD,
                fg=MUTED,
                font=ui_font(8, "bold"),
                anchor=anchor,
            ).grid(
                row=0,
                column=column,
                columnspan=span,
                sticky="w" if anchor == "w" else "ew",
                padx=padx,
                pady=(0, s(4)),
            )

        self.canvas = tk.Canvas(
            self.step_area,
            bg=CARD,
            bd=0,
            highlightthickness=0,
            yscrollincrement=s(18),
        )
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.vsb = ttk.Scrollbar(
            self.step_area,
            orient="vertical",
            command=self.canvas.yview,
            style="Click.Vertical.TScrollbar",
        )
        self.vsb.grid(row=0, column=1, rowspan=2, sticky="ns", padx=(s(2), 0))
        self.canvas.configure(yscrollcommand=self.vsb.set)

        self.inner = tk.Frame(self.canvas, bg=CARD)
        self.inner_window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        self.placeholder = tk.Label(
            self.inner,
            text=(
                "No click steps yet / 还没有点击步骤\n"
                "Click “+ Add step / 添加步骤” or “⊞ XY grid / 网格选点” to pick a point on the transparent grid.\n"
                "点击“+ Add step / 添加步骤”或“⊞ XY grid / 网格选点”，在透明坐标网格上点选点击位置。"
            ),
            bg=CARD,
            fg=MUTED,
            font=ui_font(10),
            justify="center",
        )

    # ------------------------------------------------------------------ #
    # Click-step archive (save / load / delete named presets)
    # ------------------------------------------------------------------ #

    def _build_archive_bar(self) -> None:
        s = self.s
        bar = tk.Frame(
            self.seq_card, bg=BAR_BG, highlightbackground=BORDER, highlightthickness=s(1)
        )
        bar.pack(fill="x", padx=s(14), pady=(0, s(8)))

        inner = tk.Frame(bar, bg=BAR_BG)
        inner.pack(fill="x", padx=s(10), pady=s(7))

        tk.Label(
            inner,
            text="ARCHIVE / 存档",
            bg=BAR_BG,
            fg=TEXT_NEUTRAL_2,
            font=ui_font(8, "bold"),
        ).pack(side="left", padx=(s(2), s(8)))

        self.archive_var = tk.StringVar(master=self.root, value="")
        self.archive_box = ttk.Combobox(
            inner,
            textvariable=self.archive_var,
            state="readonly",
            width=20,
            font=ui_font(9),
            style="Archive.TCombobox",
        )
        self.archive_box.pack(side="left")
        self.archive_box.bind("<<ComboboxSelected>>", self._on_archive_selected)

        self.new_arch_btn = HoverButton(
            inner,
            text="+ New / 新建",
            command=self._on_new_profile,
            bg=SOFT_NEUTRAL_BG,
            hover_bg=SOFT_NEUTRAL_HOVER,
            fg=TEXT_NEUTRAL,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(10),
            pady=s(4),
        )
        self.new_arch_btn.pack(side="left", padx=(s(8), 0))

        self.save_arch_btn = HoverButton(
            inner,
            text="Save / 保存",
            command=self._on_save_profile,
            bg=PRIMARY_SOFT,
            hover_bg=PRIMARY_SOFT_HOVER,
            fg=PRIMARY,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(10),
            pady=s(4),
        )
        self.save_arch_btn.pack(side="left", padx=(s(6), 0))

        self.load_arch_btn = HoverButton(
            inner,
            text="Load / 读取",
            command=self._on_load_profile,
            bg=SUCCESS_SOFT,
            hover_bg=SUCCESS_SOFT_HOVER,
            fg=SUCCESS,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(9, "bold"),
            padx=s(10),
            pady=s(4),
        )
        self.load_arch_btn.pack(side="left", padx=(s(6), 0))

        self.del_arch_btn = HoverButton(
            inner,
            text="Delete / 删除",
            command=self._on_delete_profile,
            bg=BAR_BG,
            hover_bg=DANGER_SOFT_HOVER,
            fg=MUTED,
            hover_fg=DANGER,
            disabled_bg=BAR_BG,
            disabled_fg=DISABLED_FG_SOFT,
            font=ui_font(9, "bold"),
            padx=s(8),
            pady=s(4),
        )
        self.del_arch_btn.pack(side="left", padx=(s(4), 0))

        self._refresh_archive_list(self.profiles.active)

    def _on_archive_selected(self, _event=None) -> None:
        if self._ui_ready:
            self._update_controls()

    def _refresh_archive_list(self, select: str | None = None) -> None:
        names = self.profiles.names()
        self.archive_box.configure(values=names)
        choices = [select] if select and select in names else []
        if not choices and self.profiles.active in names:
            choices = [self.profiles.active]
        if not choices and names:
            choices = [names[0]]
        self.archive_var.set(choices[0] if choices else "")
        if self._ui_ready:
            self._update_controls()

    def _archive_busy(self) -> bool:
        return self.run_state != "idle" or self.pick is not None or self._closing

    def _archive_feedback(self, text: str, color: str | None = None) -> None:
        if self._closing:
            return
        self.detail_mode = "fixed"
        self._set_detail(text, color or PRIMARY)

    def _apply_config_to_ui(self, config: dict) -> None:
        """Replace the visible settings and step rows with a saved archive."""
        for key in ARCHIVE_KEYS:
            value = config.get(key, ARCHIVE_DEFAULTS[key])
            self.setting_vars[key].set(str(value))
        for row in self.rows:
            row.destroy()
        self.rows.clear()
        for raw in config.get("steps", []):
            if isinstance(raw, dict):
                self._create_row(raw, repack=False)
        self._relayout_rows()
        self.canvas.yview_moveto(0.0)

    def create_profile(self, name: str, *, source: str = NewArchiveDialog.COPIES_CURRENT) -> tuple[bool, str]:
        """Create a new archive without overwriting an existing one.

        ``source`` is either the current steps & settings or a blank default plan.
        """
        if self._archive_busy():
            return False, "Stop the current run before creating an archive / 请先停止运行再新建存档"
        clean = normalize_profile_name(name)
        if clean is None:
            return False, "Archive name cannot be empty or contain control characters. / 存档名称不能为空，也不能包含控制字符。"
        if self.profiles.has(clean):
            return False, f"An archive named “{clean}” already exists — pick another name. / 已存在名为“{clean}”的存档，请换一个名称。"
        if source == NewArchiveDialog.BLANK:
            config = {
                "loops": ARCHIVE_DEFAULTS["loops"],
                "start_delay": ARCHIVE_DEFAULTS["start_delay"],
                "click_gap": ARCHIVE_DEFAULTS["click_gap"],
                "loop_gap": ARCHIVE_DEFAULTS["loop_gap"],
                "steps": [],
            }
        else:
            config = self._collect_config()
        ok, result = self.profiles.put(clean, config)
        if not ok:
            return False, result
        self._refresh_archive_list(result)
        if source == NewArchiveDialog.BLANK:
            self._apply_config_to_ui(self.profiles.get(result) or config)
            self._go_ready()
        self._save_now()
        return True, result

    def _new_archive_open(self) -> bool:
        dialog = getattr(self, "new_archive_dialog", None)
        return bool(dialog is not None and not dialog.done)

    def open_new_archive_window(self) -> "NewArchiveDialog | None":
        """Open (or raise) the modal new-archive window; None when busy."""
        if self._archive_busy():
            return None
        dialog = getattr(self, "new_archive_dialog", None)
        if dialog is not None and not dialog.done:
            try:
                dialog.window.lift()
                dialog.entry.focus_set()
            except tk.TclError:
                pass
            return dialog
        self.new_archive_dialog = NewArchiveDialog(self)
        return self.new_archive_dialog

    def _on_new_profile(self) -> None:
        if self._archive_busy():
            return
        self.open_new_archive_window()

    def _on_new_archive_created(self, name: str, source: str) -> None:
        self.new_archive_dialog = None
        if self._closing:
            return
        if source == NewArchiveDialog.BLANK:
            self._archive_feedback(f"Created blank archive “{name}” / 已新建空白存档“{name}”")
        else:
            self._archive_feedback(
                f"Created archive “{name}” from the current steps / 已用当前步骤新建存档“{name}”"
            )

    def save_profile(self, name: str) -> tuple[bool, str]:
        """Store the current steps + settings under ``name`` (creates or overwrites)."""
        if self._archive_busy():
            return False, "Stop the current run before saving / 请先停止运行再保存存档"
        clean = normalize_profile_name(name)
        if clean is None:
            return False, "Archive name is empty or invalid / 存档名称不能为空或包含无效字符"
        ok, result = self.profiles.put(clean, self._collect_config())
        if not ok:
            return False, result
        self._refresh_archive_list(result)
        return True, result

    def load_profile(self, name: str) -> tuple[bool, str]:
        """Replace the current steps + settings with the archive ``name``."""
        if self._archive_busy():
            return False, "Stop the current run before loading / 请先停止运行再读取存档"
        profile = self.profiles.get(name)
        if profile is None:
            return False, "Archive not found / 未找到该存档"
        self.profiles.set_active(name)
        self._refresh_archive_list(name)
        self._apply_config_to_ui(profile)
        self._go_ready()
        self._save_now()
        return True, name

    def delete_profile(self, name: str) -> tuple[bool, str]:
        """Remove the archive ``name`` from the archive file."""
        if self._archive_busy():
            return False, "Stop the current run before deleting / 请先停止运行再删除存档"
        ok, result = self.profiles.remove(name)
        if not ok:
            return False, result
        self._refresh_archive_list(None)
        return True, result

    def _on_save_profile(self) -> None:
        if self._archive_busy():
            return
        current = self.archive_var.get().strip()
        raw = simpledialog.askstring(
            "Save archive / 保存存档",
            "Name this click-step archive / 请为这组点击步骤起个存档名称：",
            initialvalue=current,
            parent=self.root,
        )
        if raw is None:
            return
        clean = normalize_profile_name(raw)
        if clean is None:
            messagebox.showwarning(
                "Archive name / 存档名称",
                "Archive name cannot be empty or contain control characters. "
                "/ 存档名称不能为空，也不能包含控制字符。",
                parent=self.root,
            )
            return
        if self.profiles.has(clean):
            if not messagebox.askokcancel(
                "Overwrite archive? / 覆盖存档？",
                f"Archive “{clean}” already exists. Overwrite it with the current steps and settings? "
                f"/ 存档“{clean}”已存在，是否用当前的步骤和参数覆盖？",
                parent=self.root,
                icon="warning",
            ):
                return
        ok, result = self.save_profile(clean)
        if not ok:
            messagebox.showerror("Save failed / 保存失败", result, parent=self.root)
            return
        self._archive_feedback(
            f"Saved archive “{result}” · {len(self.rows)} steps "
            f"/ 已保存存档“{result}” · {len(self.rows)} 个步骤"
        )

    def _on_load_profile(self) -> None:
        if self._archive_busy():
            return
        name = self.archive_var.get().strip()
        if not name:
            messagebox.showinfo(
                "Load archive / 读取存档",
                "No archive selected yet. Save one first with “Save / 保存”. "
                "/ 还没有可读取的存档，请先用“保存”创建一个。",
                parent=self.root,
            )
            return
        ok, result = self.load_profile(name)
        if not ok:
            messagebox.showerror("Load failed / 读取失败", result, parent=self.root)
            return
        self._archive_feedback(
            f"Loaded archive “{result}” · {len(self.rows)} steps "
            f"/ 已读取存档“{result}” · {len(self.rows)} 个步骤"
        )

    def _on_delete_profile(self) -> None:
        if self._archive_busy():
            return
        name = self.archive_var.get().strip()
        if not name:
            return
        if not messagebox.askokcancel(
            "Delete archive? / 删除存档？",
            f"Delete archive “{name}”? The steps currently on screen stay as they are. "
            f"/ 删除存档“{name}”？当前界面上的步骤不会改变。",
            parent=self.root,
            icon="warning",
        ):
            return
        ok, result = self.delete_profile(name)
        if not ok:
            messagebox.showerror("Delete failed / 删除失败", result, parent=self.root)
            return
        self._archive_feedback(f"Deleted archive “{result}” / 已删除存档“{result}”", MUTED)

    def _build_bottom_bar(self) -> None:
        s = self.s
        bottom = tk.Frame(self.main, bg=BG)
        bottom.pack(fill="x")

        self.status_card = tk.Frame(
            bottom, bg=CARD, highlightbackground=BORDER, highlightthickness=s(UI_BORDER)
        )
        inner = tk.Frame(self.status_card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=s(14), pady=s(9))

        self.status_label = tk.Label(
            inner,
            textvariable=self.status_var,
            bg=CARD,
            fg=INK,
            font=ui_font(10, "bold"),
            anchor="w",
            justify="left",
        )
        self.status_label.pack(fill="x")
        self.detail_label = tk.Label(
            inner,
            textvariable=self.detail_var,
            bg=CARD,
            fg=MUTED,
            font=ui_font(9),
            anchor="w",
            justify="left",
        )
        self.detail_label.pack(fill="x", pady=(s(2), 0))
        self.status_card.bind("<Configure>", self._on_status_resize)

        actions = tk.Frame(bottom, bg=BG)
        actions.pack(side="right", fill="y", padx=(s(12), 0))

        self.start_btn = HoverButton(
            actions,
            text="▶  Start (F8) / 开始",
            command=self.start_run,
            bg=PRIMARY,
            hover_bg=PRIMARY_HOVER,
            fg=TEXT_ON_PRIMARY,
            disabled_bg=PRIMARY_DISABLED_BG,
            disabled_fg=PRIMARY_DISABLED_FG,
            font=ui_font(10, "bold"),
            padx=s(16),
            pady=s(10),
        )
        self.start_btn.pack(side="left", padx=(0, s(8)))
        self.stop_btn = HoverButton(
            actions,
            text="■  Stop (F9) / 停止",
            command=self.request_stop,
            bg=DANGER_SOFT,
            hover_bg=DANGER_SOFT_HOVER,
            fg=DANGER,
            hover_fg=DANGER_HOVER,
            disabled_bg=DISABLED_BG,
            disabled_fg=DISABLED_FG,
            font=ui_font(10, "bold"),
            padx=s(16),
            pady=s(10),
        )
        self.stop_btn.pack(side="left")

        # Pack the action buttons BEFORE the status card: pack hands out space in
        # packing order, so this guarantees the buttons never get squeezed out
        # when a long status message makes the card ask for more width.
        self.status_card.pack(side="left", fill="both", expand=True)

    # ------------------------------------------------------------------ #
    # Step rows
    # ------------------------------------------------------------------ #

    def _create_row(self, data: dict[str, str], *, repack: bool = True) -> StepRow:
        row = StepRow(self, data)
        self.rows.append(row)
        if repack:
            row.frame.pack(fill="x", padx=(0, self.s(2)), pady=(0, self.s(6)))
        return row

    def _relayout_rows(self) -> None:
        for row in self.rows:
            row.frame.pack_forget()
        for index, row in enumerate(self.rows, start=1):
            row.set_index(index)
            row.frame.pack(fill="x", padx=(0, self.s(2)), pady=(0, self.s(6)))
        if self.rows:
            self.placeholder.pack_forget()
        else:
            self.placeholder.pack(fill="x", pady=self.s(28))
        self._sync_scrollbar_later()

    def _on_inner_configure(self, _event=None) -> None:
        bbox = self.canvas.bbox("all")
        if bbox is not None:
            self.canvas.configure(scrollregion=bbox)
        self._sync_scrollbar_later()

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self.inner_window, width=event.width)
        self._sync_scrollbar_later()

    def _sync_scrollbar_later(self) -> None:
        if self._scroll_sync_pending or self._closing:
            return
        self._scroll_sync_pending = True
        self.root.after_idle(self._run_scroll_sync)

    def _run_scroll_sync(self) -> None:
        self._scroll_sync_pending = False
        if self._closing:
            return
        self._sync_scrollbar()

    def _sync_scrollbar(self) -> None:
        bbox = self.canvas.bbox("all")
        if bbox is None:
            return
        content_h = bbox[3] - bbox[1]
        view_h = self.canvas.winfo_height()
        needed = content_h > view_h + 1
        if needed and not self._vsb_visible:
            self.vsb.grid()
            self._vsb_visible = True
        elif not needed and self._vsb_visible:
            self.vsb.grid_remove()
            self._vsb_visible = False

    def _on_mousewheel(self, event) -> None:
        if self._closing or not hasattr(self, "canvas"):
            return
        x, y = event.x_root, event.y_root
        cx, cy = self.canvas.winfo_rootx(), self.canvas.winfo_rooty()
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        if not (cx <= x <= cx + cw and cy <= y <= cy + ch):
            return
        bbox = self.canvas.bbox("all")
        if bbox is None or (bbox[3] - bbox[1]) <= ch + 1:
            return
        steps = int(-event.delta / 120) if event.delta else 0
        if steps:
            self.canvas.yview_scroll(steps, "units")

    def _scroll_to_bottom(self) -> None:
        if self._closing:
            return
        self.root.update_idletasks()
        self._sync_scrollbar()
        self.canvas.yview_moveto(1.0)

    def add_row(self) -> None:
        if self.run_state != "idle" or self.pick is not None or self._closing:
            return
        if len(self.rows) >= MAX_STEPS:
            messagebox.showinfo(
                "Step limit / 步骤上限",
                f"A plan can contain at most {MAX_STEPS} steps. / 一个计划最多包含 {MAX_STEPS} 个步骤。",
                parent=self.root,
            )
            return

        x_default, y_default, wait_default = "", "", "1.0"
        if self.rows:
            last = self.rows[-1]
            try:
                last_x = int(last.x_var.get().strip())
                last_y = int(last.y_var.get().strip())
                x_default = str(min(self._screen_w - 12, last_x + self.s(80)))
                y_default = str(last_y)
            except ValueError:
                pass
            wait_default = last.wait_var.get().strip() or "1.0"

        row = self._create_row(
            {"x": x_default, "y": y_default, "clicks": "1", "wait": wait_default},
            repack=False,
        )
        self._relayout_rows()
        self._go_ready()
        self._save_now()
        self.root.after_idle(lambda r=row: self._focus_new_row(r))

    def _focus_new_row(self, row: StepRow) -> None:
        if self._closing:
            return
        self._scroll_to_bottom()
        if self.run_state == "idle" and self.pick is None and row in self.rows:
            row.entries[0].focus_set()
            row.entries[0].selection_range(0, "end")

    def delete_row(self, row: StepRow) -> None:
        if self.run_state != "idle" or self.pick is not None or row not in self.rows:
            return
        self.rows.remove(row)
        row.destroy()
        self._relayout_rows()
        self._go_ready()
        self._save_now()

    def move_row(self, row: StepRow, delta: int) -> None:
        if self.run_state != "idle" or self.pick is not None:
            return
        try:
            index = self.rows.index(row)
        except ValueError:
            return
        new_index = index + delta
        if not (0 <= new_index < len(self.rows)):
            return
        self.rows[index], self.rows[new_index] = self.rows[new_index], self.rows[index]
        self._relayout_rows()
        self._go_ready()
        self._save_now()

    def clear_rows(self) -> None:
        if self.run_state != "idle" or self.pick is not None or not self.rows:
            return
        if not messagebox.askokcancel(
            "Clear all steps? / 清空全部步骤？",
            "This removes every click step. The four settings above stay unchanged. "
            "/ 这会移除所有点击步骤，上方四个参数保持不变。",
            parent=self.root,
            icon="warning",
        ):
            return
        for row in self.rows:
            row.destroy()
        self.rows.clear()
        self._relayout_rows()
        self._go_ready()
        self._save_now()

    # ------------------------------------------------------------------ #
    # Status helpers
    # ------------------------------------------------------------------ #

    def _set_badge(self, text: str, color: str) -> None:
        self.badge_var.set(text)
        self.badge_dot.itemconfigure(self.badge_dot_id, fill=color)

    def _set_detail(self, text: str, color: str | None = None) -> None:
        self.detail_var.set(text)
        self.detail_label.configure(fg=color or MUTED)

    def _current_plan(self) -> ClickPlan | None:
        plan, _errors = build_plan(
            [row.as_raw() for row in self.rows],
            self.setting_vars["loops"].get(),
            self.setting_vars["start_delay"].get(),
            self.setting_vars["click_gap"].get(),
            self.setting_vars["loop_gap"].get(),
        )
        return plan

    def _refresh_summary_detail(self) -> None:
        self._set_detail(format_summary(self._current_plan()), MUTED)

    def _go_ready(self, status: str = READY_TEXT) -> None:
        if self._closing:
            return
        self._set_badge(READY_BADGE, BADGE_GRAY)
        self.status_var.set(status)
        self.detail_mode = "summary"
        self._refresh_summary_detail()
        self._update_controls()

    def _on_any_var_changed(self, *_args) -> None:
        if not self._ui_ready:
            return
        self._schedule_save()
        if self.run_state != "idle" or self.pick is not None:
            return
        self._go_ready()

    def _on_status_resize(self, event) -> None:
        width = max(self.s(220), event.width - self.s(30))
        if abs(width - self._wrap_width) > 2:
            self._wrap_width = width
            self.status_label.configure(wraplength=width)
            self.detail_label.configure(wraplength=width)

    # ------------------------------------------------------------------ #
    # Controls
    # ------------------------------------------------------------------ #

    def _set_editing_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for entry in self.setting_entries:
            entry.configure(state=state)
        for row in self.rows:
            row.set_editing(enabled)

    def _update_controls(self) -> None:
        idle = self.run_state == "idle"
        busy = self.run_state in ("countdown", "running")
        picking = self.pick is not None

        self.start_btn.set_enabled(idle)
        self.stop_btn.set_enabled((busy and not self.stop_requested) or (idle and picking))
        self.add_btn.set_enabled(idle and not picking)
        self.grid_btn.set_enabled(idle and not picking)
        self.clear_btn.set_enabled(idle and not picking and bool(self.rows))

        archive_ok = idle and not picking
        has_choice = bool(self.archive_var.get().strip())
        self.new_arch_btn.set_enabled(archive_ok)
        self.save_arch_btn.set_enabled(archive_ok)
        self.load_arch_btn.set_enabled(archive_ok and has_choice)
        self.del_arch_btn.set_enabled(archive_ok and has_choice)
        try:
            self.archive_box.configure(state="readonly" if archive_ok else "disabled")
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ #
    # XY grid picker
    # ------------------------------------------------------------------ #

    def start_pick(self, row: StepRow) -> None:
        """Open the XY grid overlay to set the coordinates of an existing step."""
        if self.run_state != "idle" or self.pick is not None or row not in self.rows or self._closing:
            return
        try:
            step_no = self.rows.index(row) + 1
        except ValueError:
            return
        self._begin_grid_pick(row=row, step_no=step_no)

    def start_grid_new(self) -> None:
        """Open the XY grid overlay and add the clicked point as a new step."""
        if self.run_state != "idle" or self.pick is not None or self._closing:
            return
        if len(self.rows) >= MAX_STEPS:
            messagebox.showinfo(
                "Step limit / 步骤上限",
                f"A plan can contain at most {MAX_STEPS} steps. / 一个计划最多包含 {MAX_STEPS} 个步骤。",
                parent=self.root,
            )
            return
        self._begin_grid_pick(row=None, step_no=len(self.rows) + 1)

    def _begin_grid_pick(self, *, row: StepRow | None, step_no: int) -> None:
        other_points: list[tuple[int, int, str]] = []
        for index, other in enumerate(self.rows, start=1):
            if other is row:
                continue
            try:
                px = int(other.x_var.get().strip())
                py = int(other.y_var.get().strip())
            except ValueError:
                continue
            other_points.append((px, py, f"{index:02d}"))

        self.pick_seq += 1
        seq = self.pick_seq
        self.pick = {
            "row": row,
            "seq": seq,
            "step_no": step_no,
            "is_new": row is None,
            "overlay": None,
            "prev_esc": key_down(VK_ESCAPE) if IS_WINDOWS else False,
        }
        self._set_editing_enabled(False)
        self._update_controls()
        self._set_badge("PICKING / 拾取中", BADGE_AMBER)
        if row is None:
            self.status_var.set(
                f"New step {step_no}: click the target point on the XY grid "
                f"/ 新增步骤 {step_no}：请在 XY 坐标网格上点击目标位置"
            )
        else:
            self.status_var.set(
                f"Picking step {step_no}: click the target point on the XY grid "
                f"/ 正在拾取步骤 {step_no}：请在 XY 坐标网格上点击目标位置"
            )
        self.detail_mode = "fixed"
        self._set_detail(
            "Grid ticks are real screen pixels. Right-click or Esc to cancel. "
            "/ 网格刻度为真实屏幕像素坐标；右键或 Esc 可取消。"
        )

        if row is None:
            title = f"XY GRID / XY 坐标网格  ·  New step {step_no} / 新步骤 {step_no}"
        else:
            title = f"XY GRID / XY 坐标网格  ·  Step {step_no} / 步骤 {step_no}"
        try:
            overlay = GridOverlay(
                self.root,
                title=title,
                existing_points=other_points,
                on_confirm=lambda x, y, s=seq: self._finish_pick((x, y), seq=s),
                on_cancel=lambda s=seq: self._cancel_pick(s),
                scale=self.scale,
            )
        except Exception as exc:  # pragma: no cover - depends on the desktop
            if self.pick is not None and self.pick["seq"] == seq:
                self.pick = None
                self._set_editing_enabled(True)
                self._go_ready()
            self.status_var.set("Could not open the XY grid / 无法打开 XY 坐标网格")
            self.detail_mode = "fixed"
            self._set_detail(f"XY grid failed to open / XY 坐标网格打开失败：{exc}", DANGER)
            return

        if self.pick is not None and self.pick["seq"] == seq:
            self.pick["overlay"] = overlay
        else:
            overlay.close()

    def _poll_pick(self) -> None:
        pick = self.pick
        if not pick:
            return
        esc = key_down(VK_ESCAPE) if IS_WINDOWS else False
        if esc and not pick["prev_esc"]:
            self._cancel_pick()
            return
        pick["prev_esc"] = esc

    def _finish_pick(
        self,
        coords: tuple[int, int] | None,
        *,
        seq: int | None = None,
    ) -> None:
        pick = self.pick
        if not pick:
            return
        if seq is not None and seq != pick["seq"]:
            return

        overlay: GridOverlay | None = pick.get("overlay")
        row: StepRow | None = pick.get("row")
        step_no = int(pick.get("step_no", 0))
        self.pick = None
        if overlay is not None:
            overlay.close()

        created: StepRow | None = None
        if coords is not None:
            x, y = int(coords[0]), int(coords[1])
            if row is not None:
                if row in self.rows:
                    row.x_var.set(str(x))
                    row.y_var.set(str(y))
            else:
                wait_default = ""
                if self.rows:
                    wait_default = self.rows[-1].wait_var.get().strip()
                created = self._create_row(
                    {"x": str(x), "y": str(y), "clicks": "1", "wait": wait_default or "1.0"}
                )
                self._relayout_rows()

        self._set_editing_enabled(True)
        self._go_ready()
        if coords is not None:
            x, y = int(coords[0]), int(coords[1])
            self.status_var.set(
                f"Captured ({x}, {y}) for step {step_no} / 已拾取步骤 {step_no} 的坐标 ({x}, {y})"
            )
            self._save_now()
            if created is not None:
                self.root.after_idle(lambda r=created: self._focus_new_row(r))
        else:
            self.status_var.set("Pick cancelled / 已取消拾取")

    def _cancel_pick(self, seq: int | None = None) -> None:
        if self.pick is None:
            return
        if seq is not None and seq != self.pick["seq"]:
            return
        self._finish_pick(None, seq=seq)

    # ------------------------------------------------------------------ #
    # Run control
    # ------------------------------------------------------------------ #

    def start_run(self) -> None:
        if self.run_state != "idle" or self._closing:
            return
        if self.pick is not None:
            self._cancel_pick()

        plan, errors = build_plan(
            [row.as_raw() for row in self.rows],
            self.setting_vars["loops"].get(),
            self.setting_vars["start_delay"].get(),
            self.setting_vars["click_gap"].get(),
            self.setting_vars["loop_gap"].get(),
        )
        if errors or plan is None:
            self._set_badge("CHECK / 请检查", BADGE_RED)
            self.status_var.set("Some settings need attention / 部分设置需要修正")
            self.detail_mode = "fixed"
            self._set_detail(errors[0] if errors else "Invalid settings / 设置无效", DANGER)
            extra = f"\n… and {len(errors) - 8} more / 另有 {len(errors) - 8} 项未显示" if len(errors) > 8 else ""
            messagebox.showerror(
                "Check the settings / 请检查设置",
                "\n".join(errors[:8]) + extra,
                parent=self.root,
            )
            return

        if plan.loops == 0:
            if not messagebox.askokcancel(
                "Unlimited rounds / 无限循环",
                "Loop count is 0, so clicking repeats until you press F9 or click Stop. "
                "/ 循环次数为 0，程序会持续点击，直到按 F9 或点击“停止”。\n\nContinue? / 是否继续？",
                parent=self.root,
                icon="warning",
            ):
                return

        self._save_now()
        self.stop_event = threading.Event()
        self.stop_requested = False
        self.run_state = "countdown"
        self.detail_mode = "summary"

        self._set_editing_enabled(False)
        self._update_controls()

        no_delay = plan.start_delay <= 0
        self._set_badge("RUNNING / 运行中" if no_delay else "STARTING / 准备中", BADGE_GREEN if no_delay else BADGE_AMBER)
        self.status_var.set("Starting now — get ready / 即将开始 — 请做好准备" if no_delay else "Starting — get ready / 正在启动 — 请做好准备")
        self._set_detail(
            "Move the cursor away from the target area. Press F9 or click Stop to cancel. "
            "/ 请将光标移开目标区域；按 F9 或点击“停止”可取消。",
            MUTED,
        )

        self.worker = threading.Thread(
            target=self._run_worker,
            args=(plan, self.stop_event),
            name="mouse-click-run",
            daemon=True,
        )
        self.worker.start()

    def _run_worker(self, plan: ClickPlan, stop_event: threading.Event) -> None:
        try:
            execute_plan(plan, stop_event, self.events.put, click_fn=self.click_fn)
        except Exception as exc:  # keep the UI from hanging if something unexpected happens
            self.events.put(
                {
                    "type": "finished",
                    "outcome": "error",
                    "clicks": 0,
                    "rounds": 0,
                    "elapsed": 0.0,
                    "error": f"Unexpected error / 意外错误：{exc}",
                }
            )

    def _apply_worker_state(self, event: dict) -> None:
        if self.run_state == "idle" or self.stop_requested or self._closing:
            return
        state = event.get("state")
        if self.run_state == "countdown" and state == "running":
            self.run_state = "running"
        self.status_var.set(str(event.get("status", "")))
        self._set_detail(str(event.get("detail", "")), MUTED)
        if state == "countdown":
            self._set_badge("STARTING / 准备中", BADGE_AMBER)
        elif state == "running":
            self._set_badge("RUNNING / 运行中", BADGE_GREEN)

    def _apply_worker_finished(self, event: dict) -> None:
        if self.run_state == "idle":
            return
        self.run_state = "idle"
        self.stop_requested = False
        self.stop_event = threading.Event()
        self.worker = None
        self._set_editing_enabled(True)
        self._update_controls()

        outcome = event.get("outcome")
        clicks = int(event.get("clicks", 0))
        rounds = int(event.get("rounds", 0))
        elapsed = float(event.get("elapsed", 0.0))
        clicks_en = "1 click" if clicks == 1 else f"{clicks} clicks"
        rounds_en = "1 round" if rounds == 1 else f"{rounds} rounds"

        if outcome == "completed":
            self._set_badge("DONE / 已完成", BADGE_GREEN)
            self.status_var.set(
                f"Finished: {clicks_en} in {rounds_en}, {elapsed:.1f} s "
                f"/ 已完成：{rounds} 轮共 {clicks} 次点击，用时 {elapsed:.1f} 秒"
            )
            self.detail_mode = "summary"
            self._refresh_summary_detail()
        elif outcome == "stopped":
            self._set_badge("STOPPED / 已停止", BADGE_AMBER)
            self.status_var.set(
                f"Stopped: {clicks_en} completed in {elapsed:.1f} s "
                f"/ 已停止：已完成 {clicks} 次点击，用时 {elapsed:.1f} 秒"
            )
            self.detail_mode = "summary"
            self._refresh_summary_detail()
        else:
            self._set_badge("ERROR / 出错", BADGE_RED)
            self.status_var.set(
                f"Stopped by an error after {clicks_en} / 出错停止，已完成 {clicks} 次点击"
            )
            self.detail_mode = "fixed"
            error = str(event.get("error") or "Unknown error / 未知错误")
            self._set_detail(error, DANGER)
            if event.get("block") == "elevation" and not is_user_admin():
                self.root.after(150, self._offer_admin_restart)

    def _offer_admin_restart(self) -> None:
        """Explain a UIPI block and offer to relaunch the app elevated."""
        if self._closing or self.run_state != "idle":
            return
        if messagebox.askyesno(
            "Run as administrator? / 以管理员身份运行？",
            "Windows blocked the click because the target window runs as administrator "
            "(elevated). The cursor moves, but the click cannot land.\n\n"
            "Restart this app as administrator and run the plan again?\n\n"
            "目标窗口以管理员身份运行，Windows 权限隔离会拦截模拟点击（光标会移动但点不生效）。\n\n"
            "是否以管理员身份重新启动本工具？",
            parent=self.root,
        ):
            if relaunch_as_admin():
                self._really_close()
            else:
                messagebox.showerror(
                    "Restart failed / 重启失败",
                    "Could not start an elevated copy. Close this app, then right-click "
                    "MouseClicker.exe and choose “Run as administrator”.\n\n"
                    "无法启动管理员实例。请关闭本工具，然后右键 MouseClicker.exe "
                    "选择“以管理员身份运行”。",
                    parent=self.root,
                )

    def request_stop(self) -> None:
        if self._closing:
            return
        if self.run_state == "idle":
            if self.pick is not None:
                self._cancel_pick()
            return
        if self.stop_requested:
            return
        self.stop_requested = True
        self.stop_event.set()
        self._set_badge("STOPPING / 停止中", BADGE_AMBER)
        self.status_var.set("Stopping — finishing the current action safely / 正在停止 — 正在安全结束当前操作")
        self.detail_mode = "fixed"
        self._set_detail(
            "Please wait a moment; the controls unlock as soon as the click cycle stops. "
            "/ 请稍候，点击循环停止后即可继续操作。",
            MUTED,
        )
        self._update_controls()

    def _on_escape(self, _event=None) -> None:
        if self.pick is not None:
            self._cancel_pick()
        elif self.run_state in ("countdown", "running"):
            self.request_stop()

    # ------------------------------------------------------------------ #
    # Polling loop: worker events, global hotkeys, cursor picker
    # ------------------------------------------------------------------ #

    def _poll(self) -> None:
        if self._closing:
            return
        self._drain_events()
        self._poll_hotkeys()
        self._poll_pick()
        if not self._closing:
            self._poll_job = self.root.after(25, self._poll)

    def _drain_events(self) -> None:
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event.get("type")
            if kind == "state":
                self._apply_worker_state(event)
            elif kind == "finished":
                self._apply_worker_finished(event)

    def _poll_hotkeys(self) -> None:
        if not IS_WINDOWS:
            return
        f8 = key_down(VK_F8)
        f9 = key_down(VK_F9)
        if f8 and not self._prev_f8:
            self._on_hotkey_start()
        if f9 and not self._prev_f9:
            self.request_stop()
        self._prev_f8 = f8
        self._prev_f9 = f9

    def _on_hotkey_start(self) -> None:
        if self.run_state == "idle" and self.pick is None and not self._new_archive_open():
            self.start_run()

    # ------------------------------------------------------------------ #
    # Closing
    # ------------------------------------------------------------------ #

    def _on_close(self) -> None:
        if self._closing:
            return
        worker_alive = self.worker is not None and self.worker.is_alive()
        if worker_alive and not self.stop_requested:
            if not messagebox.askokcancel(
                "Stop and exit? / 停止并退出？",
                "A click run is still in progress. Stop it and close the app? "
                "/ 当前仍在执行点击，是否停止并关闭程序？",
                parent=self.root,
                icon="warning",
            ):
                return
        if worker_alive:
            self.stop_event.set()
            self.stop_requested = True
            self._closing = True
            self._close_overlay()
            self.pick = None
            self.root.after(30, self._finish_close_when_idle, time.monotonic() + 3.0)
            return
        self._really_close()

    def _close_overlay(self) -> None:
        """Close the XY grid overlay, if one is open."""
        pick = self.pick
        if pick:
            overlay = pick.get("overlay")
            if overlay is not None:
                overlay.close()

    def _finish_close_when_idle(self, deadline: float) -> None:
        alive = self.worker is not None and self.worker.is_alive()
        if alive and time.monotonic() < deadline:
            self.root.after(30, self._finish_close_when_idle, deadline)
            return
        self._really_close()

    def _really_close(self) -> None:
        self._closing = True
        self._close_overlay()
        if self.pick is not None:
            self.pick = None
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None
        try:
            self._save_now()
        except tk.TclError:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main() -> None:
    if not IS_WINDOWS:
        print("Mouse Clicker runs on Windows only. / 鼠标点击助手仅支持 Windows。")
        raise SystemExit(1)
    enable_dpi_awareness()
    root = tk.Tk()
    MouseClickerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
