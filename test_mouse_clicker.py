#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automated tests for Mouse Clicker / 鼠标点击助手自动化测试."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

import mouse_clicker as mc


def step(x: int, y: int, clicks: int = 1, wait: float = 0.0) -> mc.ClickStep:
    return mc.ClickStep(x=x, y=y, clicks=clicks, wait_after=wait)


def make_plan(
    steps: list[mc.ClickStep],
    *,
    loops: int = 1,
    start_delay: float = 0.0,
    click_gap: float = 0.0,
    loop_gap: float = 0.0,
) -> mc.ClickPlan:
    return mc.ClickPlan(
        steps=tuple(steps),
        loops=loops,
        start_delay=start_delay,
        click_gap=click_gap,
        loop_gap=loop_gap,
    )


class ValidationTests(unittest.TestCase):
    def test_valid_plan_fields_and_totals(self) -> None:
        raw = [
            {"x": "100", "y": "-50", "clicks": "2", "wait": "1.5"},
            {"x": "300", "y": "400", "clicks": "1", "wait": "0"},
        ]
        plan, errors = mc.build_plan(raw, "3", "2.5", "0.08", "0")
        self.assertEqual(errors, [])
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.steps[0], mc.ClickStep(100, -50, 2, 1.5))
        self.assertEqual(plan.steps[1], mc.ClickStep(300, 400, 1, 0.0))
        self.assertEqual(plan.loops, 3)
        self.assertEqual(plan.start_delay, 2.5)
        self.assertEqual(plan.click_gap, 0.08)
        self.assertEqual(plan.loop_gap, 0.0)
        self.assertEqual(plan.clicks_per_loop, 3)
        self.assertEqual(plan.planned_total_clicks, 9)

    def test_zero_loops_means_unlimited(self) -> None:
        raw = [{"x": "1", "y": "2", "clicks": "1", "wait": "0"}]
        plan, errors = mc.build_plan(raw, "0", "0", "0", "0")
        self.assertEqual(errors, [])
        assert plan is not None
        self.assertEqual(plan.loops, 0)
        self.assertIsNone(plan.planned_total_clicks)

    def test_empty_steps_is_rejected(self) -> None:
        plan, errors = mc.build_plan([], "1", "0", "0", "0")
        self.assertIsNone(plan)
        self.assertEqual(len(errors), 1)
        self.assertIn("Add at least one click step", errors[0])
        self.assertIn("请至少添加一个点击步骤", errors[0])

    def test_invalid_values_are_reported_bilingually(self) -> None:
        raw = [{"x": "abc", "y": "1.5", "clicks": "0", "wait": "-1"}]
        plan, errors = mc.build_plan(raw, "-1", "x", "-0.1", "nan")
        self.assertIsNone(plan)
        self.assertEqual(len(errors), 8, errors)
        joined = "\n".join(errors)
        self.assertIn("Step 1 X", joined)
        self.assertIn("步骤 1 的 X", joined)
        self.assertIn("Loop count", joined)
        self.assertIn("循环次数", joined)
        self.assertTrue(all(" / " in e or "/ " in e for e in errors))

    def test_out_of_range_and_text_values_are_rejected(self) -> None:
        raw = [{"x": "100001", "y": "abc", "clicks": "1.0", "wait": "1e9"}]
        plan, errors = mc.build_plan(raw, "1000001", "1e9", "61", "-1")
        self.assertIsNone(plan)
        self.assertEqual(len(errors), 8, errors)


class SummaryTests(unittest.TestCase):
    def test_finite_summary(self) -> None:
        plan = make_plan([step(0, 0, 2), step(1, 1, 1)], loops=4)
        text = mc.format_summary(plan)
        self.assertIn("2 steps", text)
        self.assertIn("3 clicks per round", text)
        self.assertIn("4 rounds", text)
        self.assertIn("12 clicks", text)
        self.assertIn("共 12 次点击", text)

    def test_unlimited_and_incomplete_summary(self) -> None:
        plan = make_plan([step(0, 0, 1)], loops=0)
        text = mc.format_summary(plan)
        self.assertIn("unlimited rounds", text)
        self.assertIn("无限循环", text)
        self.assertIn("Complete the settings", mc.format_summary(None))


