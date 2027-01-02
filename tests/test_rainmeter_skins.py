"""Structural and Rainmeter-syntax sanity tests for ZZZ_Desktop skins."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SUITE_ROOT = REPO_ROOT / "ZZZ_Desktop"
RESOURCES_DIR = SUITE_ROOT / "@Resources"
CORE_RING_INI = SUITE_ROOT / "04_Fairy_Terminal" / "CoreRing" / "Fairy_Core_Ring.ini"
TERMINAL_INI = SUITE_ROOT / "04_Fairy_Terminal" / "Terminal" / "Fairy_Terminal.ini"

SECTION_HEADER_RE = re.compile(r"^\[[^\[\]]+\]$")
KEY_VALUE_RE = re.compile(r"^(@include|[A-Za-z0-9_]+)\s*=")
INLINE_TERNARY_RE = re.compile(r"\?[^=]*:")


def parse_rainmeter_file(path: Path) -> tuple[dict[str, list[tuple[str, str]]], list[str]]:
    """Parse a Rainmeter .ini/.inc file preserving duplicate keys if any."""
    content = path.read_text(encoding="utf-8")
    sections: dict[str, list[tuple[str, str]]] = {}
    errors: list[str] = []
    current: str | None = None

    for lineno, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        if SECTION_HEADER_RE.match(line):
            current = line[1:-1]
            sections.setdefault(current, [])
            continue
        if current is None:
            errors.append(f"{path.name}:{lineno}: option outside section: {line!r}")
            continue
        if not KEY_VALUE_RE.match(line):
            errors.append(f"{path.name}:{lineno}: malformed line: {line!r}")
            continue
        key, value = line.split("=", 1)
        sections[current].append((key.strip(), value.strip()))

    return sections, errors


def section_dict(sections: dict[str, list[tuple[str, str]]], name: str) -> dict[str, str]:
    return dict(sections.get(name, []))


class SuiteStructureTests(unittest.TestCase):
    def test_expected_files_and_folders_exist(self):
        expected_paths = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "SETUP.md",
            REPO_ROOT / "requirements.txt",
            REPO_ROOT / ".gitignore",
            RESOURCES_DIR / "Fonts" / "README.txt",
            RESOURCES_DIR / "Variables.inc",
            RESOURCES_DIR / "VERSION",
            RESOURCES_DIR / "fairy_backend.py",
            RESOURCES_DIR / "fairy_memory.py",
            RESOURCES_DIR / "fairy_updater.py",
            RESOURCES_DIR / "fairy_voice.py",
            RESOURCES_DIR / "fairy_apps.json",
            SUITE_ROOT / "01_SystemMonitor" / ".gitkeep",
            SUITE_ROOT / "02_Clock_Weather" / ".gitkeep",
            SUITE_ROOT / "03_QuickLaunch_Files" / ".gitkeep",
            CORE_RING_INI,
            TERMINAL_INI,
        ]
        for path in expected_paths:
            self.assertTrue(path.exists(), f"Missing expected path: {path}")

    def test_at_most_one_ini_per_skin_directory(self):
        ini_by_dir: dict[Path, list[Path]] = {}
        for ini in SUITE_ROOT.rglob("*.ini"):
            ini_by_dir.setdefault(ini.parent, []).append(ini)
        for folder, files in ini_by_dir.items():
            self.assertLessEqual(
                len(files),
                1,
                f"Rainmeter forbids multiple active .ini files in one folder: {folder} -> {files}",
            )

    def test_all_ini_and_inc_files_are_valid_utf8_and_well_formed(self):
        files = sorted(list(SUITE_ROOT.rglob("*.ini")) + list(SUITE_ROOT.rglob("*.inc")))
        self.assertGreaterEqual(len(files), 3)
        for path in files:
            sections, errors = parse_rainmeter_file(path)
            self.assertEqual(errors, [], f"Syntax errors in {path}: {errors}")
            self.assertTrue(sections, f"No sections found in {path}")
            for sec_name, pairs in sections.items():
                for key, val in pairs:
                    if key == "Text" or re.fullmatch(r"Shape\d*", key):
                        self.assertIsNone(
                            INLINE_TERNARY_RE.search(val),
                            f"Invalid inline ternary in [{sec_name}] {key} of {path.name}: {val!r}",
                        )


class CoreRingSkinTests(unittest.TestCase):
    def setUp(self):
        self.sections, self.errors = parse_rainmeter_file(CORE_RING_INI)
        self.assertEqual(self.errors, [])

    def test_variables_and_state_measures(self):
        variables = section_dict(self.sections, "Variables")
        self.assertEqual(variables.get("@include"), "#@#Variables.inc")
        self.assertEqual(variables.get("IsThinking"), "0")
        self.assertEqual(variables.get("SpeakTicks"), "0")

        for measure in (
            "MeasureFairyState",
            "MeasureToggleClick",
            "MeasureToggleThink",
            "MeasureSpeakElapsed",
            "MeasureTime",
            "MeasureBreath",
            "MeasureFrameAngle",
            "MeasureWavePhase",
            "MeasureWaveGain",
            "MeasureW0",
            "MeasureW1",
            "MeasureW2",
            "MeasureW3",
            "MeasureW4",
            "MeasureRPupil",
            "MeasureRCerulean",
            "MeasureRWhiteIn",
            "MeasureRWhiteOut",
            "MeasureScleraGlowR",
            "MeasureScleraGlowAlpha",
            "MeasureOuterR",
            "MeasureHaloR",
            "MeasureHaloAlpha",
            "MeasureWave1",
            "MeasureWave2",
            "MeasureWave1Alpha",
            "MeasureWave2Alpha",
            "MeasureOrbitR",
            "MeasureOrbSize",
            "MeasureOrbGlowR",
            "MeasureBlinkTick",
            "MeasureBlinkFrac",
            "MeasureUpperLidH",
            "MeasureLowerLidH",
            "MeasureLowerLidY",
            "MeasureHighlightAlpha",
            "MeasureHighlightBloomAlpha",
        ):
            self.assertIn(measure, self.sections, f"Missing measure [{measure}]")

        for alpha_measure in (
            "MeasureWave1Alpha",
            "MeasureWave2Alpha",
            "MeasureHaloAlpha",
            "MeasureScleraGlowAlpha",
            "MeasureHighlightAlpha",
            "MeasureHighlightBloomAlpha",
        ):
            self.assertIn("Round(", section_dict(self.sections, alpha_measure).get("Formula", ""))

        fairy_state = section_dict(self.sections, "MeasureFairyState")
        self.assertEqual(fairy_state.get("Formula"), "#IsThinking#")
        self.assertEqual(fairy_state.get("DynamicVariables"), "1")
        self.assertNotIn("StatusText", variables)
        for cond in ("IfTrueAction", "IfTrueAction2", "IfTrueAction3"):
            self.assertIn(cond, fairy_state)
            self.assertNotIn("MeterStatusText", fairy_state[cond])
            self.assertNotIn("StatusText", fairy_state[cond])

        speak_elapsed = section_dict(self.sections, "MeasureSpeakElapsed")
        self.assertIn("(#IsThinking# = 2) && (#SpeakTicks# > 0)", speak_elapsed.get("Formula", ""))
        self.assertIn("IfTrueAction", speak_elapsed)

    def test_shape_canvas_geometry_and_combine_rules(self):
        canvas = section_dict(self.sections, "MeterFairyCanvas")
        self.assertEqual(canvas.get("Meter"), "Shape")
        self.assertEqual(canvas.get("Shape"), "Rectangle 0,0,260,250 | Fill Color 0,0,0,1 | StrokeWidth 0")
        self.assertIn("[MeasureToggleClick]", canvas.get("LeftMouseUpAction", ""))
        self.assertIn("[MeasureToggleThink]", canvas.get("MiddleMouseUpAction", ""))

        shape_entries = {k: v for k, v in canvas.items() if re.fullmatch(r"Shape\d*", k)}
        self.assertEqual(len(shape_entries), 20)

        # Uncombined rounded square centered exactly at (130, 125) avoids Combine+Rotate pivot drift.
        shape7 = canvas.get("Shape7", "")
        self.assertTrue(shape7.startswith("Rectangle 77,72,106,106,10 "), f"Unexpected Shape7: {shape7}")
        self.assertIn("Rotate [MeasureFrameAngle]", shape7)

        combine_shapes = [v for v in shape_entries.values() if v.startswith("Combine ")]
        self.assertEqual(len(combine_shapes), 2)
        self.assertEqual(sum("| Intersect " in v for v in combine_shapes), 2)

        for key, value in shape_entries.items():
            if value.startswith("Combine "):
                self.assertNotIn("Rotate", value, f"Combine+Rotate shifts pivot in Rainmeter ({key}): {value}")
                self.assertNotIn("Fill ", value, f"Rainmeter ignores Fill on Combine line {key}: {value}")
                self.assertNotIn("StrokeWidth", value, f"Rainmeter ignores StrokeWidth on Combine line {key}: {value}")

        self.assertNotIn("MeterStatusText", self.sections)


class TerminalSkinTests(unittest.TestCase):
    def setUp(self):
        self.sections, self.errors = parse_rainmeter_file(TERMINAL_INI)
        self.assertEqual(self.errors, [])

    def test_background_and_webparser_configuration(self):
        bg = section_dict(self.sections, "MeterBackground")
        self.assertEqual(bg.get("Meter"), "Shape")
        self.assertEqual(bg.get("X"), "1")
        self.assertEqual(bg.get("Y"), "1")
        self.assertIn("Path MainBox", bg.get("Shape", ""))
        self.assertIn("ClosePath 1", bg.get("MainBox", ""))

        wp = section_dict(self.sections, "MeasureFairyReply")
        self.assertEqual(wp.get("Plugin"), "WebParser")
        self.assertEqual(wp.get("URL"), "file://#@#fairy_output.txt")
        self.assertEqual(wp.get("RegExp"), "(?si)^(.*)$")
        self.assertEqual(wp.get("StringIndex"), "1")
        self.assertEqual(wp.get("CodePage"), "65001")
        self.assertEqual(wp.get("UpdateRate"), "1")
        self.assertIn("[!UpdateMeter MeterFairyText]", wp.get("FinishAction", ""))

    def test_input_trigger_and_cross_skin_linking(self):
        input_box = section_dict(self.sections, "MeterInputBox")
        self.assertEqual(input_box.get("DynamicVariables"), "1")
        self.assertEqual(input_box.get("Text"), "> #UserInput#")
        self.assertIn("ExecuteBatch 1-2", input_box.get("LeftMouseUpAction", ""))

        non_comment = "\n".join(
            line for line in TERMINAL_INI.read_text(encoding="utf-8").splitlines()
            if not line.strip().startswith(";")
        )
        self.assertEqual(non_comment.count("$UserInput$"), 1, "InputText must use $UserInput$ exactly once")

        inp = section_dict(self.sections, "MeasureInput")
        self.assertEqual(inp.get("Plugin"), "InputText")
        cmd1 = inp.get("Command1", "")
        cmd2 = inp.get("Command2", "")
        self.assertIn('[!SetVariable UserInput "$UserInput$"]', cmd1)
        self.assertIn('[!SetVariable SpeakTicks "0" "#FairyRingConfig#"]', cmd1)
        self.assertIn('[!SetVariable IsThinking "1" "#FairyRingConfig#"]', cmd1)
        self.assertIn('[!UpdateMeasure MeasureFairyState "#FairyRingConfig#"]', cmd1)
        self.assertIn('"#@#fairy_backend.py"', cmd2)
        self.assertIn('"[MeasureInput]"', cmd2)
        self.assertNotIn('"#UserInput#"', cmd2)

    def test_voice_controls_and_wake_state(self):
        variables = section_dict(self.sections, "Variables")
        self.assertEqual(variables.get("WakeActive"), "0")
        self.assertEqual(variables.get("WakeLabel"), "WAKE OFF")

        wake_state = section_dict(self.sections, "MeasureWakeState")
        self.assertEqual(wake_state.get("Measure"), "Calc")
        self.assertEqual(wake_state.get("Formula"), "#WakeActive#")
        self.assertEqual(wake_state.get("DynamicVariables"), "1")
        self.assertEqual(wake_state.get("IfCondition"), "MeasureWakeState = 1")
        self.assertEqual(wake_state.get("IfCondition2"), "MeasureWakeState = 0")
        self.assertIn("MeterWakeButton", wake_state.get("IfTrueAction", ""))
        self.assertIn("MeterWakeButton", wake_state.get("IfTrueAction2", ""))

        mic_btn = section_dict(self.sections, "MeterMicButton")
        self.assertEqual(mic_btn.get("Text"), "MIC")
        mic_action = mic_btn.get("LeftMouseUpAction", "")
        for token in (
            '"#@#fairy_voice.py"',
            '"--once"',
            '"--rainmeter-exe"',
            '"--ring-config"',
            '"--terminal-config"',
        ):
            self.assertIn(token, mic_action)

        wake_btn = section_dict(self.sections, "MeterWakeButton")
        self.assertEqual(wake_btn.get("DynamicVariables"), "1")
        self.assertEqual(wake_btn.get("Text"), "#WakeLabel#")
        wake_action = wake_btn.get("LeftMouseUpAction", "")
        for token in (
            '"#@#fairy_voice.py"',
            '"--toggle"',
            '"--rainmeter-exe"',
            '"--ring-config"',
            '"--terminal-config"',
        ):
            self.assertIn(token, wake_action)

    def test_update_notification_badge_and_checker(self):
        rainmeter = section_dict(self.sections, "Rainmeter")
        self.assertEqual(rainmeter.get("ContextTitle"), "Check for Fairy Updates")
        ctx_action = rainmeter.get("ContextAction", "")
        self.assertIn('"#@#fairy_updater.py"', ctx_action)
        self.assertIn('"--check"', ctx_action)

        variables = section_dict(self.sections, "Variables")
        self.assertEqual(variables.get("UpdateAvailable"), "0")
        self.assertIn("UpdateVersion", variables)

        update_state = section_dict(self.sections, "MeasureUpdateState")
        self.assertEqual(update_state.get("Measure"), "Calc")
        self.assertEqual(update_state.get("Formula"), "#UpdateAvailable#")
        self.assertEqual(update_state.get("DynamicVariables"), "1")
        self.assertIn("ShowMeter MeterUpdateBadge", update_state.get("IfTrueAction", ""))
        self.assertIn("HideMeter MeterUpdateBadge", update_state.get("IfTrueAction2", ""))

        update_check = section_dict(self.sections, "MeasureUpdateCheck")
        self.assertEqual(update_check.get("Measure"), "Calc")
        self.assertEqual(update_check.get("UpdateDivider"), "7200")
        check_action = update_check.get("OnUpdateAction", "")
        self.assertIn('"#@#fairy_updater.py"', check_action)
        self.assertIn('"--check-quiet"', check_action)

        badge = section_dict(self.sections, "MeterUpdateBadge")
        self.assertEqual(badge.get("Hidden"), "1")
        self.assertEqual(badge.get("DynamicVariables"), "1")
        self.assertEqual(badge.get("Text"), "NEW #UpdateVersion#")
        badge_action = badge.get("LeftMouseUpAction", "")
        for token in (
            '"#@#fairy_updater.py"',
            '"--update"',
            '"--rainmeter-exe"',
            '"--ring-config"',
            '"--terminal-config"',
        ):
            self.assertIn(token, badge_action)

    def test_copy_reply_controls(self):
        rainmeter = section_dict(self.sections, "Rainmeter")
        self.assertEqual(rainmeter.get("ContextTitle2"), "Copy Last Reply")
        self.assertIn('"--copy-reply"', rainmeter.get("ContextAction2", ""))

        variables = section_dict(self.sections, "Variables")
        self.assertEqual(variables.get("CopyLabel"), "COPY")
        self.assertEqual(variables.get("CopyFlashTicks"), "0")

        flash = section_dict(self.sections, "MeasureCopyFlash")
        self.assertEqual(flash.get("Measure"), "Calc")
        self.assertEqual(flash.get("Disabled"), "1")
        self.assertEqual(flash.get("DynamicVariables"), "1")
        self.assertIn("DisableMeasure MeasureCopyFlash", flash.get("IfBelowAction", ""))

        copy_btn = section_dict(self.sections, "MeterCopyButton")
        self.assertEqual(copy_btn.get("DynamicVariables"), "1")
        self.assertEqual(copy_btn.get("Text"), "#CopyLabel#")
        for action in (
            copy_btn.get("LeftMouseUpAction", ""),
            section_dict(self.sections, "MeterFairyText").get("LeftMouseDoubleClickAction", ""),
            rainmeter.get("ContextAction2", ""),
        ):
            self.assertIn('"#@#fairy_backend.py"', action)
            self.assertIn('"--copy-reply"', action)
            self.assertIn('"#@#fairy_output.txt"', action)
            self.assertIn("EnableMeasure MeasureCopyFlash", action)


if __name__ == "__main__":
    unittest.main()
