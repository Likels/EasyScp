import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import app
from app import AndroidMirrorApp
from mirror_core import Device, Display, MirrorError


class HotkeyNormalizationTests(unittest.TestCase):
    def test_default_ctrl_shift_s(self) -> None:
        self.assertEqual("<Control-Shift-s>", app.normalize_hotkey("Ctrl+Shift+S"))

    def test_lowercases_single_char_key(self) -> None:
        self.assertEqual("<Control-s>", app.normalize_hotkey("Ctrl+S"))

    def test_handles_function_key(self) -> None:
        self.assertEqual("<Control-F1>", app.normalize_hotkey("Ctrl+F1"))

    def test_handles_alt_and_super(self) -> None:
        self.assertEqual("<Alt-Super-p>", app.normalize_hotkey("Alt+Super+P"))

    def test_handles_special_key_names(self) -> None:
        self.assertEqual("<Control-Return>", app.normalize_hotkey("Ctrl+Enter"))

    def test_dedupes_repeated_modifiers(self) -> None:
        self.assertEqual("<Control-Shift-s>", app.normalize_hotkey("Ctrl+Control+Shift+S"))

    def test_empty_input_returns_empty(self) -> None:
        self.assertEqual("", app.normalize_hotkey(""))
        self.assertEqual("", app.normalize_hotkey("   "))

    def test_single_key_without_modifier(self) -> None:
        self.assertEqual("<F12>", app.normalize_hotkey("F12"))


class HotkeyEventConversionTests(unittest.TestCase):
    _SHIFT, _CTRL, _ALT, _SUPER = 0x0001, 0x0004, 0x0008, 0x0040

    def test_ctrl_letter(self) -> None:
        self.assertEqual("Ctrl+S", app.hotkey_from_event(self._CTRL, "s"))

    def test_ctrl_shift_letter(self) -> None:
        self.assertEqual("Ctrl+Shift+S", app.hotkey_from_event(self._CTRL | self._SHIFT, "S"))

    def test_function_key_without_modifier(self) -> None:
        self.assertEqual("F12", app.hotkey_from_event(0, "F12"))

    def test_bare_modifier_is_ignored(self) -> None:
        self.assertEqual("", app.hotkey_from_event(0, "Control_L"))
        self.assertEqual("", app.hotkey_from_event(self._SHIFT, "Shift_L"))

    def test_special_key_display_name(self) -> None:
        self.assertEqual("Ctrl+Enter", app.hotkey_from_event(self._CTRL, "Return"))

    def test_shifted_symbol_maps_to_base_key(self) -> None:
        self.assertEqual("Ctrl+Shift+1", app.hotkey_from_event(self._CTRL | self._SHIFT, "exclam"))

    def test_alt_key(self) -> None:
        self.assertEqual("Alt+P", app.hotkey_from_event(self._ALT, "p"))

    def test_super_key_uses_platform_label(self) -> None:
        self.assertEqual("Super+X", app.hotkey_from_event(self._SUPER, "x"))

    def test_escape_key(self) -> None:
        self.assertEqual("Esc", app.hotkey_from_event(0, "Escape"))

    def test_empty_keysym_returns_empty(self) -> None:
        self.assertEqual("", app.hotkey_from_event(0, ""))

    def test_produced_hotkey_round_trips_through_normalize(self) -> None:
        for state, keysym in [
            (self._CTRL, "s"),
            (self._CTRL | self._SHIFT, "S"),
            (self._CTRL, "Return"),
            (self._ALT, "p"),
        ]:
            text = app.hotkey_from_event(state, keysym)
            self.assertTrue(text)
            self.assertTrue(app.normalize_hotkey(text).startswith("<"), text)


class MacHotkeyTests(unittest.TestCase):
    """macOS modifier handling: Command=Mod1 (0x0008), Option=Mod2 (0x0010)."""

    def test_normalize_cmd_shift_s(self) -> None:
        self.assertEqual("<Command-Shift-s>", app.normalize_hotkey("Cmd+Shift+S", platform="darwin"))

    def test_normalize_cmd_option(self) -> None:
        self.assertEqual("<Command-Option-p>", app.normalize_hotkey("Cmd+Option+P", platform="darwin"))

    def test_cmd_shift_event(self) -> None:
        self.assertEqual("Cmd+Shift+S", app.hotkey_from_event(0x0008 | 0x0001, "S", platform="darwin"))

    def test_cmd_event(self) -> None:
        self.assertEqual("Cmd+X", app.hotkey_from_event(0x0008, "x", platform="darwin"))

    def test_option_event(self) -> None:
        self.assertEqual("Option+P", app.hotkey_from_event(0x0010, "p", platform="darwin"))

    def test_control_still_ctrl_on_mac(self) -> None:
        self.assertEqual("Ctrl+S", app.hotkey_from_event(0x0004, "s", platform="darwin"))

    def test_default_hotkey_round_trips(self) -> None:
        text = "Cmd+Shift+S"
        self.assertTrue(app.normalize_hotkey(text, platform="darwin").startswith("<"), text)