class EngineTests(unittest.TestCase):
    def run_plan(self, plan, stop_event=None, click_fn=None):
        calls: list[tuple[int, int]] = []
        events: list[dict] = []
        if click_fn is None:
            def click_fn(x: int, y: int) -> bool:
                calls.append((x, y))
                return True
        else:
            original = click_fn

            def click_fn(x: int, y: int) -> bool:
                calls.append((x, y))
                return original(x, y)

        stop = stop_event or threading.Event()
        result = mc.execute_plan(plan, stop, events.append, click_fn=click_fn)
        return result, events, calls

    def test_order_clicks_rounds_and_totals(self) -> None:
        plan = make_plan([step(10, 20, 1, 0.01), step(30, 40, 2, 0.01)], loops=2)
        result, events, calls = self.run_plan(plan)
        self.assertEqual(calls, [(10, 20), (30, 40), (30, 40), (10, 20), (30, 40), (30, 40)])
        self.assertEqual(result["outcome"], "completed")
        self.assertEqual(result["clicks"], 6)
        self.assertEqual(result["rounds"], 2)
        self.assertEqual(events[-1]["outcome"], "completed")
        statuses = [e for e in events if e["type"] == "state"]
        self.assertTrue(any("Round 1/2" in e["status"] and "第 1/2 轮" in e["status"] for e in statuses))
        self.assertTrue(any("Round 2/2" in e["status"] and "第 2/2 轮" in e["status"] for e in statuses))

    def test_final_wait_after_last_click_is_skipped(self) -> None:
        plan = make_plan([step(1, 2, 1, 5.0)], loops=1, start_delay=0.0)
        started = time.monotonic()
        result, _events, calls = self.run_plan(plan)
        duration = time.monotonic() - started
        self.assertEqual(result["outcome"], "completed")
        self.assertEqual(calls, [(1, 2)])
        self.assertLess(duration, 1.5, "the 5 s wait after the very last click must be skipped")

    def test_click_gap_step_wait_and_loop_gap_are_applied(self) -> None:
        # Drive the engine with a fake clock and event so the timing checks are
        # exact and never depend on OS timer granularity (CI runners can wake a
        # short wait one clock tick early).
        now = [1000.0]
        waits: list[float] = []
        times: list[float] = []

        class FakeStop:
            def is_set(self) -> bool:
                return False

            def wait(self, timeout: float | None = None) -> bool:
                if timeout:
                    waits.append(float(timeout))
                    now[0] += float(timeout)
                return False

        def click(x: int, y: int) -> bool:
            times.append(now[0])
            return True

        plan = make_plan(
            [step(1, 1, 2, 0.02), step(2, 2, 1, 0.05)],
            loops=2,
            click_gap=0.03,
            loop_gap=0.05,
        )
        events: list[dict] = []
        result = mc.execute_plan(
            plan, FakeStop(), events.append, click_fn=click, clock=lambda: now[0]
        )
        self.assertEqual(result["outcome"], "completed")
        self.assertEqual(result["clicks"], 6)
        self.assertEqual(len(times), 6)
        gaps = [round(b - a, 6) for a, b in zip(times, times[1:])]
        self.assertEqual(gaps, [0.03, 0.02, 0.1, 0.03, 0.02])
        self.assertEqual([round(w, 6) for w in waits], [0.03, 0.02, 0.05, 0.05, 0.03, 0.02])
        self.assertAlmostEqual(result["elapsed"], 0.2, places=6)

    def test_unlimited_plan_runs_until_stopped(self) -> None:
        stop = threading.Event()
        count = 0

        def click(x: int, y: int) -> bool:
            nonlocal count
            count += 1
            if count >= 5:
                stop.set()
            return True

        plan = make_plan([step(7, 8, 1, 0)], loops=0)
        result, _events, calls = self.run_plan(plan, stop_event=stop, click_fn=click)
        self.assertEqual(result["outcome"], "stopped")
        self.assertEqual(result["clicks"], 5)
        self.assertEqual(calls, [(7, 8)] * 5)

    def test_stop_during_click_sequence_is_responsive(self) -> None:
        stop = threading.Event()

        def click(x: int, y: int) -> bool:
            if len(calls) == 2:
                stop.set()
            return True

        calls: list[tuple[int, int]] = []
        plan = make_plan([step(5, 6, 2, 5.0), step(7, 8, 1, 0.0)], loops=1)

        def wrapped(x: int, y: int) -> bool:
            calls.append((x, y))
            return click(x, y)

        events: list[dict] = []
        result = mc.execute_plan(plan, stop, events.append, click_fn=wrapped)
        self.assertEqual(result["outcome"], "stopped")
        self.assertEqual(result["clicks"], 2)
        self.assertEqual(calls, [(5, 6), (5, 6)], "must not continue to the next step")

    def test_stop_during_start_countdown(self) -> None:
        plan = make_plan([step(1, 2, 1, 0)], loops=1, start_delay=10.0)
        stop = threading.Event()
        events: list[dict] = []
        box: dict = {}

        thread = threading.Thread(
            target=lambda: box.setdefault("result", mc.execute_plan(plan, stop, events.append)),
            daemon=True,
        )
        thread.start()
        time.sleep(0.12)
        stop.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive(), "stop must interrupt the start countdown quickly")
        result = box["result"]
        self.assertEqual(result["outcome"], "stopped")
        self.assertEqual(result["clicks"], 0)
        self.assertTrue(any(e.get("state") == "countdown" for e in events if e["type"] == "state"))

    def test_click_failure_reports_error(self) -> None:
        def click(x: int, y: int) -> bool:
            return len(calls) < 3

        calls: list[tuple[int, int]] = []
        plan = make_plan([step(1, 1, 1, 0), step(2, 2, 3, 0)], loops=1)

        def wrapped(x: int, y: int) -> bool:
            calls.append((x, y))
            return click(x, y)

        events: list[dict] = []
        result = mc.execute_plan(plan, threading.Event(), events.append, click_fn=wrapped)
        self.assertEqual(result["outcome"], "error")
        self.assertEqual(result["clicks"], 2)
        self.assertEqual(calls, [(1, 1), (2, 2), (2, 2)])
        self.assertIn("Could not move the cursor", result["error"])
        self.assertIn("无法将光标移动到", result["error"])

    def test_elevation_block_reports_restart_hint(self) -> None:
        mc._click_info.block = ""

        def blocked_click(x: int, y: int) -> bool:
            mc._click_info.block = "elevation"
            return False

        try:
            plan = make_plan([step(10, 20, 1, 0)], loops=1)
            events: list[dict] = []
            result = mc.execute_plan(plan, threading.Event(), events.append, click_fn=blocked_click)
            self.assertEqual(result["outcome"], "error")
            self.assertEqual(result["block"], "elevation")
            self.assertEqual(result["clicks"], 0)
            self.assertIn("administrator", result["error"])
            self.assertIn("管理员", result["error"])
            self.assertEqual(events[-1]["block"], "elevation")
        finally:
            mc._click_info.block = ""

    def test_struct_size_matches_win32_abi(self) -> None:
        import ctypes

        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(mc.INPUT), expected)


