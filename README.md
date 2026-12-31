# Mouse Clicker / 鼠标点击助手

A lightweight, bilingual (English / 中文) mouse-click automation tool for Windows: define a list of click points, set how many times to click each one and how long to wait, then run the sequence on a loop.
一款轻量级、中英双语的 Windows 鼠标点击自动化工具：设置一组点击坐标、每个点的点击次数和等待秒数，然后按顺序循环执行。

![Mouse Clicker main window / 主界面](docs/screenshot-main.png)

## Features / 功能

- **Move → Click → Wait → Repeat** — every step moves the cursor to its target first, clicks the set number of times, then waits the set number of seconds before the next step. The final click of the plan never waits.
  **移动 → 点击 → 等待 → 循环** —— 每个步骤先把光标移到目标点，按设定次数点击，再等待设定秒数后进入下一步；整轮的最后一次点击后不再等待。
- **Multi-step plans** — up to 200 steps, each with its own X, Y, click count (1–100 000) and wait-after time (0–86 400 s). Reorder with ↑ / ↓ or remove with ×.
  **多步骤计划** —— 最多 200 个步骤，每步可单独设置 X、Y、点击次数（1–100 000）与之后等待秒数（0–86 400 秒）；可用 ↑ / ↓ 调整顺序、× 删除。
- **Full-screen XY grid picker** — a translucent, always-on-top coordinate grid shows real desktop-pixel axes, tick labels and every existing click point; click anywhere on it to pick a point, right-click or Esc to cancel.
  **全屏 XY 网格选点** —— 置顶半透明坐标网格显示真实桌面像素坐标轴、刻度与已有步骤的标记点；在网格上点击即可拾取坐标，右键或 Esc 取消。
- **Named archives** — create a new archive (copy the current plan, or start from a blank plan), save, load and delete named presets; saved in `%APPDATA%\MouseClicker\profiles.json`.
  **命名存档** —— 可新建存档（复制当前计划或空白计划）、保存、读取与删除命名预设；保存在 `%APPDATA%\MouseClicker\profiles.json`。
- **Background operation & global hotkeys** — keep working in other windows while the plan runs; **F8** starts and **F9** stops from anywhere.
  **后台运行与全局热键** —— 运行期间可继续使用其他窗口；在任意位置按 **F8** 开始、**F9** 停止。
- **Reliable clicks** — each click does an absolute cursor move, a short settle pause, then holds the button for 70 ms, so frame-polling apps and games still register it. If Windows UIPI blocks the click because the target runs as administrator, the app detects it and offers to restart itself as administrator.
  **可靠点击** —— 每次点击先绝对移动光标、短暂停稳，再按住鼠标 70 ms，帧轮询类程序与游戏也能识别；如果目标以管理员身份运行而被 Windows UIPI 拦截，程序会检测并提示以管理员身份重启。
- **Auto-save** — settings and the current steps are saved automatically to `%APPDATA%\MouseClicker\config.json` and restored on the next launch.
  **自动保存** —— 设置与当前步骤会自动保存到 `%APPDATA%\MouseClicker\config.json`，下次启动时恢复。
- **Clean white UI, English / 中文 throughout** — one quiet white-minimal look across the main window, dialogs and the XY grid.
  **白色简约界面，全程中英双语** —— 主窗口、弹窗与 XY 网格统一采用白色简约风格。

## Requirements / 运行环境

- Windows 10 / 11 (64-bit).
  Windows 10 / 11（64 位）。
- Python 3.10+ **only when running from source**; Tkinter is included with the python.org installer. Tested with Python 3.14.
  **仅在源码运行时**需要 Python 3.10+；使用 python.org 安装包即自带 Tkinter。已在 Python 3.14 上测试。
- No third-party Python packages are needed at runtime.
  运行时不需要任何第三方 Python 库。

## Download & run / 下载与运行

### Option A — Use the ready-made EXE / 方式一：直接使用 EXE