class ConfigTests(unittest.TestCase):
    @patch("app.CONFIG_PATH")
    def test_load_defaults_when_missing(self, mock_path: Mock) -> None:
        mock_path.exists.return_value = False
        self.assertEqual(app.DEFAULT_CONFIG, app.load_config())

    @patch("app.CONFIG_PATH")
    def test_load_merges_known_keys(self, mock_path: Mock) -> None:
        mock_path.exists.return_value = True
        mock_path.read_text.return_value = '{"screenshot_hotkey": "Ctrl+Alt+P", "extra": 1}'
        config = app.load_config()
        self.assertEqual("Ctrl+Alt+P", config["screenshot_hotkey"])
        self.assertEqual("", config["save_dir"])
        self.assertNotIn("extra", config)

    @patch("app.CONFIG_PATH")
    def test_load_ignores_corrupt_json(self, mock_path: Mock) -> None:
        mock_path.exists.return_value = True
        mock_path.read_text.return_value = "{not valid json"
        self.assertEqual(app.DEFAULT_CONFIG, app.load_config())

    @patch("app.CONFIG_PATH")
    def test_save_writes_json(self, mock_path: Mock) -> None:
        app.save_config({"screenshot_hotkey": "Ctrl+Alt+P", "save_dir": "/tmp/x"})
        mock_path.write_text.assert_called_once()
        written = mock_path.write_text.call_args.args[0]
        self.assertIn("Ctrl+Alt+P", written)


class DisplaySelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.displays = [
            Display(0, "main", 1920, 720),
            Display(130, "cluster", 1920, 720),
        ]

    def test_display_label_formats_id_and_resolution(self) -> None:
        self.assertEqual("屏幕 0 · 1920×720", app.display_label(self.displays[0]))

    def test_display_label_adds_virtual_marker(self) -> None:
        virtual = Display(130, "cluster", 1920, 720, is_virtual=True)
        self.assertEqual("屏幕 130 · 1920×720 · 虚拟屏", app.display_label(virtual))

    def test_resolve_defaults_to_all_when_none(self) -> None:
        result = app.resolve_displays(self.displays)
        self.assertEqual([0, 130], [d.display_id for d in result])

    def test_resolve_filters_to_selected_ids(self) -> None:
        result = app.resolve_displays(self.displays, {130})
        self.assertEqual([130], [d.display_id for d in result])

    def test_resolve_empty_selection_returns_empty(self) -> None:
        self.assertEqual([], app.resolve_displays(self.displays, set()))

    def test_resolve_empty_displays(self) -> None:
        self.assertEqual([], app.resolve_displays([]))
        self.assertEqual([], app.resolve_displays([], {0}))


class OutputNameTests(unittest.TestCase):
    def test_single_screen_uses_device_and_timestamp(self) -> None:
        name = app.build_output_name("Pixel 8", 0, "20260817-123456", ".png", False)
        self.assertEqual("Pixel 8-20260817-123456.png", name)

    def test_multi_screen_includes_display_id(self) -> None:
        name = app.build_output_name("Pixel 8", 130, "20260817-123456", ".png", True)
        self.assertEqual("Pixel 8-display-130-20260817-123456.png", name)

    def test_safe_device_name_replaces_invalid_chars(self) -> None:
        device = Device("d1", "device", model="My:Device/Pro")
        self.assertEqual("My_Device_Pro", app.safe_device_name(device))

    def test_safe_device_name_falls_back(self) -> None:
        device = SimpleNamespace(display_name="")
        self.assertEqual("android-device", app.safe_device_name(device))