class ElevationTests(unittest.TestCase):
    def test_relaunch_command_points_at_this_script(self) -> None:
        exe, params, workdir = mc.relaunch_command()
        self.assertTrue(exe.lower().endswith("python.exe") or exe.lower().endswith("pythonw.exe"))
        self.assertIn("mouse_clicker.py", params)
        self.assertEqual(workdir, str(Path(mc.__file__).resolve().parent))

    def test_relaunch_command_frozen_exe(self) -> None:
        had_frozen = hasattr(mc.sys, "frozen")
        original_frozen = getattr(mc.sys, "frozen", None)
        original_exe = mc.sys.executable
        try:
            mc.sys.frozen = True
            mc.sys.executable = r"C:\Tools\MouseClicker.exe"
            exe, params, workdir = mc.relaunch_command()
            # Path.resolve() may normalise the drive-letter case on Windows, so
            # compare case-insensitively (e.g. C:\Tools vs C:\tools).
            self.assertEqual(exe.lower(), r"c:\tools\mouseclicker.exe")
            self.assertEqual(params, "")
            self.assertEqual(workdir.lower(), r"c:\tools")
        finally:
            if had_frozen:
                mc.sys.frozen = original_frozen
            else:
                del mc.sys.frozen
            mc.sys.executable = original_exe

    def test_uipi_detection_compares_integrity_levels(self) -> None:
        original_pid_at, original_integrity = mc.window_pid_at, mc.process_integrity
        try:
            mc.window_pid_at = lambda x, y: 4321
            mc.process_integrity = lambda pid: 0x2000 if pid == mc.os.getpid() else 0x3000
            self.assertTrue(mc.target_blocked_by_uipi(100, 100))

            mc.process_integrity = lambda pid: 0x2000
            self.assertFalse(mc.target_blocked_by_uipi(100, 100))

            # An unreadable token (elevated / protected target) counts as blocked for a normal process.
            mc.process_integrity = lambda pid: 0x2000 if pid == mc.os.getpid() else None
            self.assertTrue(mc.target_blocked_by_uipi(100, 100))

            # Once the app itself is elevated it should simply try the click.
            mc.process_integrity = lambda pid: 0x3000 if pid == mc.os.getpid() else None
            self.assertFalse(mc.target_blocked_by_uipi(100, 100))
            mc.process_integrity = lambda pid: 0x2000 if pid == mc.os.getpid() else 0x3000
            self.assertTrue(mc.target_blocked_by_uipi(100, 100))  # normal app vs elevated target
            mc.process_integrity = lambda pid: 0x3000 if pid == mc.os.getpid() else 0x2000
            self.assertFalse(mc.target_blocked_by_uipi(100, 100))  # admin app vs normal target

            # Same process as the app itself is never treated as elevated.
            mc.window_pid_at = lambda x, y: mc.os.getpid()
            mc.process_integrity = lambda pid: 0x3000
            self.assertFalse(mc.target_blocked_by_uipi(100, 100))
        finally:
            mc.window_pid_at, mc.process_integrity = original_pid_at, original_integrity

    def test_left_click_refuses_blocked_target_without_pressing(self) -> None:
        if not mc.IS_WINDOWS or mc.user32 is None:
            self.skipTest("Windows desktop only")
        original_check = mc.target_blocked_by_uipi
        original_pos = mc.get_cursor_pos()
        mc.target_blocked_by_uipi = lambda x, y: True
        try:
            mc._click_info.block = ""
            self.assertFalse(mc.left_click(300, 300))
            self.assertEqual(mc.last_click_block(), "elevation")
            self.assertEqual(mc.get_cursor_pos(), original_pos)
        finally:
            mc.target_blocked_by_uipi = original_check
            mc._click_info.block = ""