Download the latest `MouseClicker.exe` from the [Releases](https://github.com/1770780465-coder/Mouse-Clicker/releases) page and double-click it. No Python installation is needed.
在 [Releases](https://github.com/1770780465-coder/Mouse-Clicker/releases) 页面下载最新的 `MouseClicker.exe`，双击即可运行，无需安装 Python。

### Option B — Run from source / 方式二：源码运行

```bat
git clone https://github.com/1770780465-coder/Mouse-Clicker.git
cd Mouse-Clicker
python mouse_clicker.py
```

Or double-click `start_mouse_clicker.bat`, which launches the app with `pyw` / `pythonw` (no console window).
也可以双击 `start_mouse_clicker.bat`，它会用 `pyw` / `pythonw` 静默启动程序（不显示控制台窗口）。

## Quick start / 快速上手

1. Set the run options at the top / 先设置顶部的运行参数:
   - **LOOPS / 循环次数** — how many rounds to run; `0` means unlimited. / 运行轮数，`0` 表示无限循环。
   - **START DELAY (s) / 启动倒计时** — countdown before the first click. / 第一次点击前的倒计时。
   - **CLICK GAP (s) / 同点连击间隔** — pause between clicks on the same point. / 同一坐标连续点击之间的间隔。
   - **LOOP GAP (s) / 轮间额外间隔** — extra pause between rounds. / 两轮之间的额外等待。
2. Add click points / 添加点击位置:
   - Click **⊞ XY grid / 网格选点** to pick a point on the full-screen grid; the picked point is appended as a new step. / 点击 **⊞ XY grid / 网格选点** 在全屏网格上选点，确认后追加为新步骤。
   - Or click **+ Add step / 添加步骤** and type the coordinates, or click **Pick / 拾取** on a row to re-pick that row's point. / 也可以点击 **+ Add step / 添加步骤** 手动输入坐标，或点某行的 **Pick / 拾取** 重新拾取该行坐标。
3. Fill in each row / 填写每行参数: **X**, **Y**, **CLICKS / 次数**, **WAIT AFTER / 之后等待**.
4. Press **F8** or click **▶ Start (F8) / 开始** to run. / 按 **F8** 或点击 **▶ Start (F8) / 开始** 开始运行。
5. Press **F9** or click **■ Stop (F9) / 停止** to stop at any time (Esc also stops while the window is focused). / 随时按 **F9** 或点击 **■ Stop (F9) / 停止** 停止（窗口获得焦点时 Esc 也可停止）。

### Execution order / 执行顺序

For every round, each step runs as **move → click × N → wait**, where *N* is the step's click count and *wait* is its wait-after time. Clicks on the same point are separated by **CLICK GAP**. After the last step of a round, its wait-after time runs and then the extra **LOOP GAP** before the next round starts. The very last click of the final round has no trailing wait.
每一轮中，每个步骤按 **移动 → 点击 × N → 等待** 执行，*N* 为该步的点击次数，*等待* 为该步的“之后等待”。同一坐标的连续点击之间间隔 **CLICK GAP**。每轮最后一步等待结束后，再按 **LOOP GAP** 额外等待后进入下一轮；整轮的最后一次点击之后不再等待。

### XY grid picker / XY 网格选点

- The grid covers the whole desktop, stays on top and shows pixel coordinates through the real desktop origin plus tick labels. / 网格覆盖整个桌面并保持置顶，按真实桌面坐标原点显示像素刻度与标签。
- Existing click steps appear as green rings with their step number so you can align a new point. / 已有步骤以绿色圆环与步骤编号显示，便于对齐新点击点。
- A floating box shows the live **X / Y** under the cursor. Click to arm and release to confirm; right-click or Esc cancels. / 跟随光标的浮框实时显示 **X / Y**；按下并松开鼠标确认，右键或 Esc 取消。

### Archives / 存档

- **+ New / 新建** opens the "New archive / 新建存档" window: enter a name, then choose **Copy current steps & settings** or **Blank plan (default settings, no steps)**. It never overwrites an existing archive. / **+ New / 新建** 打开“New archive / 新建存档”窗口：输入名称，选择 **复制当前步骤和设置** 或 **空白计划（默认参数、无步骤）**；不会覆盖同名存档。
- **Save / 保存** stores the current steps and settings under a name you enter (asks before overwriting). / **Save / 保存** 以输入的名称保存当前步骤与参数（覆盖同名存档前会确认）。
- **Load / 读取** replaces the current steps and settings with the selected archive; **Delete / 删除** removes only the archive, leaving the screen unchanged. / **Load / 读取** 用所选存档替换当前步骤与参数；**Delete / 删除** 只删除存档，界面内容不变。
- Archive buttons are locked while a run is active or the grid picker is open. / 运行中或网格选点期间存档按钮会锁定。

![New archive window / 新建存档窗口](docs/screenshot-new-archive.png)

## Hotkeys / 快捷键

| Key / 按键 | Action / 作用 |
| --- | --- |
| `F8` | Start the plan / 开始运行 |
| `F9` | Stop the plan / 停止运行 |
| `Esc` | Cancel the XY grid picker; stop the run while the window is focused / 取消网格选点；窗口有焦点时停止运行 |
| `Enter` | Confirm in the New archive window / 在新建存档窗口中确认创建 |

## Notes & limitations / 提示与限制

- **Run as administrator when needed / 必要时以管理员身份运行**: Windows UIPI silently drops simulated clicks aimed at elevated (administrator) windows. If the app detects this, it offers to restart as administrator; otherwise right-click the EXE and choose "Run as administrator". / 目标窗口以管理员身份运行时，Windows UIPI 会静默丢弃模拟点击。程序检测到后会提示以管理员身份重启；也可以右键 EXE 选择“以管理员身份运行”。
- **Kernel-level anti-cheat / 内核级反作弊**: a few games ignore all synthetic input even when Mouse Clicker runs as administrator. / 极少数带内核级反作弊的游戏会忽略一切模拟输入，即使以管理员身份运行也一样。
- **Leave the mouse alone while running / 运行期间不要移动鼠标**: the engine re-places the cursor before every click; moving it manually can cause a click to fail. / 引擎在每次点击前都会重新定位光标，手动移动鼠标可能导致点击失败。
- **Use responsibly / 合理使用**: only automate apps and games where automation is allowed. / 请仅在允许自动化的程序与游戏中使用本工具。

## Where data is stored / 数据存放位置

| Path / 路径 | Contents / 内容 |
| --- | --- |
| `%APPDATA%\MouseClicker\config.json` | Auto-saved settings and current steps / 自动保存的参数与当前步骤 |
| `%APPDATA%\MouseClicker\profiles.json` | Named archive presets / 命名存档预设 |

## Build the EXE yourself / 自行打包

```bat
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name MouseClicker --icon app.ico --distpath dist --workpath build/work --specpath build mouse_clicker.py
```

The output is `dist\MouseClicker.exe`. The included GitHub Actions workflow builds this automatically (see below).
输出文件为 `dist\MouseClicker.exe`。仓库内的 GitHub Actions 工作流会自动完成同样的打包（见下文）。

## Run tests / 运行测试

```bat
python -m unittest test_mouse_clicker
```

34 automated tests cover plan validation, the click engine, UIPI detection, the XY grid helpers, archives, the new-archive window and the white-minimal palette.
共 34 项自动化测试，覆盖计划校验、点击引擎、UIPI 检测、XY 网格辅助逻辑、存档、新建存档窗口以及白色简约配色。

## Project structure / 项目结构

```text
mouse_clicker.py          Single-file app: Win32 input, click engine, UI, XY grid overlay, archives
                          / 单文件程序：Win32 输入、点击引擎、界面、XY 网格与存档
test_mouse_clicker.py     Automated unittest suite / 自动化测试
start_mouse_clicker.bat   Silent source launcher via pythonw/pyw / 无控制台的源码启动脚本
app.ico                   Multi-size application icon / 多尺寸程序图标
docs/                     README screenshots / README 截图
.github/workflows/        CI: build the EXE and attach it to GitHub Releases / CI：打包并上传到 Release
```

## Releasing a new version / 发布新版本

Push a version tag; GitHub Actions runs the tests, builds `MouseClicker.exe` and attaches it to a GitHub Release for that tag.
推送版本标签后，GitHub Actions 会自动运行测试、打包 `MouseClicker.exe` 并附加到该标签对应的 GitHub Release。

```bat
git tag v1.0.0
git push origin v1.0.0
```

## License / 许可证

[MIT](LICENSE)
