"""Tests for parsing device state out of adb output."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nativa11y_scan.device import parse_focus  # noqa: E402


def test_normal_activity():
    raw = (
        "  mCurrentFocus=Window{9d468a6 u0 com.example.shop/"
        "com.example.shop.MainActivity}\n"
    )
    assert parse_focus(raw) == ("com.example.shop", "com.example.shop.MainActivity")


def test_anr_dialog_is_not_mistaken_for_no_window():
    """The bug this guards: an ANR dialog read as '' looks like 'still in app'."""
    raw = "  mCurrentFocus=Window{20bb3c7 u0 Application Not Responding: com.example.vid}\n"
    package, activity = parse_focus(raw)
    assert package == "android"
    assert "Application Not Responding" in activity
    assert "com.example.vid" in activity


def test_crash_dialog():
    raw = "  mCurrentFocus=Window{1a2b3c u0 Application Error: com.example.vid}\n"
    package, activity = parse_focus(raw)
    assert package == "android"
    assert "com.example.vid" in activity


def test_inner_class_activity():
    raw = "  mCurrentFocus=Window{aaa u0 com.example/com.example.Outer$Inner}\n"
    assert parse_focus(raw) == ("com.example", "com.example.Outer$Inner")


def test_falls_back_to_focused_app():
    raw = "  mCurrentFocus=null\n  mFocusedApp=ActivityRecord{x u0 com.example/.Main t5}\n"
    assert parse_focus(raw) == ("com.example", ".Main")


def test_nothing_focused():
    assert parse_focus("mCurrentFocus=null\n") == ("", "")


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print(f"  PASS  {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FAIL  {name}: {exc}")
    print()
    if failures:
        print(f"DEVICE_TESTS_FAILED ({failures})")
        raise SystemExit(1)
    print("DEVICE_TESTS_OK")
