"""Rule tests against synthetic hierarchies.

Two things matter equally here: that real defects are caught, and that clean
markup produces nothing. A scanner that cries wolf is worse than no scanner,
because every false finding costs credibility in front of a client.

Run: python3 -m pytest tests -q   (or: python3 tests/test_rules.py)
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nativa11y_scan.rules import analyze, parse, screen_signature  # noqa: E402

# 480dpi: 1dp = 3px, so 48dp = 144px and 24dp = 72px.
DENSITY = 480


def hierarchy(*nodes: str) -> str:
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        f"<hierarchy rotation=\"0\">{''.join(nodes)}</hierarchy>"
    )


def node(
    clazz="android.widget.Button",
    text="",
    desc="",
    rid="",
    bounds="[0,0][144,144]",
    clickable="true",
    children="",
    **extra,
) -> str:
    attrs = {
        "index": "0",
        "text": text,
        "resource-id": rid,
        "class": clazz,
        "package": "com.example.app",
        "content-desc": desc,
        "checkable": "false",
        "checked": "false",
        "clickable": clickable,
        "enabled": "true",
        "focusable": "true",
        "focused": "false",
        "scrollable": "false",
        "long-clickable": "false",
        "password": "false",
        "selected": "false",
        "bounds": bounds,
        "displayed": "true",
    }
    attrs.update({k.replace("_", "-"): v for k, v in extra.items()})
    rendered = " ".join(f'{k}="{v}"' for k, v in attrs.items())
    return f"<node {rendered}>{children}</node>"


def rules_for(xml: str) -> list[str]:
    return sorted(f.rule for f in analyze(parse(xml), DENSITY))


# --- true positives ------------------------------------------------------

def test_unlabeled_button_is_caught():
    assert "missing_accessible_name" in rules_for(hierarchy(node()))


def test_unlabeled_image_button_reports_both_name_rules():
    found = rules_for(hierarchy(node(clazz="android.widget.ImageButton")))
    assert "missing_accessible_name" in found
    assert "image_control_missing_name" in found


def test_target_below_24dp_is_serious():
    # 60x60px at 480dpi = 20dp
    found = rules_for(hierarchy(node(desc="Close", bounds="[0,0][60,60]")))
    assert "target_size_below_minimum" in found
    assert "target_size_below_recommended" not in found


def test_target_between_24_and_48dp_is_advisory_only():
    # 108x108px at 480dpi = 36dp — passes WCAG 2.5.8 AA, under Material 48dp
    found = rules_for(hierarchy(node(desc="Close", bounds="[0,0][108,108]")))
    assert found == ["target_size_below_recommended"]


def test_generic_name_is_caught():
    assert "generic_accessible_name" in rules_for(hierarchy(node(desc="Button")))


def test_role_baked_into_name_is_caught():
    assert "role_in_accessible_name" in rules_for(hierarchy(node(desc="Submit button")))


def test_label_in_name_mismatch_is_caught():
    found = rules_for(hierarchy(node(text="Continue", desc="Next step")))
    assert "label_in_name_mismatch" in found


def test_duplicate_names_are_caught():
    xml = hierarchy(
        node(desc="More", rid="com.example.app:id/more", bounds="[0,0][144,144]"),
        node(desc="More", rid="com.example.app:id/more", bounds="[0,200][144,344]"),
    )
    assert "duplicate_accessible_name" in rules_for(xml)


def test_unlabeled_edit_text_is_caught():
    xml = hierarchy(node(clazz="android.widget.EditText", clickable="false"))
    assert "text_field_missing_label" in rules_for(xml)


# --- false-positive guards ----------------------------------------------

def test_clean_button_produces_nothing():
    assert rules_for(hierarchy(node(text="Add to cart"))) == []


def test_label_supplied_by_child_is_accepted():
    xml = hierarchy(node(children=node(clazz="android.widget.TextView",
                                       text="Add to cart", clickable="false")))
    assert rules_for(xml) == []


def test_nested_clickable_is_measured_at_the_outer_target():
    # A small icon inside a full-width clickable row is not a small target —
    # the row is what the finger hits. Only the row should be evaluated.
    inner = node(clazz="android.widget.ImageView", bounds="[10,10][40,40]", desc="")
    xml = hierarchy(node(text="Settings", bounds="[0,0][1080,200]", children=inner))
    assert rules_for(xml) == []


def test_hidden_and_zero_size_nodes_are_ignored():
    xml = hierarchy(
        node(bounds="[0,0][0,0]"),
        node(bounds="[0,0][144,144]", text="Ok", displayed="false"),
    )
    assert rules_for(xml) == []


def test_disabled_control_is_not_flagged():
    assert rules_for(hierarchy(node(bounds="[0,0][60,60]", enabled="false"))) == []


def test_edit_text_with_hint_is_accepted():
    xml = hierarchy(node(clazz="android.widget.EditText", clickable="false", hint="Email"))
    assert rules_for(xml) == []


# --- density awareness ---------------------------------------------------

def test_same_pixels_differ_by_density():
    """The bug this replaces: a fixed pixel threshold for a dp requirement."""
    xml = hierarchy(node(desc="Close", bounds="[0,0][100,100]"))
    at_mdpi = sorted(f.rule for f in analyze(parse(xml), 160))    # 100dp — fine
    at_xxxhdpi = sorted(f.rule for f in analyze(parse(xml), 640))  # 25dp — tight
    assert at_mdpi == []
    assert "target_size_below_recommended" in at_xxxhdpi


# --- screen identity -----------------------------------------------------

def test_signature_ignores_text_but_tracks_structure():
    a = hierarchy(node(rid="com.example.app:id/title", text="Hello"))
    b = hierarchy(node(rid="com.example.app:id/title", text="Goodbye"))
    c = hierarchy(node(rid="com.example.app:id/other", text="Hello"))
    act = "com.example.app.MainActivity"
    assert screen_signature(parse(a), act) == screen_signature(parse(b), act)
    assert screen_signature(parse(a), act) != screen_signature(parse(c), act)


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
        print(f"RULES_TESTS_FAILED ({failures})")
        raise SystemExit(1)
    print("RULES_TESTS_OK")
