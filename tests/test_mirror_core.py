import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mirror_core import MirrorOptions, ScrcpyRuntime, build_scrcpy_command, parse_adb_devices


class DeviceParsingTests(unittest.TestCase):
    def test_parses_usb_wireless_and_authorization_states(self) -> None:
        output = """List of devices attached
R58M123456 device product:beyond1 model:SM_G9730 device:beyond1 transport_id:1
192.168.1.21:5555 device product:husky model:Pixel_8_Pro transport_id:2
ABC unauthorized usb:1-2 transport_id:3
"""
        devices = parse_adb_devices(output)
        self.assertEqual(3, len(devices))
        self.assertEqual("SM G9730", devices[0].display_name)
        self.assertEqual("192.168.1.21:5555", devices[1].serial)
        self.assertEqual("unauthorized", devices[2].state)

    def test_ignores_daemon_noise(self) -> None:
        output = "* daemon started successfully\nList of devices attached\n\n"
        self.assertEqual([], parse_adb_devices(output))


class CommandTests(unittest.TestCase):
    def test_builds_controlled_launch_options(self) -> None:
        options = MirrorOptions(
            max_size=1280,
            video_bit_rate="4M",
            audio=False,
            fullscreen=True,
            turn_screen_off=True,
            stay_awake=False,
        )
        command = build_scrcpy_command(Path("scrcpy.exe"), "device-1", options)
        self.assertIn("--serial=device-1", command)
        self.assertIn("--max-size=1280", command)
        self.assertIn("--video-bit-rate=4M", command)
        self.assertIn("--no-audio", command)
        self.assertIn("--fullscreen", command)
        self.assertIn("--turn-screen-off", command)
        self.assertNotIn("--stay-awake", command)

    @patch("mirror_core.subprocess.run")
    @patch.object(ScrcpyRuntime, "find_adb", return_value=Path("adb.exe"))
    def test_screenshot_requires_and_returns_png(self, _find_adb, run_adb) -> None:
        run_adb.return_value.returncode = 0
        run_adb.return_value.stdout = b"\x89PNG\r\n\x1a\nimage"
        image = ScrcpyRuntime(Path(".")).screenshot("device-1")
        self.assertEqual(b"\x89PNG\r\n\x1a\nimage", image)
        args = run_adb.call_args.args[0]
        self.assertEqual(["adb.exe", "-s", "device-1", "exec-out", "screencap", "-p"], args)
        run_adb.return_value.stdout = b"\x89PNG\r\n\x1a\nother"
        ScrcpyRuntime(Path(".")).screenshot("device-1", display_id=130)
        self.assertEqual(
            ["adb.exe", "-s", "device-1", "exec-out", "screencap", "-p", "-d", "130"],
            run_adb.call_args.args[0],
        )

    @patch.object(ScrcpyRuntime, "run_adb")
    def test_lists_physical_ids_for_display_commands(self, run_adb) -> None:
        run_adb.return_value = SimpleNamespace(
            returncode=0,
            stderr="",
            stdout=(
                "mViewports=[DisplayViewport{displayId=0, deviceWidth=1920, deviceHeight=720}]\n"
                "Display Id=0\nDisplay State=ON\n"
                "DisplayDeviceInfo{\"main\": uniqueId=\"local:129\", 1920 x 720, modeId 1, "
                "type INTERNAL, rotation 0, state ON, committedState ON}\n"
                "    mPhysicalDisplayId=129\n"
            ),
        )
        displays = ScrcpyRuntime(Path(".")).list_displays("device-1")
        self.assertEqual([(129, 1920, 720)], [(item.display_id, item.width, item.height) for item in displays])

    @patch("mirror_core.subprocess.Popen")
    @patch.object(ScrcpyRuntime, "find_adb", return_value=Path("adb.exe"))
    def test_start_recording_uses_device_screenrecord(self, _find_adb, popen) -> None:
        ScrcpyRuntime(Path(".")).start_recording("device-1", "/sdcard/test-recording.mp4")
        args = popen.call_args.args[0]
        self.assertEqual(
            [
                "adb.exe", "-s", "device-1", "shell", "screenrecord",
                "--bit-rate", "8M", "--time-limit", "1800", "/sdcard/test-recording.mp4",
            ],
            args,
        )


class PlatformAssetSpecTests(unittest.TestCase):
    @patch("mirror_core.platform.machine", return_value="AMD64")
    @patch("mirror_core.sys.platform", "win32")
    @patch("mirror_core.os.name", "nt")
    def test_selects_windows_x64_asset(self, *_mocks) -> None:
        self.assertEqual(
            ("scrcpy-win64-", ".zip", "scrcpy.exe"),
            ScrcpyRuntime.platform_asset_spec(object()),
        )

    @patch("mirror_core.platform.machine", return_value="arm64")
    @patch("mirror_core.sys.platform", "darwin")
    @patch("mirror_core.os.name", "posix")
    def test_selects_macos_arm64_asset(self, *_mocks) -> None:
        self.assertEqual(
            ("scrcpy-macos-aarch64-", ".tar.gz", "scrcpy"),
            ScrcpyRuntime.platform_asset_spec(object()),
        )

    @patch("mirror_core.platform.machine", return_value="x86_64")
    @patch("mirror_core.sys.platform", "linux")
    @patch("mirror_core.os.name", "posix")
    def test_selects_linux_x64_asset(self, *_mocks) -> None:
        self.assertEqual(
            ("scrcpy-linux-x86_64-", ".tar.gz", "scrcpy"),
            ScrcpyRuntime.platform_asset_spec(object()),
        )


if __name__ == "__main__":
    unittest.main()
