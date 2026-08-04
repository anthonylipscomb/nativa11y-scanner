# nativa11y-scan

An Android accessibility scanner that crawls an app by itself.

Point it at a package. It launches the app, taps through the UI depth-first,
backs out, deduplicates screens it has already seen, and scores every screen it
reaches against WCAG 2.1/2.2 success criteria. You get one JSON report and one
self-contained HTML report.

No source code, no instrumentation, no test harness. It works on any installed
APK because it reads the same `AccessibilityNodeInfo` tree that TalkBack does.

```
$ python3 scan.py --package com.example.shop --out-dir ./out

scanning Example Shop (com.example.shop)
  device Pixel 9 Pro XL · Android 15 · 480dpi · 448x997dp
  screen  1  d0    4 findings  (launch)
  screen  2  d1    7 findings  Browse categories
  screen  3  d2   11 findings  Browse categories > Running shoes
  ...
14 screens · 63 findings (22 serious, 27 moderate, 14 advisory)
report: out/report.html
```

## Why this exists

Existing Android accessibility tooling audits **one screen at a time** and needs
you to write the navigation yourself — Espresso tests, a UIAutomator script, or
manual taps in Accessibility Scanner. That is fine for your own app in CI. It is
useless when you have 45 minutes to assess an app you did not build.

This crawls.

## Install

Requires Python 3.10+ and `adb` on your `PATH`. No third-party packages.

```bash
git clone https://github.com/anthonylipscomb/nativa11y-scanner
cd nativa11y-scanner
python3 scan.py --help
```

## Usage

Crawl an app:

```bash
python3 scan.py --package com.example.shop --out-dir ./out
```

Audit only the screen currently on the display, without crawling:

```bash
python3 scan.py --package com.example.shop --screen-only -o screen.json
```

Useful flags:

| Flag | Default | Purpose |
|------|---------|---------|
| `--max-depth` | 4 | How deep to recurse from the launch screen |
| `--max-actions` | 120 | Hard cap on taps for the whole run |
| `--max-targets` | 12 | Controls tried per screen, top-to-bottom |
| `--settle` | 0.8 | Seconds to wait after each tap |
| `--no-screenshots` | off | Skip `screencap` (it is the slowest operation) |
| `--serial` | auto | Pick a device when several are attached |

## Safety

**Do not run the crawler against a device signed in to real accounts.** It taps
buttons. On a logged-in shopping or banking app that can place an order, send a
message, or move money.

The built-in rails reduce the risk but do not remove it:

- It never types, so it cannot complete a form.
- It skips controls whose accessible name matches a destructive pattern — pay,
  buy, order, checkout, confirm, send, transfer, delete, sign out, and others.
  Skipped controls are listed in the report so coverage gaps are visible.
- It skips controls that look like they leave the app (browser, help centre,
  social links).
- It aborts a branch if the foreground package stops being the target app.
- It stops after `--max-actions` taps, or after 6 consecutive device errors.
- **It refuses to crawl a non-emulator device** unless you pass
  `--allow-physical`.

Run it on an emulator, or on a device with throwaway accounts.

## What it checks

Every finding carries the WCAG success criterion and the EN 301 549 clause it
maps to, so results drop straight into an ACR.

| Rule | Severity | WCAG |
|------|----------|------|
| `missing_accessible_name` | serious | 4.1.2 Name, Role, Value (A) |
| `image_control_missing_name` | serious | 1.1.1 Non-text Content (A) |
| `text_field_missing_label` | serious | 3.3.2 Labels or Instructions (A) |
| `target_size_below_minimum` | serious | 2.5.8 Target Size (Minimum) (AA) |
| `label_in_name_mismatch` | moderate | 2.5.3 Label in Name (A) |
| `duplicate_accessible_name` | moderate | 4.1.2 Name, Role, Value (A) |
| `generic_accessible_name` | moderate | 2.4.6 Headings and Labels (AA) |
| `target_size_below_recommended` | advisory | 2.5.5 Target Size (Enhanced) (AAA) |
| `role_in_accessible_name` | advisory | 4.1.2 Name, Role, Value (A) |

Target sizes are measured in **density-independent pixels**, read from the
device at runtime. A 100px control is 62dp on an mdpi tablet and 25dp on an
xxxhdpi phone; tools that compare raw pixels against a fixed threshold report
the wrong answer on most hardware.

Only the **outermost clickable** node is evaluated for target size and naming.
A 24dp icon inside a full-width clickable row is not a small target — the row is
what the finger hits — and flagging it is the most common false positive in
hierarchy-based scanners.

## What it cannot check

Automated tooling catches a minority of real accessibility defects. This one
cannot assess:

- Focus order and meaningful sequence
- Whether an accessible name is *accurate*, only whether one exists
- Colour contrast (not exposed in the node tree — use Accessibility Scanner)
- Screen reader flow, gesture conflicts, or announcement timing
- Anything behind a login, a captcha, or a destructive control it refused to tap
- Content in `WebView`s, which expose a flattened tree

Treat the output as the floor, not the ceiling. A clean report means the obvious
defects are absent, not that the app is accessible.

## Tests

```bash
for t in tests/test_*.py; do python3 "$t"; done
```

No device and no third-party packages required (`python3 -m pytest tests -q`
also works if you have pytest). The suite covers both directions: that each rule fires on a
real defect, and that clean markup produces nothing.

`tests/test_real_hierarchies.py` runs against `uiautomator` dumps captured from
Google's [Now in Android](https://github.com/android/nowinandroid) — the two
false positives those fixtures pin down (a Compose text field whose placeholder
lives on a descendant node, and a lazy-list item that publishes bounds before
its children compose) were not reproducible with synthetic XML.

## Reading the output

`report.json` is stable and scriptable:

```jsonc
{
  "coverage":  { "screens_reached": 14, "actions_taken": 96,
                 "controls_skipped_for_safety": 3 },
  "totals":    { "findings": 63, "unique_defects": 41,
                 "by_severity": { "serious": 22, "moderate": 27 } },
  "screens":   [ { "path": ["Browse categories"], "findings": [ /* ... */ ] } ],
  "skipped_controls": [ { "reason": "destructive", "name": "Place order" } ]
}
```

`report.html` is a single file you can send to a client.

## Licence

MIT. Part of [NativA11y](https://nativa11y.com).
