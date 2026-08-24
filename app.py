from __future__ import annotations

import base64
import json
import math
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from mirror_core import Device, Display, MirrorError, MirrorOptions, ScrcpyRuntime


APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)).resolve()

if sys.platform == "win32":
    UI_FONT = "Segoe UI"
    UI_FONT_BOLD = "Segoe UI Semibold"
elif sys.platform == "darwin":
    UI_FONT = ".AppleSystemUIFont"
    UI_FONT_BOLD = ".AppleSystemUIFont"
else:
    UI_FONT = "DejaVu Sans"
    UI_FONT_BOLD = "DejaVu Sans Bold"


CONFIG_PATH = Path.home() / ".android_mirror_config.json"
DEFAULT_SAVE_DIR = str(Path.home() / "AndroidMirror")
DEFAULT_HOTKEY = "Cmd+Shift+S" if sys.platform == "darwin" else "Ctrl+Shift+S"

DEFAULT_CONFIG = {
    "screenshot_hotkey": DEFAULT_HOTKEY,
    "save_dir": "",
}


def load_config() -> dict:
    """Read persisted settings, falling back to defaults on any error."""
    config = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in DEFAULT_CONFIG:
                    if key in data:
                        config[key] = data[key]
    except (OSError, ValueError):
        pass
    return config


def save_config(config: dict) -> None:
    try:
        CONFIG_PATH.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def _modifier_map(platform: str) -> dict[str, str]:
    """Token -> Tk bind modifier name for a given platform.

    On macOS the Command key is the primary modifier and maps to Tk's
    "Command" modifier (= Mod1); the "Meta" name never matches on Aqua
    because macOS has no Meta key. Option maps to "Option" (= Mod2).
    """
    if platform == "darwin":
        return {
            "ctrl": "Control", "control": "Control",
            "shift": "Shift",
            "cmd": "Command", "command": "Command", "meta": "Command",
            "option": "Option", "alt": "Option",
        }
    return {
        "ctrl": "Control", "control": "Control",
        "shift": "Shift",
        "alt": "Alt", "option": "Alt",
        "meta": "Meta", "cmd": "Meta", "command": "Meta",
        "win": "Super", "super": "Super",
    }

_SPECIAL_KEYS = {
    "space": "space",
    "return": "Return", "enter": "Return",
    "tab": "Tab",
    "escape": "Escape", "esc": "Escape",
    "backspace": "BackSpace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home", "end": "End",
    "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "print": "Print",
}

# Modifier keysyms that should not be treated as a standalone hotkey key.
_MODIFIER_KEYSYMS = {
    "Control_L", "Control_R", "Shift_L", "Shift_R",
    "Alt_L", "Alt_R", "Meta_L", "Meta_R", "Super_L", "Super_R",
    "Caps_Lock", "Num_Lock", "Scroll_Lock",
}

# Tk event.state modifier bitmasks (Tk bind(3tk), tkMacOSXKeyEvent.c).
_SHIFT_MASK = 0x0001
_CONTROL_MASK = 0x0004


@dataclass(frozen=True)
class _ModifierSpec:
    """Mask + display label for a platform's primary/secondary modifier keys."""
    primary_mask: int
    primary_label: str
    secondary_mask: int
    secondary_label: str


def _modifier_spec(platform: str) -> _ModifierSpec:
    """Return the event.state masks/labels for a platform's extra modifiers.

    macOS Aqua maps Command to Mod1 (0x0008) and Option to Mod2 (0x0010),
    while X11/Windows use Mod1 (0x0008) for Alt and Mod4 (0x0040) for the
    Super/Win key.
    """
    if platform == "darwin":
        return _ModifierSpec(0x0008, "Cmd", 0x0010, "Option")
    return _ModifierSpec(0x0040, "Win" if platform == "win32" else "Super", 0x0008, "Alt")

# Keysym -> human-readable display name (kept round-trippable through normalize_hotkey).
_KEYSYM_DISPLAY = {
    "Return": "Enter",
    "space": "Space",
    "Escape": "Esc",
    "BackSpace": "Backspace",
    "Prior": "PageUp",
    "Next": "PageDown",
    "Tab": "Tab",
    "Delete": "Delete",
    "Insert": "Insert",
    "Home": "Home",
    "End": "End",
    "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right",
    "Print": "Print",
}

# Shifted punctuation keysym -> the base key, so "Ctrl+Shift+1" reads naturally
# instead of "Ctrl+Shift+exclam".
_SHIFT_SYMBOLS = {
    "exclam": "1", "at": "2", "numbersign": "3", "dollar": "4",
    "percent": "5", "asciicircum": "6", "ampersand": "7",
    "asterisk": "8", "parenleft": "9", "parenright": "0",
    "underscore": "-", "plus": "=",
    "braceleft": "[", "braceright": "]",
    "bar": "\\", "colon": ";", "quotedbl": "'",
    "less": ",", "greater": ".", "question": "/",
    "asciitilde": "`",
}


def normalize_key(key: str) -> str:
    """Map a key token to its Tk event name (single chars lowercased)."""
    if len(key) == 1:
        return key.lower()
    lower = key.lower()
    if lower in _SPECIAL_KEYS:
        return _SPECIAL_KEYS[lower]
    match = re.fullmatch(r"f(\d{1,2})", lower)
    if match:
        return "F" + match.group(1)
    return key


def normalize_hotkey(text: str, platform: str | None = None) -> str:
    """Convert a human-readable hotkey like 'Ctrl+Shift+S' to a Tk bind sequence."""
    platform = platform or sys.platform
    text = (text or "").strip()
    if not text:
        return ""
    parts = [part for part in text.replace(" ", "").split("+") if part]
    if not parts:
        return ""
    key = parts[-1]
    modifier_map = _modifier_map(platform)
    modifiers: list[str] = []
    for modifier in parts[:-1]:
        normalized = modifier_map.get(modifier.lower())
        if normalized and normalized not in modifiers:
            modifiers.append(normalized)
    return "<" + "-".join([*modifiers, normalize_key(key)]) + ">"