class GridMathTests(unittest.TestCase):
    def test_choose_grid_steps_scales_with_screen(self) -> None:
        for width, height in ((800, 600), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            minor, major = mc.choose_grid_steps(width, height)
            self.assertIn(major, mc.GRID_MAJOR_STEPS)
            self.assertGreater(minor, 0)
            self.assertEqual(major % minor, 0)
            self.assertGreaterEqual(major, max(width, height) / 24)

    def test_axis_ticks_cover_negative_virtual_origin(self) -> None:
        ticks = mc.axis_ticks(-1920, 3840, 200)
        self.assertEqual(ticks[0], -1800)
        self.assertEqual(ticks[-1], 1800)
        self.assertTrue(all(t % 200 == 0 for t in ticks))
        self.assertEqual(mc.axis_ticks(0, 1000, 100), [0, 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000])
        self.assertEqual(mc.axis_ticks(0, 100, 0), [])
        self.assertEqual(mc.axis_ticks(0, 100, -50), [])


class GuiSmokeTests(unittest.TestCase):
    @unittest.skipUnless(mc.IS_WINDOWS and mc.user32 is not None, "Windows desktop only")
    def test_pick_and_full_run_with_fake_mouse(self) -> None:
        import tkinter as tk

        mc.enable_dpi_awareness()
        try:
            root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on session
            self.skipTest(f"Tk not available: {exc}")
        root.withdraw()

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        config_path = Path(temp_dir.name) / "config.json"
        clicks: list[tuple[int, int]] = []

        def fake_click(x: int, y: int) -> bool:
            clicks.append((x, y))
            return True

        app = mc.MouseClickerApp(root, config_file=config_path, click_fn=fake_click)
        try:
            self.assertGreaterEqual(len(app.rows), 2)
            for extra in list(app.rows[2:]):
                app.delete_row(extra)
            first, second = app.rows[0], app.rows[1]

            # The XY grid overlay opens for a row and confirming a point fills it.
            app.start_pick(first)
            self.assertIsNotNone(app.pick)
            overlay = app.pick["overlay"]
            self.assertIsNotNone(overlay)
            self.assertEqual(str(app.start_btn["state"]), "normal")
            self.assertEqual(str(app.stop_btn["state"]), "normal")
            self.assertEqual(str(app.grid_btn["state"]), "disabled")
            self.assertTrue(overlay.win.winfo_exists())
            self.assertGreaterEqual(overlay.w, root.winfo_screenwidth())
            self.assertGreaterEqual(overlay.h, root.winfo_screenheight())
            overlay.confirm_point(321, 654)  # ignored while the overlay is arming
            self.assertIsNotNone(app.pick)
            overlay._arm_at = 0.0
            overlay.confirm_point(321, 654)
            self.assertIsNone(app.pick)
            self.assertFalse(overlay.win.winfo_exists())
            self.assertEqual((first.x_var.get(), first.y_var.get()), ("321", "654"))
            self.assertIn("Captured (321, 654)", app.status_var.get())
            self.assertIn("已拾取", app.status_var.get())
            self.assertEqual(str(app.start_btn["state"]), "normal")
            self.assertEqual(str(app.grid_btn["state"]), "normal")

            # F9 / Stop while idle in picking mode cancels picking and closes the grid.
            app.start_pick(second)
            overlay2 = app.pick["overlay"]
            app.request_stop()
            self.assertIsNone(app.pick)
            self.assertFalse(overlay2.win.winfo_exists())
            self.assertIn("Pick cancelled", app.status_var.get())
            self.assertEqual(str(app.start_btn["state"]), "normal")

            # "XY grid" creates a new step at the confirmed point.
            count_before = len(app.rows)
            app.start_grid_new()
            overlay3 = app.pick["overlay"]
            overlay3._arm_at = 0.0
            overlay3.confirm_point(555, 666)
            self.assertEqual(len(app.rows), count_before + 1)
            new_row = app.rows[-1]
            self.assertEqual((new_row.x_var.get(), new_row.y_var.get()), ("555", "666"))
            self.assertEqual(new_row.clicks_var.get(), "1")
            self.assertIn("Captured (555, 666) for step 3", app.status_var.get())

            # Cancelling the grid leaves the step list untouched.
            app.start_grid_new()
            overlay4 = app.pick["overlay"]
            overlay4.cancel()
            self.assertEqual(len(app.rows), count_before + 1)
            self.assertIn("Pick cancelled", app.status_var.get())
            app.delete_row(new_row)
            self.assertEqual(len(app.rows), 2)

            # Deterministic plan driven by a fake click function.
            first.x_var.set("111")
            first.y_var.set("222")
            first.clicks_var.set("2")
            first.wait_var.set("0.01")
            second.x_var.set("333")
            second.y_var.set("444")
            second.clicks_var.set("1")
            second.wait_var.set("0.01")
            app.setting_vars["loops"].set("2")
            app.setting_vars["start_delay"].set("0")
            app.setting_vars["click_gap"].set("0.005")
            app.setting_vars["loop_gap"].set("0")

            app.start_run()
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                root.update()
                if app.run_state == "idle" and app.status_var.get().startswith("Finished"):
                    break
                time.sleep(0.005)
            for _ in range(10):
                root.update()

            expected = [(111, 222), (111, 222), (333, 444)] * 2
            self.assertEqual(clicks, expected)
            self.assertEqual(app.run_state, "idle")
            self.assertIn("Finished", app.status_var.get())
            self.assertIn("已完成", app.status_var.get())
            self.assertIn("6", app.status_var.get())
            self.assertEqual(str(app.start_btn["state"]), "normal")
            self.assertEqual(str(app.stop_btn["state"]), "disabled")
            self.assertTrue(config_path.exists(), "settings should auto-save")
        finally:
            app._closing = True
            if app.worker is not None and app.worker.is_alive():
                app.worker.join(1.5)
            try:
                root.destroy()
            except Exception:
                pass

    @unittest.skipUnless(mc.IS_WINDOWS and mc.user32 is not None, "Windows desktop only")
    def test_admin_restart_offer(self) -> None:
        import tkinter as tk

        mc.enable_dpi_awareness()
        try:
            root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on session
            self.skipTest(f"Tk not available: {exc}")
        root.withdraw()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        app = mc.MouseClickerApp(
            root, config_file=Path(temp_dir.name) / "config.json", click_fn=lambda x, y: True
        )
        asked: list[int] = []
        launched: list[int] = []
        orig_ask = mc.messagebox.askyesno
        orig_admin = mc.is_user_admin
        orig_relaunch = mc.relaunch_as_admin
        try:
            mc.is_user_admin = lambda: False
            mc.messagebox.askyesno = lambda *a, **k: (asked.append(1), False)[1]
            app._offer_admin_restart()
            self.assertEqual(len(asked), 1)
            self.assertFalse(app._closing, "declining the prompt must leave the app running")

            mc.messagebox.askyesno = lambda *a, **k: True
            mc.relaunch_as_admin = lambda: (launched.append(1), True)[1]
            app._offer_admin_restart()
            self.assertEqual(launched, [1])
            self.assertTrue(app._closing, "accepting the prompt should close this instance")
        finally:
            mc.messagebox.askyesno = orig_ask
            mc.is_user_admin = orig_admin
            mc.relaunch_as_admin = orig_relaunch
            app._closing = True
            try:
                root.destroy()
            except Exception:
                pass


class ArchiveStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.path = Path(self._temp.name) / "nested" / "profiles.json"

    def sample_config(self, base: int = 100, steps: int = 2) -> dict:
        return {
            "loops": "3",
            "start_delay": "2.0",
            "click_gap": "0.1",
            "loop_gap": "0.5",
            "steps": [
                {"x": str(base + i), "y": str(base + i + 10), "clicks": "2", "wait": "1.5"}
                for i in range(steps)
            ],
        }

    def test_normalize_profile_name(self) -> None:
        self.assertEqual(mc.normalize_profile_name("  Daily\u3000 farm  "), "Daily farm")
        self.assertEqual(mc.normalize_profile_name("a\nb"), "a b")
        self.assertIsNone(mc.normalize_profile_name(""))
        self.assertIsNone(mc.normalize_profile_name("   "))
        self.assertIsNone(mc.normalize_profile_name(None))
        self.assertIsNone(mc.normalize_profile_name(123))
        self.assertIsNone(mc.normalize_profile_name("bad\x00name"))
        long_name = mc.normalize_profile_name("x" * 80)
        self.assertIsNotNone(long_name)
        assert long_name is not None
        self.assertEqual(len(long_name), mc.PROFILE_NAME_MAX)

    def test_sanitize_archive_config_fills_defaults_and_caps_steps(self) -> None:
        cfg = mc.sanitize_archive_config(
            {
                "loops": 4,
                "start_delay": True,
                "click_gap": None,
                "loop_gap": "0.25",
                "steps": [{"x": 1, "y": "2", "clicks": 3, "wait": 0.5}, "junk", {"x": None}],
            }
        )
        self.assertEqual(cfg["loops"], "4")
        self.assertEqual(cfg["start_delay"], mc.ARCHIVE_DEFAULTS["start_delay"])  # bool rejected
        self.assertEqual(cfg["click_gap"], mc.ARCHIVE_DEFAULTS["click_gap"])
        self.assertEqual(cfg["loop_gap"], "0.25")
        self.assertEqual(
            cfg["steps"],
            [
                {"x": "1", "y": "2", "clicks": "3", "wait": "0.5"},
                {"x": "", "y": "", "clicks": "", "wait": ""},
            ],
        )
        huge = mc.sanitize_archive_config({"steps": [{"x": "1", "y": "2"}] * 500})
        self.assertEqual(len(huge["steps"]), mc.MAX_STEPS)
        self.assertEqual(mc.sanitize_archive_config("nope")["steps"], [])

    def test_put_get_persist_and_overwrite(self) -> None:
        store = mc.ProfileStore(self.path)
        self.assertEqual(store.names(), [])
        self.assertEqual(store.active, "")

        ok, name = store.put("  Routine A ", self.sample_config())
        self.assertTrue(ok)
        self.assertEqual(name, "Routine A")
        self.assertEqual(store.active, "Routine A")
        self.assertTrue(self.path.exists(), "archive file should be written on save")

        saved = store.get("Routine A")
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertEqual(saved["steps"], self.sample_config()["steps"])
        self.assertEqual(saved["loops"], "3")
        self.assertTrue(saved["saved_at"])
        self.assertEqual(store.names(), ["Routine A"])

        # A fresh store reads the same data back from disk.
        reopened = mc.ProfileStore(self.path)
        self.assertEqual(reopened.names(), ["Routine A"])
        self.assertEqual(reopened.active, "Routine A")
        self.assertEqual(reopened.get("Routine A")["steps"], self.sample_config()["steps"])

        # Overwriting replaces the stored steps and moves active to the new name.
        ok, name = store.put("Boss fight", self.sample_config(base=500, steps=1))
        self.assertTrue(ok)
        self.assertEqual(name, "Boss fight")
        ok, _ = store.put("Routine A", self.sample_config(base=900, steps=4))
        self.assertTrue(ok)
        self.assertEqual(store.active, "Routine A")
        self.assertEqual(len(store.get("Routine A")["steps"]), 4)
        self.assertEqual(store.names(), ["Boss fight", "Routine A"])

        # get() returns a defensive copy.
        copy = store.get("Routine A")
        assert copy is not None
        copy["steps"].clear()
        self.assertEqual(len(store.get("Routine A")["steps"]), 4)

    def test_put_rejects_invalid_name_and_remove_clears_active(self) -> None:
        store = mc.ProfileStore(self.path)
        ok, message = store.put("   ", self.sample_config())
        self.assertFalse(ok)
        self.assertIn("empty", message.lower())
        self.assertEqual(store.names(), [])

        store.put("One", self.sample_config())
        store.put("Two", self.sample_config())
        self.assertTrue(store.set_active("One"))
        self.assertEqual(store.active, "One")
        self.assertFalse(store.set_active("Missing"))
        self.assertEqual(store.active, "One")

        ok, removed = store.remove("One")
        self.assertTrue(ok)
        self.assertEqual(removed, "One")
        self.assertEqual(store.active, "")
        self.assertEqual(store.names(), ["Two"])

        ok, message = store.remove("One")
        self.assertFalse(ok)
        self.assertIn("not found", message.lower())
        self.assertEqual(mc.ProfileStore(self.path).names(), ["Two"])

    def test_corrupt_or_foreign_file_is_ignored(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not valid json", encoding="utf-8")
        store = mc.ProfileStore(self.path)
        self.assertEqual(store.names(), [])
        self.assertEqual(store.active, "")

        self.path.write_text(
            __import__("json").dumps(
                {
                    "active": "Ghost",
                    "profiles": {"Good": {"loops": "2", "steps": [{"x": "1", "y": "2"}]}, "Bad": 7},
                }
            ),
            encoding="utf-8",
        )
        store = mc.ProfileStore(self.path)
        self.assertEqual(store.names(), ["Good"])
        self.assertEqual(store.active, "")
        self.assertEqual(store.get("Good")["loops"], "2")
        self.assertEqual(store.get("Good")["click_gap"], mc.ARCHIVE_DEFAULTS["click_gap"])


class ArchiveGuiTests(unittest.TestCase):
    @staticmethod
    def _box_values(app) -> tuple[str, ...]:
        return tuple(str(v) for v in app.archive_box.tk.splitlist(app.archive_box.cget("values")))
    @unittest.skipUnless(mc.IS_WINDOWS and mc.user32 is not None, "Windows desktop only")
    def test_save_load_and_delete_archives_through_the_app(self) -> None:
        import tkinter as tk

        mc.enable_dpi_awareness()
        try:
            root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on session
            self.skipTest(f"Tk not available: {exc}")
        root.withdraw()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        base = Path(temp_dir.name)
        config_path = base / "config.json"
        profiles_path = base / "profiles.json"
        app = mc.MouseClickerApp(root, config_file=config_path, click_fn=lambda x, y: True)
        try:
            self.assertEqual(app.profiles_file, profiles_path)
            self.assertEqual(ArchiveGuiTests._box_values(app), ())

            # Existing steps (from the first-run defaults) can be edited before saving.
            while len(app.rows) < 2:
                app.add_row()
            first, second = app.rows[0], app.rows[1]
            first.x_var.set("11")
            first.y_var.set("22")
            first.clicks_var.set("2")
            first.wait_var.set("1.5")
            second.x_var.set("33")
            second.y_var.set("44")
            second.clicks_var.set("1")
            second.wait_var.set("2.5")
            app.setting_vars["loops"].set("4")
            app.setting_vars["start_delay"].set("1.5")
            app.setting_vars["click_gap"].set("0.2")
            app.setting_vars["loop_gap"].set("0.4")

            ok, name = app.save_profile("Morning run")
            self.assertTrue(ok, name)
            self.assertEqual(name, "Morning run")
            self.assertEqual(app.archive_var.get(), "Morning run")
            self.assertIn("Morning run", ArchiveGuiTests._box_values(app))
            self.assertTrue(profiles_path.exists())
            self.assertEqual(str(app.load_arch_btn["state"]), "normal")
            self.assertEqual(str(app.del_arch_btn["state"]), "normal")

            # Change everything, save a second archive, then load the first back.
            for row in list(app.rows):
                app.delete_row(row)
            app.add_row()
            app.rows[0].x_var.set("77")
            app.rows[0].y_var.set("88")
            app.rows[0].clicks_var.set("1")
            app.rows[0].wait_var.set("0.1")
            app.setting_vars["loops"].set("9")
            app.setting_vars["start_delay"].set("0")
            ok, name = app.save_profile("Evening run")
            self.assertTrue(ok, name)
            self.assertEqual(sorted(ArchiveGuiTests._box_values(app)), ["Evening run", "Morning run"])

            ok, name = app.load_profile("Morning run")
            self.assertTrue(ok, name)
            self.assertEqual(app.archive_var.get(), "Morning run")
            self.assertEqual(len(app.rows), 2)
            self.assertEqual(
                [app.rows[0].as_raw(), app.rows[1].as_raw()],
                [
                    {"x": "11", "y": "22", "clicks": "2", "wait": "1.5"},
                    {"x": "33", "y": "44", "clicks": "1", "wait": "2.5"},
                ],
            )
            self.assertEqual(app.setting_vars["loops"].get(), "4")
            self.assertEqual(app.setting_vars["start_delay"].get(), "1.5")
            self.assertEqual(app.setting_vars["click_gap"].get(), "0.2")
            self.assertEqual(app.setting_vars["loop_gap"].get(), "0.4")
            self.assertEqual(str(app.start_btn["state"]), "normal")
            plan = app._current_plan()
            self.assertIsNotNone(plan)
            assert plan is not None
            self.assertEqual(plan.clicks_per_loop, 3)
            self.assertEqual(plan.planned_total_clicks, 12)

            # Loading also updates the live config file that restores the app on next launch.
            root.update()
            self.assertIn("Morning run", profiles_path.read_text(encoding="utf-8"))

            # Archives are locked while a run is active.
            app.run_state = "running"
            ok, _ = app.save_profile("Blocked")
            self.assertFalse(ok)
            ok, _ = app.load_profile("Evening run")
            self.assertFalse(ok)
            ok, _ = app.delete_profile("Evening run")
            self.assertFalse(ok)
            app.run_state = "idle"
            app._go_ready()

            ok, name = app.delete_profile("Evening run")
            self.assertTrue(ok, name)
            self.assertEqual(list(ArchiveGuiTests._box_values(app)), ["Morning run"])
            self.assertEqual(app.archive_var.get(), "Morning run")
            stored = mc.ProfileStore(profiles_path)
            self.assertEqual(stored.names(), ["Morning run"])
            self.assertEqual(stored.active, "Morning run")

            ok, name = app.delete_profile("Morning run")
            self.assertTrue(ok, name)
            self.assertEqual(ArchiveGuiTests._box_values(app), ())
            self.assertEqual(app.archive_var.get(), "")
            self.assertEqual(str(app.load_arch_btn["state"]), "disabled")
            self.assertEqual(str(app.del_arch_btn["state"]), "disabled")
        finally:
            app._closing = True
            try:
                root.destroy()
            except Exception:
                pass

    @unittest.skipUnless(mc.IS_WINDOWS and mc.user32 is not None, "Windows desktop only")
    def test_last_selected_archive_is_restored_on_launch(self) -> None:
        import tkinter as tk

        mc.enable_dpi_awareness()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        base = Path(temp_dir.name)
        store = mc.ProfileStore(base / "profiles.json")
        store.put("Alpha", {"loops": "1", "start_delay": "0", "click_gap": "0", "loop_gap": "0",
                            "steps": [{"x": "1", "y": "2", "clicks": "1", "wait": "0"}]})
        store.put("Beta", {"loops": "2", "start_delay": "0", "click_gap": "0", "loop_gap": "0",
                           "steps": [{"x": "3", "y": "4", "clicks": "1", "wait": "0"}]})
        store.set_active("Alpha")

        try:
            root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on session
            self.skipTest(f"Tk not available: {exc}")
        root.withdraw()
        app = mc.MouseClickerApp(root, config_file=base / "config.json", click_fn=lambda x, y: True)
        try:
            self.assertEqual(ArchiveGuiTests._box_values(app), ("Alpha", "Beta"))
            self.assertEqual(app.archive_var.get(), "Alpha")
            ok, name = app.load_profile("Alpha")
            self.assertTrue(ok, name)
            self.assertEqual([row.as_raw()["x"] for row in app.rows], ["1"])
        finally:
            app._closing = True
            try:
                root.destroy()
            except Exception:
                pass


class NewArchiveDialogTests(unittest.TestCase):
    @unittest.skipUnless(mc.IS_WINDOWS and mc.user32 is not None, "Windows desktop only")
    def test_new_archive_window_creates_archives(self) -> None:
        import tkinter as tk

        mc.enable_dpi_awareness()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        base = Path(temp_dir.name)
        try:
            root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on session
            self.skipTest(f"Tk not available: {exc}")
        root.withdraw()
        app = mc.MouseClickerApp(root, config_file=base / "config.json", click_fn=lambda x, y: True)
        try:
            while not app.rows:
                app.add_row()
            app.rows[0].x_var.set("15")
            app.rows[0].y_var.set("25")
            app.setting_vars["loops"].set("4")

            # The archive bar exposes a "+ New / 新建" button.
            self.assertEqual(app.new_arch_btn.cget("text"), "+ New / 新建")
            self.assertEqual(str(app.new_arch_btn["state"]), "normal")

            dialog = app.open_new_archive_window()
            self.assertIsNotNone(dialog)
            assert dialog is not None
            self.assertIs(app.new_archive_dialog, dialog)
            self.assertEqual(dialog.window.title(), "New archive / 新建存档")
            self.assertEqual(dialog.source_var.get(), mc.NewArchiveDialog.COPIES_CURRENT)
            self.assertEqual(dialog.name_var.get(), "Plan 1")
            # Opening again raises the same window instead of stacking a second one.
            self.assertIs(app.open_new_archive_window(), dialog)

            # F8 must not start a run while the window is open.
            app._on_hotkey_start()
            self.assertEqual(app.run_state, "idle")
            self.assertIsNone(app.worker)

            # Empty names stay in the window with an inline error.
            dialog.name_var.set("   ")
            dialog.submit()
            self.assertFalse(dialog.done)
            self.assertIn("enter a name", dialog.error_var.get())

            # Typing again clears the old error.
            dialog.name_var.set("Existing")
            self.assertEqual(dialog.error_var.get(), "")
            ok, _ = app.save_profile("Existing")
            self.assertTrue(ok)

            # Duplicate names are rejected (New never overwrites).
            dialog.submit()
            self.assertFalse(dialog.done)
            self.assertIn("already exists", dialog.error_var.get())
            self.assertEqual(app.profiles.get("Existing")["steps"][0]["x"], "15")

            # Creating from the current steps copies steps and settings.
            dialog.name_var.set("Copy 1")
            dialog.submit()
            self.assertTrue(dialog.done)
            self.assertIsNone(app.new_archive_dialog)
            self.assertEqual(app.archive_var.get(), "Copy 1")
            self.assertIn("Copy 1", ArchiveGuiTests._box_values(app))
            copied = app.profiles.get("Copy 1")
            self.assertEqual(copied["steps"][0]["x"], "15")
            self.assertEqual(copied["steps"][0]["y"], "25")
            self.assertEqual(copied["loops"], "4")
            self.assertIn("Created archive", app.detail_var.get())
            self.assertEqual(app.profiles.active, "Copy 1")

            # A second window with the blank source resets the plan and settings.
            dialog = app.open_new_archive_window()
            self.assertIsNotNone(dialog)
            assert dialog is not None
            self.assertEqual(dialog.name_var.get(), "Plan 1")
            dialog.name_var.set("Blank 1")
            dialog.source_var.set(dialog.BLANK)
            dialog.submit()
            self.assertTrue(dialog.done)
            self.assertEqual(app.rows, [])
            self.assertEqual(app.setting_vars["loops"].get(), "1")
            self.assertEqual(app.setting_vars["start_delay"].get(), "3.0")
            self.assertEqual(app.archive_var.get(), "Blank 1")
            self.assertIn("Blank 1", ArchiveGuiTests._box_values(app))
            blank = app.profiles.get("Blank 1")
            self.assertEqual(blank["steps"], [])
            self.assertIn("blank archive", app.detail_var.get())

            # Cancel closes the window without creating or changing anything.
            dialog = app.open_new_archive_window()
            assert dialog is not None
            dialog.name_var.set("Cancelled")
            dialog.close()
            self.assertTrue(dialog.done)
            self.assertIsNone(app.new_archive_dialog)
            self.assertFalse(app.profiles.has("Cancelled"))
            self.assertEqual(app.archive_var.get(), "Blank 1")

            # Invalid control characters are rejected by create_profile.
            ok, message = app.create_profile("Bad\x01name")
            self.assertFalse(ok)
            self.assertIn("cannot be empty", message)

            # Creating is locked while a run is active.
            app.run_state = "running"
            app._update_controls()
            self.assertEqual(str(app.new_arch_btn["state"]), "disabled")
            self.assertIsNone(app.open_new_archive_window())
            ok, message = app.create_profile("Blocked")
            self.assertFalse(ok)
            self.assertIn("Stop the current run", message)
            app.run_state = "idle"
            app._go_ready()
            self.assertEqual(str(app.new_arch_btn["state"]), "normal")
        finally:
            app._closing = True
            try:
                root.destroy()
            except Exception:
                pass


class WhiteMinimalStyleTests(unittest.TestCase):
    @staticmethod
    def _luma(color: str) -> float:
        r, g, b = (int(color[k : k + 2], 16) for k in (1, 3, 5))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def test_single_white_minimal_palette(self) -> None:
        palette = mc.PALETTE
        for token, value in palette.items():
            self.assertRegex(value, r"^#[0-9A-Fa-f]{6}$", f"{token}={value!r}")
        for token in ("BG", "CARD", "PRIMARY", "HEADER_BG", "GRID_BACKDROP"):
            self.assertEqual(getattr(mc, token), palette[token], token)
        self.assertEqual(mc.UI_BORDER, 1)
        # Dark and cartoon styles are gone; only the white minimal look remains.
        for gone in (
            "PALETTES",
            "THEME_DARK",
            "THEME_CARTOON",
            "THEMES",
            "apply_theme",
            "normalize_theme",
        ):
            self.assertFalse(hasattr(mc, gone), gone)
        for token in ("BG", "CARD", "HEADER_BG", "FIELD_BG", "BAR_BG"):
            self.assertGreater(self._luma(palette[token]), 235, token)
        self.assertLess(self._luma(palette["INK"]), 60)
        self.assertLess(self._luma(palette["PRIMARY"]), 60)

    @unittest.skipUnless(mc.IS_WINDOWS and mc.user32 is not None, "Windows desktop only")
    def test_app_is_white_minimal_and_ignores_old_theme_setting(self) -> None:
        import json
        import tkinter as tk

        mc.enable_dpi_awareness()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        base = Path(temp_dir.name)
        config_path = base / "config.json"
        # A config written by an older build may still carry a "theme" key.
        config_path.write_text(
            json.dumps(
                {
                    "theme": "dark",
                    "loops": "2",
                    "steps": [{"x": "10", "y": "20", "clicks": "1", "wait": "1"}],
                }
            ),
            encoding="utf-8",
        )

        try:
            root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on session
            self.skipTest(f"Tk not available: {exc}")
        root.withdraw()
        app = mc.MouseClickerApp(root, config_file=config_path, click_fn=lambda x, y: True)
        try:
            self.assertFalse(hasattr(app, "theme_buttons"))
            self.assertFalse(hasattr(app, "set_theme"))
            self.assertEqual(app.root.cget("bg"), mc.PALETTE["BG"])
            self.assertEqual(app.main.cget("bg"), mc.PALETTE["BG"])
            self.assertEqual(app.status_card.cget("bg"), mc.PALETTE["CARD"])
            self.assertEqual(app.rows[0].frame.cget("bg"), mc.PALETTE["CARD"])
            self.assertEqual(app.rows[0].frame.cget("highlightbackground"), mc.PALETTE["BORDER"])
            self.assertEqual(str(app.start_btn["bg"]), mc.PALETTE["PRIMARY"])
            self.assertEqual(app.stop_btn._normal_fg, mc.PALETTE["DANGER"])
            self.assertEqual(str(app.add_btn["bg"]), mc.PALETTE["PRIMARY_SOFT"])
            self.assertEqual(str(app.grid_btn["bg"]), mc.PALETTE["SUCCESS_SOFT"])

            # Editing still autosaves and no longer writes a theme key.
            app.setting_vars["loops"].set("3")
            app._save_now()
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertNotIn("theme", saved)
            self.assertEqual(saved["loops"], "3")

            overlay = mc.GridOverlay(
                root, title="Style grid", on_confirm=lambda x, y: None, on_cancel=lambda: None
            )
            try:
                self.assertEqual(overlay.BACKDROP, mc.PALETTE["GRID_BACKDROP"])
                self.assertEqual(overlay.AXIS_LINE, mc.PALETTE["GRID_AXIS_LINE"])
                self.assertEqual(overlay.TAG_BG, mc.PALETTE["GRID_TAG_BG"])
                self.assertEqual(overlay.HUD_BG, mc.PALETTE["GRID_HUD_BG"])
                self.assertEqual(overlay.canvas.cget("bg"), mc.PALETTE["GRID_BACKDROP"])
            finally:
                overlay.close()
        finally:
            app._closing = True
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
