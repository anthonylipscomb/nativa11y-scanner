"""Regression tests against hierarchies captured from a real app.

Fixtures are `uiautomator` dumps of Now in Android (Google's Compose sample,
Apache 2.0) on a 480dpi Android 15 emulator. Each one encodes a false positive
the scanner produced on its first run against real Compose output — synthetic
XML did not surface any of these, because they come from how Compose actually
lays out its semantics tree.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nativa11y_scan.rules import analyze, parse, unrendered_containers  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DENSITY = 480


def load(name: str):
    return parse((FIXTURES / name).read_text())


def rules_in(name: str) -> list[str]:
    return [f.rule for f in analyze(load(name), DENSITY)]


def test_compose_text_field_labeled_by_descendant_is_not_flagged():
    """Compose puts the placeholder on a child node, not on the EditText.

    The EditText's own text/desc/hint are all empty, so a rule that only reads
    the node's own attributes reports a labeled search box as unlabeled.
    """
    root = load("nia-search.xml")
    field = next(n for n in root.walk() if "searchTextField" in n.rid)
    assert field.text == "" and field.desc == "" and field.hint == ""
    assert field.effective_name() == "Search"
    assert "text_field_missing_label" not in rules_in("nia-search.xml")


def test_uncomposed_lazy_list_item_is_not_reported_as_unlabeled():
    """A card at the viewport edge reports bounds before its children exist."""
    root = load("nia-launch.xml")
    cards = {n.rid.split("/")[-1]: n for n in root.walk() if "newsResourceCard" in n.rid}

    composed = cards["newsResourceCard:7"]
    pending = cards["newsResourceCard:9"]
    assert composed.effective_name() != ""
    assert pending.effective_name() == ""

    # The pending card is excluded from analysis and surfaced separately.
    assert "missing_accessible_name" not in rules_in("nia-launch.xml")
    not_assessed = unrendered_containers(root, DENSITY)
    assert pending in not_assessed


def test_small_empty_clickable_is_still_a_defect():
    """The un-composed exclusion must not swallow unlabeled icon buttons."""
    from nativa11y_scan.rules import _is_unrendered

    root = parse(
        "<hierarchy rotation=\"0\">"
        '<node index="0" text="" resource-id="" class="android.widget.ImageButton"'
        ' package="p" content-desc="" checkable="false" checked="false"'
        ' clickable="true" enabled="true" focusable="true" focused="false"'
        ' scrollable="false" long-clickable="false" password="false"'
        ' selected="false" bounds="[0,0][144,144]" displayed="true"/>'
        "</hierarchy>"
    )
    button = next(n for n in root.walk() if n.clickable)
    assert not _is_unrendered(button, DENSITY)
    assert "missing_accessible_name" in [f.rule for f in analyze(root, DENSITY)]


def test_genuine_undersized_row_is_still_reported():
    """A 40dp interest row is a real advisory and must survive the fixes."""
    found = [f for f in analyze(load("nia-interests.xml"), DENSITY)
             if f.rule == "target_size_below_recommended"]
    assert found, "expected the 40dp row to still be flagged"
    assert "40dp" in found[0].detail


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
        print(f"REAL_HIERARCHY_TESTS_FAILED ({failures})")
        raise SystemExit(1)
    print("REAL_HIERARCHY_TESTS_OK")