def _keysym_to_display(keysym: str, shifted: bool = False) -> str:
    """Convert a Tk keysym to a human-readable key label."""
    if not keysym:
        return ""
    if shifted and keysym in _SHIFT_SYMBOLS:
        return _SHIFT_SYMBOLS[keysym]
    if len(keysym) == 1:
        return keysym.upper()
    return _KEYSYM_DISPLAY.get(keysym, keysym)


def hotkey_from_event(state: int, keysym: str, platform: str | None = None) -> str:
    """Convert a Tk KeyPress event into a human-readable hotkey like 'Ctrl+Shift+S'.

    Returns an empty string when the event is a bare modifier key (Shift alone, etc.)
    or otherwise unusable, so callers can keep waiting for a real key.
    """
    platform = platform or sys.platform
    if not keysym or keysym in _MODIFIER_KEYSYMS:
        return ""
    spec = _modifier_spec(platform)
    modifiers: list[str] = []
    if platform == "darwin":
        if state & spec.primary_mask:
            modifiers.append(spec.primary_label)
        if state & _CONTROL_MASK:
            modifiers.append("Ctrl")
        if state & _SHIFT_MASK:
            modifiers.append("Shift")
        if state & spec.secondary_mask:
            modifiers.append(spec.secondary_label)
    else:
        if state & _CONTROL_MASK:
            modifiers.append("Ctrl")
        if state & _SHIFT_MASK:
            modifiers.append("Shift")
        if state & spec.secondary_mask:
            modifiers.append(spec.secondary_label)
        if state & spec.primary_mask:
            modifiers.append(spec.primary_label)
    key = _keysym_to_display(keysym, shifted=bool(state & _SHIFT_MASK))
    if not key:
        return ""
    return "+".join([*modifiers, key])


def safe_device_name(device: Device) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", device.display_name).strip() or "android-device"


def display_label(display: Display) -> str:
    label = f"屏幕 {display.display_id} · {display.width}×{display.height}"
    if display.is_virtual:
        label += " · 虚拟屏"
    return label


def resolve_displays(
    displays: list[Display], selected_ids: set[int] | None = None
) -> list[Display]:
    """Return the displays whose ids are selected; None/omitted means all."""
    if not displays:
        return []
    if selected_ids is None:
        return list(displays)
    return [display for display in displays if display.display_id in selected_ids]


def build_output_name(
    safe_name: str, display_id: int, stamp: str, suffix: str, include_display: bool
) -> str:
    if include_display:
        return f"{safe_name}-display-{display_id}-{stamp}{suffix}"
    return f"{safe_name}-{stamp}{suffix}"


@dataclass
class RecordingJob:
    process: subprocess.Popen[bytes]
    remote_path: str
    target_path: str
    display_id: int


@dataclass
class RecordingGroup:
    jobs: list[RecordingJob]
    finalizing: bool = False