class SaveScreenshotsTests(unittest.TestCase):
    @staticmethod
    def _make_app() -> AndroidMirrorApp:
        app_obj = object.__new__(AndroidMirrorApp)
        app_obj.devices = {"d1": Device("d1", "device", model="Pixel_8")}
        return app_obj

    def test_multi_display_naming_and_write(self) -> None:
        app_obj = self._make_app()
        app_obj.runtime = SimpleNamespace(
            screenshot=lambda serial, display_id: b"\x89PNG\r\n\x1a\n" + str(display_id).encode()
        )
        displays = [Display(0, "main", 1920, 720), Display(130, "cluster", 1920, 720)]
        with tempfile.TemporaryDirectory() as tmp:
            target, count = app_obj._save_screenshots("d1", displays, Path(tmp), True)
            self.assertEqual(2, count)
            self.assertEqual(tmp, target)
            names = sorted(p.name for p in Path(tmp).iterdir())
            self.assertEqual(2, len(names))
            self.assertIn("display-0", names[0])
            self.assertIn("display-130", names[1])
            self.assertTrue(all(name.endswith(".png") for name in names))

    def test_single_display_naming_omits_display_id(self) -> None:
        app_obj = self._make_app()
        app_obj.runtime = SimpleNamespace(screenshot=lambda serial, display_id: b"\x89PNG\r\n\x1a\n")
        with tempfile.TemporaryDirectory() as tmp:
            target, count = app_obj._save_screenshots("d1", [Display(0, "main", 1920, 720)], Path(tmp), False)
            self.assertEqual(1, count)
            names = list(Path(tmp).iterdir())
            self.assertEqual(1, len(names))
            self.assertRegex(names[0].name, r"^Pixel 8-\d{8}-\d{6}\.png$")


class HotkeyBehaviorTests(unittest.TestCase):
    def test_hotkey_silent_when_no_device_selected(self) -> None:
        app_obj = object.__new__(AndroidMirrorApp)
        app_obj._selected_serial = Mock(return_value=None)
        app_obj.capture_screenshot = Mock()
        app_obj._on_hotkey_screenshot()
        app_obj.capture_screenshot.assert_not_called()

    def test_hotkey_triggers_screenshot_when_device_selected(self) -> None:
        app_obj = object.__new__(AndroidMirrorApp)
        app_obj._selected_serial = Mock(return_value="d1")
        app_obj.capture_screenshot = Mock()
        app_obj._on_hotkey_screenshot()
        app_obj.capture_screenshot.assert_called_once_with()

    def test_resolve_displays_method_uses_checked_display_vars(self) -> None:
        app_obj = object.__new__(AndroidMirrorApp)
        var0 = Mock()
        var0.get.return_value = True
        var130 = Mock()
        var130.get.return_value = False
        app_obj.display_vars = {0: var0, 130: var130}
        displays = [Display(0, "main", 1920, 720), Display(130, "cluster", 1920, 720)]
        result = app_obj._resolve_displays(displays)
        self.assertEqual([0], [d.display_id for d in result])


