from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable


GITHUB_LATEST_RELEASE = "https://api.github.com/repos/Genymobile/scrcpy/releases/latest"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Android's built-in screenrecord only accepts --time-limit inside [1, 180].
# Anything outside that range makes it exit immediately with
# "Time limit Ns outside acceptable range [1,180]" and it never creates the
# output file, which then only shows up as "failed to stat remote object"
# when the recording is pulled.
SCREENRECORD_MAX_TIME_LIMIT = 180


def platform_machine() -> str:
    machine = platform.machine().lower()
    aliases = {
        "amd64": "x86_64",
        "x64": "x86_64",
        "x86": "x86",
        "i386": "x86",
        "i486": "x86",
        "i586": "x86",
        "i686": "x86",
        "aarch64": "arm64",
        "armv7l": "armv7",
    }
    return aliases.get(machine, machine)


class MirrorError(RuntimeError):
    pass


@dataclass(frozen=True)
class Device:
    serial: str
    state: str
    model: str = ""
    product: str = ""
    transport_id: str = ""

    @property
    def display_name(self) -> str:
        return self.model.replace("_", " ") or self.product or self.serial


@dataclass(frozen=True)
class MirrorOptions:
    max_size: int = 1920
    video_bit_rate: str = "8M"
    audio: bool = True
    fullscreen: bool = False
    turn_screen_off: bool = False
    stay_awake: bool = True


@dataclass(frozen=True)
class Display:
    display_id: int
    name: str
    width: int
    height: int
    state: str = "ON"
    display_type: str = "UNKNOWN"
    is_virtual: bool = False
    logical_id: int = -1


def parse_adb_devices(output: str) -> list[Device]:
    devices: list[Device] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        properties: dict[str, str] = {}
        for item in parts[2:]:
            if ":" in item:
                key, value = item.split(":", 1)
                properties[key] = value
        devices.append(
            Device(
                serial=serial,
                state=state,
                model=properties.get("model", ""),
                product=properties.get("product", ""),
                transport_id=properties.get("transport_id", ""),
            )
        )
    return devices


def build_scrcpy_command(executable: Path, serial: str, options: MirrorOptions) -> list[str]:
    if not serial:
        raise ValueError("serial must not be empty")
    command = [
        str(executable),
        f"--serial={serial}",
        f"--max-size={options.max_size}",
        f"--video-bit-rate={options.video_bit_rate}",
        f"--window-title=Android Mirror - {serial}",
    ]
    if not options.audio:
        command.append("--no-audio")
    if options.fullscreen:
        command.append("--fullscreen")
    if options.turn_screen_off:
        command.append("--turn-screen-off")
    if options.stay_awake:
        command.append("--stay-awake")
    return command