class AndroidMirrorApp(tk.Tk):
    BG = "#111315"
    PANEL = "#191c1f"
    PANEL_2 = "#202428"
    BORDER = "#30363b"
    TEXT = "#f3f5f6"
    MUTED = "#9ba5ad"
    ACCENT = "#36c78b"
    ACCENT_HOVER = "#43d99a"
    WARNING = "#f0b45a"

    def __init__(self) -> None:
        super().__init__()
        self.title("Android Mirror")
        self.geometry("980x860")
        self.minsize(900, 600)
        self.configure(bg=self.BG)
        self.runtime = ScrcpyRuntime(APP_DIR)
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.devices: dict[str, Device] = {}
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.recordings: dict[str, RecordingGroup] = {}
        self.display_processes: dict[tuple[str, int], subprocess.Popen[bytes]] = {}
        self.display_cache: dict[str, list[Display]] = {}
        self.multi_window: tk.Toplevel | None = None
        self.multi_serial: str | None = None
        self.multi_displays: list[Display] = []
        self.multi_labels: dict[int, tk.Label] = {}
        self.multi_photos: dict[int, tk.PhotoImage] = {}
        self.multi_stop = threading.Event()
        self.installing = False
        self.refreshing = False
        self.config = load_config()
        self._hotkey_sequence = ""
        self.display_vars: dict[int, tk.BooleanVar] = {}
        self._display_loading: set[str] = set()
        self._configure_styles()
        self._build_ui()
        self._bind_hotkey(self.config.get("screenshot_hotkey", DEFAULT_HOTKEY))
        self.after(100, self._drain_events)
        self.after(1000, self._poll_recordings)
        self.after(400, self._initial_load)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background=self.BG)
        style.configure("Panel.TFrame", background=self.PANEL)
        style.configure("TLabel", background=self.BG, foreground=self.TEXT, font=(UI_FONT, 10))
        style.configure("Muted.TLabel", foreground=self.MUTED)
        style.configure("Title.TLabel", foreground=self.TEXT, font=(UI_FONT_BOLD, 22))
        style.configure("Section.TLabel", background=self.PANEL, foreground=self.TEXT, font=(UI_FONT_BOLD, 11))
        style.configure("Status.TLabel", background=self.PANEL_2, foreground=self.MUTED, padding=(12, 8))
        style.configure(
            "TButton", background=self.PANEL_2, foreground=self.TEXT, bordercolor=self.BORDER,
            focusthickness=0, focuscolor=self.PANEL_2, padding=(14, 9), font=(UI_FONT_BOLD, 9)
        )
        style.map("TButton", background=[("active", "#2a3035"), ("disabled", self.PANEL)])
        style.configure(
            "Accent.TButton", background=self.ACCENT, foreground="#07130e", bordercolor=self.ACCENT,
            padding=(18, 10), font=(UI_FONT_BOLD, 10)
        )
        style.map("Accent.TButton", background=[("active", self.ACCENT_HOVER), ("disabled", "#426357")])
        style.configure("TCheckbutton", background=self.PANEL, foreground=self.TEXT, font=(UI_FONT, 9))
        style.map("TCheckbutton", background=[("active", self.PANEL)])
        style.configure("TCombobox", fieldbackground=self.PANEL_2, background=self.PANEL_2, foreground=self.TEXT,
                        arrowcolor=self.MUTED, bordercolor=self.BORDER, padding=6)
        style.map("TCombobox", fieldbackground=[("readonly", self.PANEL_2)], foreground=[("readonly", self.TEXT)])
        style.configure("Treeview", background=self.PANEL, fieldbackground=self.PANEL, foreground=self.TEXT,
                        bordercolor=self.BORDER, rowheight=38, font=(UI_FONT, 10))
        style.configure("Treeview.Heading", background=self.PANEL_2, foreground=self.MUTED,
                        bordercolor=self.BORDER, font=(UI_FONT_BOLD, 9), padding=8)
        style.map("Treeview", background=[("selected", "#285743")], foreground=[("selected", self.TEXT)])
        style.configure("Horizontal.TProgressbar", background=self.ACCENT, troughcolor=self.PANEL_2, bordercolor=self.PANEL_2)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=(28, 24, 28, 22))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 20))
        title_group = ttk.Frame(header)
        title_group.pack(side="left")
        ttk.Label(title_group, text="Android Mirror", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title_group, text="Android 设备投屏与控制", style="Muted.TLabel").pack(anchor="w", pady=(3, 0))
        self.install_button = ttk.Button(header, text="安装投屏组件", command=self._install_runtime)
        self.install_button.pack(side="right", padx=(8, 0))
        self.multi_button = ttk.Button(header, text="多屏窗口", command=self.show_multi_screen)
        self.multi_button.pack(side="right", padx=(8, 0))
        ttk.Button(header, text="刷新设备", command=self.refresh_devices).pack(side="right")

        device_panel = ttk.Frame(outer, style="Panel.TFrame", padding=1)
        device_panel.pack(fill="both", expand=True)
        table_header = ttk.Frame(device_panel, style="Panel.TFrame", padding=(16, 13))
        table_header.pack(fill="x")
        ttk.Label(table_header, text="已连接设备", style="Section.TLabel").pack(side="left")
        self.device_count = ttk.Label(table_header, text="0 台", style="Section.TLabel")
        self.device_count.pack(side="right")

        columns = ("name", "serial", "connection", "state")
        self.tree = ttk.Treeview(
            device_panel, columns=columns, show="headings", selectmode="browse", height=5
        )
        self.tree.heading("name", text="设备")
        self.tree.heading("serial", text="序列号 / 地址")
        self.tree.heading("connection", text="连接方式")
        self.tree.heading("state", text="状态")
        self.tree.column("name", width=220, minwidth=140)
        self.tree.column("serial", width=300, minwidth=180)
        self.tree.column("connection", width=120, minwidth=100, anchor="center")
        self.tree.column("state", width=110, minwidth=90, anchor="center")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._on_device_select())
        self.tree.bind("<Double-1>", lambda _event: self.start_mirror())

        controls = ttk.Frame(outer)
        controls.pack(fill="x", pady=(18, 0))
        left = ttk.Frame(controls, style="Panel.TFrame", padding=(16, 14))
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))
        right = ttk.Frame(controls, style="Panel.TFrame", padding=(16, 14))
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))

        ttk.Label(left, text="无线连接", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        self.address_var = tk.StringVar()
        self.address_entry = tk.Entry(left, textvariable=self.address_var, bg=self.PANEL_2, fg=self.TEXT,
                                      insertbackground=self.TEXT, relief="flat", font=(UI_FONT, 10))
        self.address_entry.grid(row=1, column=0, sticky="ew", ipady=8)
        self.address_entry.insert(0, "192.168.1.20:5555")
        ttk.Button(left, text="连接", command=self.connect_wireless).grid(row=1, column=1, padx=(8, 0))
        self.tcpip_button = ttk.Button(left, text="USB 转无线", command=self.enable_wireless)
        self.tcpip_button.grid(row=1, column=2, padx=(8, 0))
        left.columnconfigure(0, weight=1)

        ttk.Label(right, text="投屏参数", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))
        self.size_var = tk.StringVar(value="1920")
        self.rate_var = tk.StringVar(value="8M")
        ttk.Label(right, text="分辨率", background=self.PANEL).grid(row=1, column=0, sticky="w")
        ttk.Combobox(right, textvariable=self.size_var, values=("1280", "1600", "1920", "2560"),
                     state="readonly", width=7).grid(row=1, column=1, padx=(7, 16))
        ttk.Label(right, text="码率", background=self.PANEL).grid(row=1, column=2, sticky="w")
        ttk.Combobox(right, textvariable=self.rate_var, values=("4M", "8M", "12M", "16M"),
                     state="readonly", width=6).grid(row=1, column=3, padx=(7, 0))
        self.audio_var = tk.BooleanVar(value=True)
        self.awake_var = tk.BooleanVar(value=True)
        self.screen_off_var = tk.BooleanVar(value=False)
        self.fullscreen_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right, text="声音", variable=self.audio_var).grid(row=2, column=0, sticky="w", pady=(12, 0))
        ttk.Checkbutton(right, text="保持唤醒", variable=self.awake_var).grid(row=2, column=1, sticky="w", pady=(12, 0))
        ttk.Checkbutton(right, text="手机熄屏", variable=self.screen_off_var).grid(row=2, column=2, sticky="w", pady=(12, 0))
        ttk.Checkbutton(right, text="全屏", variable=self.fullscreen_var).grid(row=2, column=3, sticky="w", pady=(12, 0))

        settings = ttk.Frame(outer, style="Panel.TFrame", padding=(16, 12))
        settings.pack(fill="x", pady=(18, 0))
        ttk.Label(settings, text="截图 / 录屏设置", style="Section.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 10)
        )
        ttk.Label(settings, text="截图快捷键", background=self.PANEL).grid(row=1, column=0, sticky="w")
        self.hotkey_var = tk.StringVar(value=self.config.get("screenshot_hotkey", DEFAULT_HOTKEY))
        self.hotkey_button = ttk.Button(settings, textvariable=self.hotkey_var, command=self._record_hotkey,
                                         width=20)
        self.hotkey_button.grid(row=1, column=1, columnspan=2, sticky="w", padx=(7, 0))

        ttk.Label(settings, text="屏幕", background=self.PANEL).grid(row=2, column=0, sticky="w", pady=(10, 0))
        self.display_frame = ttk.Frame(settings, style="Panel.TFrame")
        self.display_frame.grid(row=2, column=1, columnspan=3, sticky="w", padx=(7, 0), pady=(10, 0))

        save_dir = self.config.get("save_dir", "").strip() or DEFAULT_SAVE_DIR
        ttk.Label(settings, text="存放路径", background=self.PANEL).grid(row=3, column=0, sticky="w", pady=(10, 0))
        self.save_dir_var = tk.StringVar(value=save_dir)
        self.save_dir_entry = tk.Entry(settings, textvariable=self.save_dir_var, bg=self.PANEL_2, fg=self.TEXT,
                                       insertbackground=self.TEXT, relief="flat", font=(UI_FONT, 10), width=42)
        self.save_dir_entry.grid(row=3, column=1, sticky="w", ipady=6, padx=(7, 6), pady=(10, 0))
        self.save_dir_entry.bind("<FocusOut>", self._persist_config)
        ttk.Button(settings, text="浏览...", command=self._browse_save_dir).grid(row=3, column=2, sticky="w", pady=(10, 0))

        action_row = ttk.Frame(outer)
        action_row.pack(fill="x", pady=(18, 0))
        self.start_button = ttk.Button(action_row, text="开始投屏", style="Accent.TButton", command=self.start_mirror)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(action_row, text="停止", command=self.stop_mirror)
        self.stop_button.pack(side="left", padx=(8, 20))
        self.back_button = ttk.Button(action_row, text="返回", command=lambda: self.send_key("KEYCODE_BACK"))
        self.back_button.pack(side="left", padx=(0, 6))
        self.home_button = ttk.Button(action_row, text="主页", command=lambda: self.send_key("KEYCODE_HOME"))
        self.home_button.pack(side="left", padx=6)
        self.apps_button = ttk.Button(action_row, text="最近任务", command=lambda: self.send_key("KEYCODE_APP_SWITCH"))
        self.apps_button.pack(side="left", padx=6)
        self.screenshot_button = ttk.Button(action_row, text="截图", command=self.capture_screenshot)
        self.screenshot_button.pack(side="left", padx=(6, 0))
        self.record_button = ttk.Button(action_row, text="开始录屏", command=self.toggle_recording)
        self.record_button.pack(side="left", padx=(6, 0))

        self.progress = ttk.Progressbar(outer, mode="determinate")
        self.status_var = tk.StringVar(value="正在检查运行环境...")
        self.status = ttk.Label(outer, textvariable=self.status_var, style="Status.TLabel", anchor="w")
        self.status.pack(fill="x", pady=(16, 0))
        self._sync_buttons()

    def _initial_load(self) -> None:
        if self.runtime.installed:
            self.install_button.configure(text="组件已安装", state="disabled")
            self.refresh_devices()
        else:
            self.status_var.set("需要安装投屏组件，点击右上角“安装投屏组件”")

    def _selected_serial(self) -> str | None:
        selected = self.tree.selection()
        return selected[0] if selected else None

    def _sync_buttons(self) -> None:
        serial = self._selected_serial()
        ready = bool(serial and self.runtime.installed)
        running = bool(serial and serial in self.processes and self.processes[serial].poll() is None)
        recording = bool(serial and serial in self.recordings and not self.recordings[serial].finalizing)
        self.start_button.configure(state="normal" if ready and not running else "disabled")
        self.stop_button.configure(state="normal" if running else "disabled")
        key_state = "normal" if ready else "disabled"
        for button in (
            self.back_button,
            self.home_button,
            self.apps_button,
            self.screenshot_button,
            self.tcpip_button,
        ):
            button.configure(state=key_state)
        self.record_button.configure(
            text="停止录屏" if recording else "开始录屏",
            state=key_state if not (recording and self.recordings[serial].finalizing) else "disabled",
        )

    def _bind_hotkey(self, text: str) -> str:
        sequence = normalize_hotkey(text)
        if self._hotkey_sequence:
            try:
                self.unbind_all(self._hotkey_sequence)
            except tk.TclError:
                pass
        self._hotkey_sequence = sequence
        if sequence:
            self.bind_all(sequence, lambda _event: self._on_hotkey_screenshot())
        return sequence

    def _record_hotkey(self) -> None:
        dialog = tk.Toplevel(self)
        dialog.title("设置截图快捷键")
        dialog.configure(bg=self.BG)
        dialog.resizable(False, False)
        dialog.transient(self)
        body = ttk.Frame(dialog, padding=(32, 26))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="请按下想要的快捷键组合", style="Title.TLabel").pack()
        ttk.Label(body, text=f"例如 {DEFAULT_HOTKEY}，按 Esc 取消", style="Muted.TLabel").pack(pady=(6, 0))
        dialog.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dialog.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dialog.winfo_height()) // 2
        dialog.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        result: dict[str, str | None] = {"text": None}

        def on_key(event: tk.Event) -> None:
            if event.keysym == "Escape":
                dialog.destroy()
                return
            text = hotkey_from_event(int(event.state or 0), event.keysym)
            if text:
                result["text"] = text
                dialog.destroy()

        dialog.bind("<KeyPress>", on_key)
        dialog.grab_set()
        dialog.focus_force()
        self.wait_window(dialog)
        if result["text"]:
            self._set_hotkey(result["text"])

    def _set_hotkey(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        sequence = self._bind_hotkey(text)
        if not sequence:
            self.status_var.set("快捷键无效，请重试")
            return
        self.hotkey_var.set(text)
        self._persist_config()
        self.status_var.set(f"截图快捷键已设为 {text}")

    def _on_hotkey_screenshot(self, _event: object = None) -> None:
        serial = self._selected_serial()
        if not serial:
            return
        self.capture_screenshot()

    def _persist_config(self, _event: object = None) -> None:
        self.config["screenshot_hotkey"] = self.hotkey_var.get().strip()
        self.config["save_dir"] = self.save_dir_var.get().strip()
        save_config(self.config)

    def _browse_save_dir(self) -> None:
        initial = self.save_dir_var.get().strip() or str(Path.home())
        target = filedialog.askdirectory(parent=self, title="选择截屏/录屏存放目录", initialdir=initial)
        if not target:
            return
        self.save_dir_var.set(target)
        self._persist_config()
        self.status_var.set(f"存放路径已设为 {target}")

    def _save_dir(self) -> Path:
        value = self.save_dir_var.get().strip()
        return Path(value) if value else Path(DEFAULT_SAVE_DIR)

    def _on_device_select(self) -> None:
        self._sync_buttons()
        serial = self._selected_serial()
        if not serial:
            return
        if serial in self.display_cache:
            self._populate_display_checkboxes(self.display_cache[serial])
        else:
            self._reset_display_checkboxes()
            self._load_display_options(serial)

    def _clear_display_checkboxes(self) -> None:
        for child in self.display_frame.winfo_children():
            child.destroy()

    def _reset_display_checkboxes(self) -> None:
        self._clear_display_checkboxes()
        self.display_vars = {}
        ttk.Label(self.display_frame, text="读取显示屏中...", style="Muted.TLabel").pack(side="left")

    def _populate_display_checkboxes(self, displays: list[Display]) -> None:
        self._clear_display_checkboxes()
        present = {display.display_id for display in displays}
        self.display_vars = {did: var for did, var in self.display_vars.items() if did in present}
        for display in displays:
            var = self.display_vars.get(display.display_id)
            if var is None:
                var = tk.BooleanVar(value=True)
                self.display_vars[display.display_id] = var
            ttk.Checkbutton(
                self.display_frame, text=display_label(display), variable=var
            ).pack(side="left", padx=(0, 14))

    def _resolve_displays(self, displays: list[Display]) -> list[Display]:
        selected = {display_id for display_id, var in self.display_vars.items() if var.get()}
        return resolve_displays(displays, selected)

    def _load_display_options(self, serial: str) -> None:
        if serial in self.display_cache or serial in self._display_loading:
            return
        self._display_loading.add(serial)

        def runner(s: str = serial) -> None:
            try:
                displays = self.runtime.list_displays(s)
            except Exception:
                displays = None
            self.events.put(("display_options", (s, displays)))

        threading.Thread(target=runner, daemon=True).start()

    def _run_thread(self, task: Callable[[], object], event_name: str) -> None:
        def runner() -> None:
            try:
                self.events.put((event_name, task()))
            except Exception as exc:
                self.events.put(("error", exc))
        threading.Thread(target=runner, daemon=True).start()

    def _install_runtime(self) -> None:
        if self.installing:
            return
        self.installing = True
        self.install_button.configure(state="disabled", text="正在安装...")
        self.progress.pack(fill="x", before=self.status, pady=(16, 0))
        self.status_var.set("正在获取官方 scrcpy 组件...")

        def progress(current: int, total: int) -> None:
            self.events.put(("progress", (current, total)))

        self._run_thread(lambda: self.runtime.install_latest(progress), "installed")

    def refresh_devices(self) -> None:
        if not self.runtime.installed:
            self.status_var.set("请先安装投屏组件")
            return
        if self.refreshing:
            return
        self.refreshing = True
        self.status_var.set("正在查找 Android 设备...")
        self._run_thread(self.runtime.list_devices, "devices")

    def _render_devices(self, devices: list[Device]) -> None:
        selected = self._selected_serial()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.devices = {device.serial: device for device in devices}
        for device in devices:
            connection = "无线" if ":" in device.serial else "USB"
            state_label = {"device": "可用", "offline": "离线", "unauthorized": "待授权"}.get(device.state, device.state)
            self.tree.insert("", "end", iid=device.serial,
                             values=(device.display_name, device.serial, connection, state_label))
        if selected and selected in self.devices:
            self.tree.selection_set(selected)
        elif devices:
            self.tree.selection_set(devices[0].serial)
        usable = sum(device.state == "device" for device in devices)
        self.device_count.configure(text=f"{len(devices)} 台")
        if not devices:
            self.status_var.set("未发现设备：请连接 USB 并在手机上允许 USB 调试")
        elif usable != len(devices):
            self.status_var.set("设备需要授权或已离线，请检查手机上的 USB 调试提示")
        else:
            self.status_var.set(f"已发现 {usable} 台可用设备")
        current = self._selected_serial()
        if current:
            self._load_display_options(current)
        self._sync_buttons()

    def connect_wireless(self) -> None:
        address = self.address_var.get().strip()
        self.status_var.set(f"正在连接 {address}...")
        self._run_thread(lambda: self.runtime.connect(address), "connected")

    def enable_wireless(self) -> None:
        serial = self._selected_serial()
        if not serial:
            return
        if ":" in serial:
            self.status_var.set("当前设备已经通过无线连接")
            return
        self.status_var.set("正在为设备开启 5555 端口...")
        self._run_thread(lambda: self.runtime.enable_tcpip(serial), "tcpip")

    def start_mirror(self) -> None:
        serial = self._selected_serial()
        if not serial:
            self.status_var.set("请先选择设备")
            return
        device = self.devices.get(serial)
        if not device or device.state != "device":
            self.status_var.set("设备当前不可用，请完成 USB 调试授权")
            return
        options = MirrorOptions(
            max_size=int(self.size_var.get()), video_bit_rate=self.rate_var.get(),
            audio=self.audio_var.get(), fullscreen=self.fullscreen_var.get(),
            turn_screen_off=self.screen_off_var.get(), stay_awake=self.awake_var.get(),
        )
        try:
            process = self.runtime.launch(serial, options)
        except Exception as exc:
            self._show_error(exc)
            return
        self.processes[serial] = process
        self.status_var.set(f"投屏已启动：{device.display_name}，可在投屏窗口中点击、滑动和输入")
        self._sync_buttons()
        threading.Thread(target=self._watch_process, args=(serial, process), daemon=True).start()

    def _watch_process(self, serial: str, process: subprocess.Popen[bytes]) -> None:
        return_code = process.wait()
        self.events.put(("process_exit", (serial, process, return_code)))

    def stop_mirror(self) -> None:
        serial = self._selected_serial()
        process = self.processes.get(serial or "")
        if process and process.poll() is None:
            process.terminate()
            self.status_var.set("正在停止投屏...")

    def send_key(self, keycode: str) -> None:
        serial = self._selected_serial()
        if not serial:
            return
        self._run_thread(lambda: self.runtime.keyevent(serial, keycode), "key_sent")

    def capture_screenshot(self) -> None:
        serial = self._selected_serial()
        device = self.devices.get(serial or "")
        if not serial or not device or device.state != "device":
            self.status_var.set("请选择一台可用设备")
            return
        safe_name = re.sub(r'[<>:"/\\|?*]', "_", device.display_name).strip() or "android-device"
        default_name = f"{safe_name}-{datetime.now():%Y%m%d-%H%M%S}.png"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="保存设备截图",
            initialfile=default_name,
            defaultextension=".png",
            filetypes=(("PNG 图片", "*.png"), ("所有文件", "*.*")),
        )
        if not target:
            return
        self.status_var.set("正在获取设备截图...")
        self.screenshot_button.configure(state="disabled")
        self._run_thread(lambda: self._save_screenshot(serial, target), "screenshot_saved")

    def _save_screenshot(self, serial: str, target: str) -> str:
        image_data = self.runtime.screenshot(serial)
        Path(target).write_bytes(image_data)
        return target

    def toggle_recording(self) -> None:
        serial = self._selected_serial()
        device = self.devices.get(serial or "")
        if not serial or not device or device.state != "device":
            self.status_var.set("请选择一台可用设备")
            return
        job = self.recordings.get(serial)
        if job and not job.finalizing:
            self.stop_recording(serial, job)
            return
        safe_name = re.sub(r'[<>:"/\\|?*]', "_", device.display_name).strip() or "android-device"
        default_name = f"{safe_name}-recording-{datetime.now():%Y%m%d-%H%M%S}.mp4"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="保存设备录屏",
            initialfile=default_name,
            defaultextension=".mp4",
            filetypes=(("MP4 视频", "*.mp4"), ("所有文件", "*.*")),
        )
        if not target:
            return
        remote_path = f"/sdcard/AndroidMirror-{datetime.now():%Y%m%d%H%M%S}-{serial.replace(':', '_')}.mp4"
        try:
            process = self.runtime.start_recording(serial, remote_path)
        except Exception as exc:
            self._show_error(exc)
            return
        self.recordings[serial] = RecordingJob(process, remote_path, target)
        self.status_var.set("正在录屏，点击“停止录屏”后保存 MP4...")
        self._sync_buttons()

    def stop_recording(self, serial: str, job: RecordingJob) -> None:
        if job.finalizing:
            return
        job.finalizing = True
        self.status_var.set("正在停止录屏并传回 MP4...")
        self._sync_buttons()
        self._run_thread(lambda: self._finalize_recording(serial, job), "recording_saved")

    def _finalize_recording(self, serial: str, job: RecordingJob) -> tuple[str, str]:
        try:
            self.runtime.stop_recording(serial)
            try:
                job.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                job.process.kill()
                job.process.wait(timeout=5)
            self.runtime.pull_recording(serial, job.remote_path, Path(job.target_path))
            return serial, job.target_path
        finally:
            try:
                self.runtime.remove_remote_file(serial, job.remote_path)
            except MirrorError:
                pass

    def _poll_recordings(self) -> None:
        for serial, job in list(self.recordings.items()):
            if job.process.poll() is not None and not job.finalizing:
                self.stop_recording(serial, job)
        self.after(1000, self._poll_recordings)

    # Multi-display, screenshot, and grouped recording workflows.
    def _load_displays(self, serial: str, event_name: str) -> None:
        self.status_var.set("正在读取车机显示屏列表...")
        self._run_thread(lambda: self.runtime.list_displays(serial), event_name)

    def show_multi_screen(self) -> None:
        serial = self._selected_serial()
        device = self.devices.get(serial or "")
        if not serial or not device or device.state != "device":
            self.status_var.set("请选择一台可用设备")
            return
        self.multi_serial = serial
        self._load_displays(serial, "multi_displays")

    def _open_multi_window(self, displays: list[Display]) -> None:
        if self.multi_window and self.multi_window.winfo_exists():
            self.multi_window.destroy()
        window = tk.Toplevel(self)
        window.title(f"多屏窗口 - {self.multi_serial}")
        window.geometry("1120x780")
        window.configure(bg=self.BG)
        window.protocol("WM_DELETE_WINDOW", self._close_multi_window)
        self.multi_window = window
        self.multi_displays = displays
        self.multi_labels = {}
        self.multi_photos = {}
        self.multi_stop.set()
        self.multi_stop = threading.Event()
        ttk.Label(window, text=f"全部显示屏（{len(displays)} 个）  点击画面可打开对应控制窗口", style="Title.TLabel").pack(
            anchor="w", padx=20, pady=(18, 10)
        )
        grid = ttk.Frame(window, style="Panel.TFrame", padding=10)
        grid.pack(fill="both", expand=True, padx=20, pady=(0, 20))
        for index, display in enumerate(displays):
            tile = ttk.Frame(grid, style="Panel.TFrame", padding=8)
            tile.grid(row=index // 2, column=index % 2, sticky="nsew", padx=6, pady=6)
            grid.columnconfigure(index % 2, weight=1)
            grid.rowconfigure(index // 2, weight=1)
            title = f"屏幕 {display.display_id}  ·  {display.width}×{display.height}"
            if display.is_virtual:
                title += "  ·  虚拟屏"
            ttk.Label(tile, text=title, style="Section.TLabel").pack(anchor="w", pady=(0, 6))
            label = tk.Label(tile, text="正在获取画面...", bg="#0b0d0e", fg=self.MUTED,
                             width=46, height=12, cursor="hand2")
            label.pack(fill="both", expand=True)
            label.bind("<Button-1>", lambda _event, item=display: self.start_display_mirror(self.multi_serial or "", item))
            self.multi_labels[display.display_id] = label
        threading.Thread(target=self._multi_capture_loop, daemon=True).start()

    def _multi_capture_loop(self) -> None:
        serial = self.multi_serial
        displays = list(self.multi_displays)
        stop = self.multi_stop
        if not serial:
            return
        while not stop.is_set():
            for display in displays:
                if stop.is_set():
                    return
                try:
                    image = self.runtime.screenshot(serial, display.display_id)
                    self.events.put(("multi_frame", (serial, display.display_id, image)))
                except Exception:
                    self.events.put(("multi_frame_error", (serial, display.display_id)))
            time.sleep(0.25)

    def _close_multi_window(self) -> None:
        self.multi_stop.set()
        if self.multi_window and self.multi_window.winfo_exists():
            self.multi_window.destroy()
        self.multi_window = None
        self.multi_labels = {}
        self.multi_photos = {}

    def _render_multi_frame(self, serial: str, display_id: int, image: bytes) -> None:
        if serial != self.multi_serial or not self.multi_window or not self.multi_window.winfo_exists():
            return
        label = self.multi_labels.get(display_id)
        if not label:
            return
        photo = tk.PhotoImage(data=base64.b64encode(image).decode("ascii"))
        factor = max(1, math.ceil(max(photo.width(), photo.height()) / 520))
        if factor > 1:
            photo = photo.subsample(factor, factor)
        self.multi_photos[display_id] = photo
        label.configure(image=photo, text="")

    def start_display_mirror(self, serial: str, display: Display) -> None:
        device = self.devices.get(serial)
        if not device or device.state != "device":
            return
        key = (serial, display.display_id)
        process = self.display_processes.get(key)
        if process and process.poll() is None:
            return
        options = MirrorOptions(
            max_size=int(self.size_var.get()), video_bit_rate=self.rate_var.get(),
            audio=self.audio_var.get(), fullscreen=self.fullscreen_var.get(),
            turn_screen_off=False, stay_awake=self.awake_var.get(),
        )
        try:
            logical_id = display.logical_id if display.logical_id >= 0 else display.display_id
            process = self.runtime.launch(serial, options, display_id=logical_id)
        except Exception as exc:
            self._show_error(exc)
            return
        self.display_processes[key] = process
        threading.Thread(target=self._watch_display_process, args=(key, process), daemon=True).start()

    def _watch_display_process(self, key: tuple[str, int], process: subprocess.Popen[bytes]) -> None:
        return_code = process.wait()
        self.events.put(("display_process_exit", (key, process, return_code)))

    def capture_screenshot(self) -> None:
        serial = self._selected_serial()
        device = self.devices.get(serial or "")
        if not serial or not device or device.state != "device":
            self.status_var.set("请选择一台可用设备")
            return
        if serial in self.display_cache:
            self._begin_screenshot(serial, self.display_cache[serial])
        else:
            self._load_displays(serial, "screenshot_displays")

    def _begin_screenshot(self, serial: str, displays: list[Display]) -> None:
        self._populate_display_checkboxes(displays)
        selected = self._resolve_displays(displays)
        if not selected:
            self._show_error(MirrorError("没有可用显示屏"))
            return
        safe = safe_device_name(self.devices[serial])
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output_dir = self._save_dir()
        all_screens = len(selected) > 1
        self.status_var.set("正在获取设备截图...")
        self._run_thread(
            lambda: self._save_screenshots(serial, selected, output_dir, all_screens),
            "screenshots_saved",
        )

    def _save_screenshots(self, serial: str, displays: list[Display], output_dir: Path, all_screens: bool) -> tuple[str, int]:
        safe = safe_device_name(self.devices[serial])
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output_dir.mkdir(parents=True, exist_ok=True)
        for display in displays:
            name = build_output_name(safe, display.display_id, stamp, ".png", all_screens)
            (output_dir / name).write_bytes(self.runtime.screenshot(serial, display.display_id))
        return str(output_dir), len(displays)

    def toggle_recording(self) -> None:
        serial = self._selected_serial()
        device = self.devices.get(serial or "")
        if not serial or not device or device.state != "device":
            self.status_var.set("请选择一台可用设备")
            return
        group = self.recordings.get(serial)
        if group and not group.finalizing:
            self.stop_recording(serial, group)
            return
        if serial in self.display_cache:
            self._begin_recording(serial, self.display_cache[serial])
        else:
            self._load_displays(serial, "recording_displays")

    def _begin_recording(self, serial: str, displays: list[Display]) -> None:
        self._populate_display_checkboxes(displays)
        selected = self._resolve_displays(displays)
        if not selected:
            self._show_error(MirrorError("没有可用显示屏"))
            return
        safe = safe_device_name(self.devices[serial])
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        all_screens = len(selected) > 1
        output_dir = self._save_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        jobs: list[RecordingJob] = []
        try:
            for display in selected:
                remote = f"/sdcard/AndroidMirror-{stamp}-{serial.replace(':', '_')}-{display.display_id}.mp4"
                name = build_output_name(safe, display.display_id, stamp, ".mp4", all_screens)
                local = str(output_dir / name)
                process = self.runtime.start_recording(serial, remote, display_id=display.display_id)
                jobs.append(RecordingJob(process, remote, local, display.display_id))
        except Exception as exc:
            try:
                self.runtime.stop_recording(serial)
            except MirrorError:
                pass
            for job in jobs:
                try:
                    self.runtime.remove_remote_file(serial, job.remote_path)
                except MirrorError:
                    pass
            self._show_error(exc)
            return
        self.recordings[serial] = RecordingGroup(jobs)
        self.status_var.set(f"正在录制 {len(jobs)} 个屏幕，点击“停止录屏”后保存 MP4...")
        self._sync_buttons()

    def stop_recording(self, serial: str, group: RecordingGroup) -> None:
        if group.finalizing:
            return
        group.finalizing = True
        self.status_var.set("正在停止录屏并传回 MP4...")
        self._sync_buttons()
        self._run_thread(lambda: self._finalize_recording(serial, group), "recording_saved")

    def _finalize_recording(self, serial: str, group: RecordingGroup) -> tuple[str, list[str]]:
        saved: list[str] = []
        try:
            self.runtime.stop_recording(serial)
            for job in group.jobs:
                try:
                    job.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    job.process.kill()
                    job.process.wait(timeout=5)
                self.runtime.pull_recording(serial, job.remote_path, Path(job.target_path))
                saved.append(job.target_path)
            return serial, saved
        finally:
            for job in group.jobs:
                try:
                    self.runtime.remove_remote_file(serial, job.remote_path)
                except MirrorError:
                    pass

    def _poll_recordings(self) -> None:
        for serial, group in list(self.recordings.items()):
            if any(job.process.poll() is not None for job in group.jobs) and not group.finalizing:
                self.stop_recording(serial, group)
        self.after(1000, self._poll_recordings)

    def _drain_events(self) -> None:
        try:
            while True:
                name, payload = self.events.get_nowait()
                if name == "progress":
                    current, total = payload  # type: ignore[misc]
                    self.progress.configure(maximum=max(total, 1), value=current)
                    percent = int(current * 100 / total) if total else 0
                    self.status_var.set(f"正在下载投屏组件... {percent}%")
                elif name == "installed":
                    self.installing = False
                    self.progress.pack_forget()
                    self.install_button.configure(text="组件已安装", state="disabled")
                    self.status_var.set("组件安装完成，正在查找设备...")
                    self.refresh_devices()
                elif name == "devices":
                    self.refreshing = False
                    self._render_devices(payload)  # type: ignore[arg-type]
                elif name == "connected":
                    self.status_var.set(str(payload))
                    self.after(400, self.refresh_devices)
                elif name == "tcpip":
                    address = str(payload)
                    self.address_var.set(address)
                    self.status_var.set(f"无线端口已开启，正在连接 {address}...")
                    self._run_thread(lambda a=address: self.runtime.connect(a), "connected")
                elif name == "screenshot_displays":
                    serial = self._selected_serial()
                    if serial:
                        self.display_cache[serial] = payload  # type: ignore[assignment]
                        self._populate_display_checkboxes(payload)  # type: ignore[arg-type]
                        self._begin_screenshot(serial, payload)  # type: ignore[arg-type]
                elif name == "recording_displays":
                    serial = self._selected_serial()
                    if serial:
                        self.display_cache[serial] = payload  # type: ignore[assignment]
                        self._populate_display_checkboxes(payload)  # type: ignore[arg-type]
                        self._begin_recording(serial, payload)  # type: ignore[arg-type]
                elif name == "display_options":
                    serial, displays = payload  # type: ignore[misc]
                    self._display_loading.discard(serial)
                    if serial == self._selected_serial() and displays:
                        self.display_cache[serial] = displays
                        self._populate_display_checkboxes(displays)
                elif name == "multi_displays":
                    self._open_multi_window(payload)  # type: ignore[arg-type]
                elif name == "multi_frame":
                    serial, display_id, image = payload  # type: ignore[misc]
                    self._render_multi_frame(serial, display_id, image)
                elif name == "multi_frame_error":
                    pass
                elif name == "screenshots_saved":
                    target, count = payload  # type: ignore[misc]
                    self.status_var.set(f"已保存 {count} 张截图：{target}")
                    self._sync_buttons()
                elif name == "display_process_exit":
                    key, process, _return_code = payload  # type: ignore[misc]
                    if self.display_processes.get(key) is process:
                        self.display_processes.pop(key, None)
                elif name == "key_sent":
                    pass
                elif name == "screenshot_saved":
                    self.status_var.set(f"截图已保存：{payload}")
                    self._sync_buttons()
                elif name == "recording_saved":
                    serial, target = payload  # type: ignore[misc]
                    self.recordings.pop(str(serial), None)
                    self.status_var.set(f"录屏已保存：{target}")
                    self._sync_buttons()
                elif name == "process_exit":
                    serial, process, return_code = payload  # type: ignore[misc]
                    if self.processes.get(serial) is process:
                        self.processes.pop(serial, None)
                    self.status_var.set("投屏窗口已关闭" if return_code == 0 else f"投屏进程已退出，代码 {return_code}")
                    self._sync_buttons()
                elif name == "error":
                    self.installing = False
                    self.refreshing = False
                    self.progress.pack_forget()
                    if not self.runtime.installed:
                        self.install_button.configure(text="重新安装", state="normal")
                    self._show_error(payload)
        except queue.Empty:
            pass
        self.after(100, self._drain_events)

    def _show_error(self, error: object) -> None:
        message = str(error) or error.__class__.__name__
        for job in self.recordings.values():
            job.finalizing = False
        self.status_var.set(message)
        messagebox.showerror("Android Mirror", message, parent=self)
        self._sync_buttons()

    def _on_close(self) -> None:
        self._persist_config()
        active_recordings = [job for job in self.recordings.values() if not job.finalizing]
        if active_recordings:
            messagebox.showinfo("录屏进行中", "请先点击“停止录屏”并等待文件保存完成，再退出程序。", parent=self)
            return
        running = [process for process in self.processes.values() if process.poll() is None]
        if running and not messagebox.askyesno("退出", "仍有投屏窗口正在运行，确定全部关闭吗？", parent=self):
            return
        for process in running:
            process.terminate()
        for process in self.display_processes.values():
            if process.poll() is None:
                process.terminate()
        self._close_multi_window()
        self.destroy()


if __name__ == "__main__":
    try:
        AndroidMirrorApp().mainloop()
    except MirrorError as exc:
        messagebox.showerror("Android Mirror", str(exc))