class BeginRecordingTests(unittest.TestCase):
    @staticmethod
    def _make_app() -> AndroidMirrorApp:
        app_obj = object.__new__(AndroidMirrorApp)
        app_obj.devices = {"d1": Device("d1", "device", model="Pixel_8")}
        app_obj.recordings = {}
        app_obj.status_var = Mock()
        app_obj._sync_buttons = Mock()
        app_obj._show_error = Mock()
        app_obj._populate_display_checkboxes = Mock()
        app_obj.save_dir_var = Mock()
        app_obj.runtime = Mock()
        app_obj.runtime.start_recording.return_value = Mock()
        return app_obj

    def test_single_screen_selection_records_one_job(self) -> None:
        app_obj = self._make_app()
        app_obj._resolve_displays = Mock(return_value=[Display(130, "cluster", 1920, 720)])
        displays = [Display(0, "main", 1920, 720), Display(130, "cluster", 1920, 720)]
        with tempfile.TemporaryDirectory() as tmp:
            app_obj.save_dir_var.get.return_value = tmp
            app_obj._begin_recording("d1", displays)

        app_obj.runtime.start_recording.assert_called_once()
        serial_arg, remote = app_obj.runtime.start_recording.call_args.args
        self.assertEqual("d1", serial_arg)
        self.assertRegex(remote, r"^/sdcard/AndroidMirror-[0-9-]+-d1-130\.mp4$")
        self.assertEqual(130, app_obj.runtime.start_recording.call_args.kwargs["display_id"])
        group = app_obj.recordings["d1"]
        self.assertEqual(1, len(group.jobs))
        self.assertRegex(Path(group.jobs[0].target_path).name, r"^Pixel 8-\d{8}-\d{6}\.mp4$")

    def test_all_screens_records_multiple_jobs(self) -> None:
        app_obj = self._make_app()
        app_obj._resolve_displays = Mock(return_value=[
            Display(0, "main", 1920, 720),
            Display(130, "cluster", 1920, 720),
        ])
        displays = [Display(0, "main", 1920, 720), Display(130, "cluster", 1920, 720)]
        with tempfile.TemporaryDirectory() as tmp:
            app_obj.save_dir_var.get.return_value = tmp
            app_obj._begin_recording("d1", displays)

        self.assertEqual(2, app_obj.runtime.start_recording.call_count)
        group = app_obj.recordings["d1"]
        self.assertEqual(2, len(group.jobs))
        names = sorted(Path(job.target_path).name for job in group.jobs)
        self.assertIn("display-0", names[0])
        self.assertIn("display-130", names[1])
        self.assertTrue(all(name.endswith(".mp4") for name in names))

    def test_default_display_records_without_display_flag(self) -> None:
        app_obj = self._make_app()
        main = Display(129, "main", 1920, 720, logical_id=0)
        app_obj._resolve_displays = Mock(return_value=[main])
        with tempfile.TemporaryDirectory() as tmp:
            app_obj.save_dir_var.get.return_value = tmp
            app_obj._begin_recording("d1", [main])

        app_obj.runtime.start_recording.assert_called_once()
        self.assertIsNone(app_obj.runtime.start_recording.call_args.kwargs["display_id"])
        # No capability probe is needed for the default display.
        app_obj.runtime.screenrecord_supports_display_id.assert_not_called()

    def test_secondary_display_skipped_when_flag_unsupported(self) -> None:
        app_obj = self._make_app()
        app_obj.runtime.screenrecord_supports_display_id.return_value = False
        main = Display(129, "main", 1920, 720, logical_id=0)
        cluster = Display(130, "cluster", 1920, 720)
        app_obj._resolve_displays = Mock(return_value=[main, cluster])
        with tempfile.TemporaryDirectory() as tmp:
            app_obj.save_dir_var.get.return_value = tmp
            app_obj._begin_recording("d1", [main, cluster])

        app_obj.runtime.start_recording.assert_called_once()
        self.assertIsNone(app_obj.runtime.start_recording.call_args.kwargs["display_id"])
        self.assertEqual(1, len(app_obj.recordings["d1"].jobs))
        self.assertEqual(129, app_obj.recordings["d1"].jobs[0].display_id)

    def test_only_secondary_without_support_reports_error(self) -> None:
        app_obj = self._make_app()
        app_obj.runtime.screenrecord_supports_display_id.return_value = False
        main = Display(129, "main", 1920, 720, logical_id=0)
        cluster = Display(130, "cluster", 1920, 720)
        app_obj._resolve_displays = Mock(return_value=[cluster])
        with tempfile.TemporaryDirectory() as tmp:
            app_obj.save_dir_var.get.return_value = tmp
            app_obj._begin_recording("d1", [main, cluster])

        app_obj.runtime.start_recording.assert_not_called()
        self.assertNotIn("d1", app_obj.recordings)
        app_obj._show_error.assert_called_once()

    def test_finalize_keeps_successful_jobs_and_reports_failures(self) -> None:
        app_obj = self._make_app()
        app_obj.runtime.stop_recording = Mock()
        app_obj.runtime.process_output = Mock(return_value="")
        app_obj.runtime.remove_remote_file = Mock()
        good = app.RecordingJob(Mock(), "/sdcard/good.mp4", "/tmp/good.mp4", 0)
        bad = app.RecordingJob(Mock(), "/sdcard/bad.mp4", "/tmp/bad.mp4", 130)
        app_obj.runtime.pull_recording = Mock(
            side_effect=[None, MirrorError("设备上没有生成录屏文件")]
        )
        serial, saved, failures = app_obj._finalize_recording(
            "d1", app.RecordingGroup([good, bad])
        )
        self.assertEqual("d1", serial)
        self.assertEqual(["/tmp/good.mp4"], saved)
        self.assertTrue(any("130" in item for item in failures))
        self.assertEqual(2, app_obj.runtime.remove_remote_file.call_count)


class PrimaryDisplayTests(unittest.TestCase):
    def test_prefers_viewport_zero(self) -> None:
        displays = [Display(129, "main", 100, 100, logical_id=0), Display(130, "cluster", 100, 100)]
        self.assertEqual(129, app.primary_display(displays).display_id)

    def test_falls_back_to_first_display(self) -> None:
        displays = [Display(10, "a", 1, 1), Display(20, "b", 1, 1)]
        self.assertEqual(10, app.primary_display(displays).display_id)

    def test_empty_list(self) -> None:
        self.assertIsNone(app.primary_display([]))


if __name__ == "__main__":
    unittest.main()