class ScrcpyRuntime:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()
        self.tools_dir = self.base_dir / "tools"
        self.scrcpy_name = "scrcpy.exe" if os.name == "nt" else "scrcpy"
        self.adb_name = "adb.exe" if os.name == "nt" else "adb"
        # Per-device cache for screenrecord capability probes.
        self._screenrecord_display_flag: dict[str, bool] = {}

    def find_scrcpy(self) -> Path | None:
        candidates = sorted(
            self.tools_dir.glob(f"scrcpy*/{self.scrcpy_name}"),
            reverse=True,
        )
        if candidates:
            return candidates[0]
        found = shutil.which("scrcpy")
        return Path(found) if found else None

    def find_adb(self) -> Path | None:
        scrcpy = self.find_scrcpy()
        if scrcpy:
            bundled = scrcpy.parent / self.adb_name
            if bundled.exists():
                return bundled
        found = shutil.which("adb")
        return Path(found) if found else None

    @property
    def installed(self) -> bool:
        return self.find_scrcpy() is not None and self.find_adb() is not None

    def platform_asset_spec(self) -> tuple[str, str, str]:
        """Return the scrcpy asset prefix, archive suffix, and executable name."""
        system = sys.platform
        machine = platform_machine()
        if os.name == "nt":
            if machine == "x86_64":
                return "scrcpy-win64-", ".zip", "scrcpy.exe"
            if machine == "x86":
                return "scrcpy-win32-", ".zip", "scrcpy.exe"
        elif system == "darwin":
            if machine == "arm64":
                return "scrcpy-macos-aarch64-", ".tar.gz", "scrcpy"
            if machine == "x86_64":
                return "scrcpy-macos-x86_64-", ".tar.gz", "scrcpy"
        elif system.startswith("linux"):
            if machine == "x86_64":
                return "scrcpy-linux-x86_64-", ".tar.gz", "scrcpy"
        raise MirrorError(
            f"当前平台 {system}/{machine} 没有官方 scrcpy 预编译包；"
            "请手动安装 scrcpy 和 ADB，并确保它们在 PATH 中"
        )

    def install_latest(self, progress: Callable[[int, int], None] | None = None) -> Path:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "android-mirror"}
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            GITHUB_LATEST_RELEASE,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                release = json.load(response)
        except Exception as exc:
            raise MirrorError(f"无法查询 scrcpy 最新版本: {exc}") from exc

        asset_prefix, archive_suffix, executable_name = self.platform_asset_spec()
        asset = next(
            (
                item
                for item in release.get("assets", [])
                if item.get("name", "").startswith(asset_prefix)
                and item.get("name", "").endswith(archive_suffix)
            ),
            None,
        )
        if not asset:
            raise MirrorError(
                f"最新版本中没有找到适用于当前平台的 scrcpy 安装包：{asset_prefix}*{archive_suffix}"
            )

        self.tools_dir.mkdir(parents=True, exist_ok=True)
        archive_path = self.tools_dir / asset["name"]
        download_request = urllib.request.Request(
            asset["browser_download_url"], headers={"User-Agent": "android-mirror"}
        )
        try:
            with urllib.request.urlopen(download_request, timeout=60) as response, archive_path.open("wb") as target:
                total = int(response.headers.get("Content-Length", "0"))
                downloaded = 0
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    target.write(chunk)
                    downloaded += len(chunk)
                    if progress:
                        progress(downloaded, total)

            with tempfile.TemporaryDirectory(dir=self.tools_dir) as temp_dir:
                temp_path = Path(temp_dir).resolve()
                self._extract_archive(archive_path, temp_path)
                roots = [path for path in temp_path.iterdir() if path.is_dir()]
                if len(roots) != 1 or not (roots[0] / executable_name).exists():
                    raise MirrorError("scrcpy 安装包结构无法识别")
                destination = self.tools_dir / roots[0].name
                if destination.exists():
                    shutil.rmtree(destination)
                shutil.move(str(roots[0]), str(destination))
                self._ensure_executables(destination)
        except MirrorError:
            raise
        except Exception as exc:
            raise MirrorError(f"下载或解压 scrcpy 失败: {exc}") from exc
        finally:
            archive_path.unlink(missing_ok=True)

        executable = self.find_scrcpy()
        if not executable:
            raise MirrorError(f"安装完成，但没有找到 {executable_name}")
        return executable

    def _extract_archive(self, archive_path: Path, destination: Path) -> None:
        if archive_path.name.endswith(".zip"):
            with zipfile.ZipFile(archive_path) as archive:
                for member in archive.infolist():
                    target = (destination / member.filename).resolve()
                    if destination not in target.parents and target != destination:
                        raise MirrorError("安装包包含不安全的文件路径")
                archive.extractall(destination)
            return

        if archive_path.name.endswith(".tar.gz") or archive_path.name.endswith(".tgz"):
            with tarfile.open(archive_path, "r:gz") as archive:
                for member in archive.getmembers():
                    target = (destination / member.name).resolve()
                    if destination not in target.parents and target != destination:
                        raise MirrorError("安装包包含不安全的文件路径")
                archive.extractall(destination)
            return

        raise MirrorError(f"不支持的 scrcpy 压缩包格式：{archive_path.name}")

    def _ensure_executables(self, directory: Path) -> None:
        if os.name == "nt":
            return
        for executable_name in (self.scrcpy_name, self.adb_name):
            executable = directory / executable_name
            if executable.exists():
                executable.chmod(executable.stat().st_mode | 0o111)

    def run_adb(self, arguments: Iterable[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
        adb = self.find_adb()
        if not adb:
            raise MirrorError("ADB 尚未安装")
        return subprocess.run(
            [str(adb), *arguments],
            cwd=adb.parent,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )

    def list_devices(self) -> list[Device]:
        result = self.run_adb(["devices", "-l"])
        if result.returncode != 0:
            raise MirrorError(result.stderr.strip() or "ADB 无法读取设备列表")
        return parse_adb_devices(result.stdout)

    def connect(self, address: str) -> str:
        address = address.strip()
        if not re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?", address):
            raise MirrorError("请输入设备地址，例如 192.168.1.20:5555")
        if ":" not in address:
            address += ":5555"
        result = self.run_adb(["connect", address], timeout=20)
        message = (result.stdout or result.stderr).strip()
        if result.returncode != 0 or "failed" in message.lower() or "cannot" in message.lower():
            raise MirrorError(message or "无线连接失败")
        return message

    def enable_tcpip(self, serial: str) -> str:
        route = self.run_adb(["-s", serial, "shell", "ip", "route"])
        match = re.search(r"\bsrc\s+(\d{1,3}(?:\.\d{1,3}){3})", route.stdout)
        if not match:
            raise MirrorError("无法获取设备局域网地址，请确认手机已连接 Wi-Fi")
        address = f"{match.group(1)}:5555"
        result = self.run_adb(["-s", serial, "tcpip", "5555"], timeout=20)
        if result.returncode != 0:
            raise MirrorError((result.stderr or result.stdout).strip() or "开启无线 ADB 失败")
        return address

    def keyevent(self, serial: str, keycode: str) -> None:
        result = self.run_adb(["-s", serial, "shell", "input", "keyevent", keycode])
        if result.returncode != 0:
            raise MirrorError(result.stderr.strip() or "按键发送失败")

    def list_displays(self, serial: str) -> list[Display]:
        result = self.run_adb(["-s", serial, "shell", "dumpsys", "display"], timeout=20)
        if result.returncode != 0:
            raise MirrorError(result.stderr.strip() or "无法读取车机显示屏列表")
        text = result.stdout
        viewport_ids = [int(value) for value in re.findall(r"DisplayViewport\{[^}]*displayId=(\d+)", text)]
        states = {
            int(display_id): state
            for display_id, state in re.findall(r"Display Id=(\d+)\s+Display State=(\w+)", text)
        }
        info_pattern = re.compile(
            r'DisplayDeviceInfo\{"([^"\\]*(?:\\.[^"\\]*)*)": uniqueId="([^"]+)",\s+'
            r'(\d+) x (\d+),[^\n]*?type (\w+),[^\n]*?state (\w+),'
        )
        info_matches = list(info_pattern.finditer(text))
        displays: list[Display] = []
        for index, match in enumerate(info_matches):
            name, unique_id, width, height, display_type, device_state = match.groups()
            next_start = info_matches[index + 1].start() if index + 1 < len(info_matches) else len(text)
            block = text[match.start():next_start]
            physical_id = re.search(r"mPhysicalDisplayId=(\d+)", block)
            logical_id = viewport_ids[index] if index < len(viewport_ids) else index
            display_id = int(physical_id.group(1)) if physical_id else logical_id
            is_virtual = display_type.upper() == "VIRTUAL" or unique_id.startswith("virtual:")
            displays.append(
                Display(
                    display_id=display_id,
                    name=name or unique_id,
                    width=int(width),
                    height=int(height),
                    state=states.get(display_id, device_state),
                    display_type=display_type,
                    is_virtual=is_virtual,
                    logical_id=logical_id,
                )
            )
        if not displays:
            raise MirrorError("没有解析到车机显示屏")
        return displays

    def screenshot(self, serial: str, display_id: int | None = None) -> bytes:
        """Capture the device framebuffer as a lossless PNG."""
        adb = self.find_adb()
        if not adb:
            raise MirrorError("ADB 尚未安装")
        command = [str(adb), "-s", serial, "exec-out", "screencap", "-p"]
        if display_id is not None:
            command.extend(["-d", str(display_id)])
        result = subprocess.run(
            command,
            cwd=adb.parent,
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            error = result.stderr.decode("utf-8", errors="replace").strip()
            raise MirrorError(error or "截图失败，请确认设备仍然在线")
        if not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
            raise MirrorError("设备返回的截图数据无效")
        return result.stdout

    def start_recording(
        self,
        serial: str,
        remote_path: str,
        bit_rate: str = "8M",
        time_limit: int = SCREENRECORD_MAX_TIME_LIMIT,
        display_id: int | None = None,
    ) -> subprocess.Popen[bytes]:
        """Start Android's built-in screen recorder on the device."""
        if not re.fullmatch(r"/sdcard/[A-Za-z0-9_.-]+\.mp4", remote_path):
            raise ValueError("remote_path must be a simple MP4 path under /sdcard")
        adb = self.find_adb()
        if not adb:
            raise MirrorError("ADB 尚未安装")
        time_limit = max(1, min(int(time_limit), SCREENRECORD_MAX_TIME_LIMIT))
        command = [
                str(adb),
                "-s",
                serial,
                "shell",
                "screenrecord",
                "--bit-rate",
                bit_rate,
                "--time-limit",
                str(time_limit),
            ]
        if display_id is not None:
            command.extend(["--display-id", str(display_id)])
        command.append(remote_path)
        # Keep stderr so a failed recorder can be reported instead of only
        # surfacing a confusing "adb pull: failed to stat remote object".
        return subprocess.Popen(
            command,
            cwd=adb.parent,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )

    def screenrecord_supports_display_id(self, serial: str) -> bool:
        """Return True when the device's screenrecord understands --display-id.

        Android 10+ exposes the flag, but many car head units still run older
        builds where passing it makes screenrecord exit without creating the
        output file. The answer is cached per device.
        """
        cached = self._screenrecord_display_flag.get(serial)
        if cached is not None:
            return cached
        supported = False
        adb = self.find_adb()
        if adb:
            try:
                result = subprocess.run(
                    [str(adb), "-s", serial, "shell", "screenrecord", "--help"],
                    cwd=adb.parent,
                    capture_output=True,
                    timeout=15,
                    creationflags=CREATE_NO_WINDOW,
                )
                output = (result.stdout or b"") + (result.stderr or b"")
                supported = b"display-id" in output
            except Exception:
                supported = False
        self._screenrecord_display_flag[serial] = supported
        return supported

    @staticmethod
    def process_output(process: subprocess.Popen[bytes]) -> str:
        """Read whatever the recorder wrote to stderr, tolerating a closed pipe."""
        stream = getattr(process, "stderr", None)
        if stream is None:
            return ""
        try:
            data = stream.read()
        except Exception:
            return ""
        if isinstance(data, bytes):
            return data.decode("utf-8", errors="replace").strip()
        return (data or "").strip()

    def remote_file_exists(self, serial: str, remote_path: str) -> bool:
        adb = self.find_adb()
        if not adb:
            return False
        try:
            result = subprocess.run(
                [str(adb), "-s", serial, "shell", "ls", remote_path],
                cwd=adb.parent,
                capture_output=True,
                timeout=15,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            return False
        output = ((result.stdout or b"") + (result.stderr or b"")).decode(
            "utf-8", errors="replace"
        ).lower()
        if "no such file" in output or "not found" in output:
            return False
        return result.returncode == 0

    def stop_recording(self, serial: str) -> None:
        result = self.run_adb(["-s", serial, "shell", "pkill", "-INT", "screenrecord"], timeout=15)
        # pkill returns 1 when the recorder already stopped (for example after
        # the Android time limit); the file can still be pulled in that case.
        if result.returncode not in (0, 1):
            raise MirrorError(result.stderr.strip() or "停止录屏失败")

    def pull_recording(
        self,
        serial: str,
        remote_path: str,
        local_path: Path,
        recorder_output: str = "",
    ) -> None:
        adb = self.find_adb()
        if not adb:
            raise MirrorError("ADB 尚未安装")
        result = subprocess.run(
            [str(adb), "-s", serial, "pull", remote_path, str(local_path)],
            cwd=adb.parent,
            capture_output=True,
            timeout=60,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0 or not local_path.exists():
            if not self.remote_file_exists(serial, remote_path):
                detail = (recorder_output or "").strip()
                message = "设备上没有生成录屏文件，screenrecord 可能未能开始录制"
                if detail:
                    message += f"（设备返回：{detail}）"
                raise MirrorError(message)
            error = result.stderr.decode("utf-8", errors="replace").strip()
            raise MirrorError(error or "录屏文件传回电脑失败")

    def remove_remote_file(self, serial: str, remote_path: str) -> None:
        result = self.run_adb(["-s", serial, "shell", "rm", "-f", remote_path], timeout=15)
        if result.returncode != 0:
            raise MirrorError(result.stderr.strip() or "无法清理设备上的临时录屏文件")

    def launch(
        self, serial: str, options: MirrorOptions, display_id: int | None = None
    ) -> subprocess.Popen[bytes]:
        executable = self.find_scrcpy()
        if not executable:
            raise MirrorError("scrcpy 尚未安装")
        command = build_scrcpy_command(executable, serial, options)
        if display_id is not None:
            command.append(f"--display-id={display_id}")
        return subprocess.Popen(command, cwd=executable.parent, creationflags=CREATE_NO_WINDOW)
