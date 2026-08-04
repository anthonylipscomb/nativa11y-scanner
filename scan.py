#!/usr/bin/env python3
"""NativA11y Android accessibility scanner.

Single screen:
    ./scan.py --package com.example.app --screen-only -o report.json

Full crawl:
    ./scan.py --package com.example.app --out-dir ./out --max-depth 4

The crawler taps through the app automatically. It never types, refuses
destructive-looking controls, and stays inside the target package — but it is
still automation driving a live app. Use an emulator or a device with no real
accounts signed in. Running against a non-emulator requires --allow-physical.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from nativa11y_scan import report as reporting  # noqa: E402
from nativa11y_scan.crawler import Crawler  # noqa: E402
from nativa11y_scan.device import Device, DeviceError, list_devices  # noqa: E402
from nativa11y_scan.rules import analyze, parse  # noqa: E402


def is_emulator(device: Device) -> bool:
    try:
        if device.sh("getprop", "ro.kernel.qemu").strip() == "1":
            return True
        model = device.sh("getprop", "ro.product.model").strip().lower()
        return "sdk" in model or "emulator" in model or "android sdk" in model
    except DeviceError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--package", required=True, help="Target application id")
    parser.add_argument("--label", help="Human-readable app name for the report")
    parser.add_argument("--serial", help="adb device serial")
    parser.add_argument(
        "--screen-only",
        action="store_true",
        help="Audit only the current foreground screen; do not crawl",
    )
    parser.add_argument("--max-depth", type=int, default=4)
    parser.add_argument("--max-actions", type=int, default=120)
    parser.add_argument("--max-targets", type=int, default=12)
    parser.add_argument("--settle", type=float, default=0.8, help="Seconds after each tap")
    parser.add_argument("--out-dir", type=Path, help="Directory for report + artifacts")
    parser.add_argument("-o", "--output", type=Path, help="JSON report path (screen-only)")
    parser.add_argument("--no-screenshots", action="store_true")
    parser.add_argument(
        "--allow-physical",
        action="store_true",
        help="Permit crawling a non-emulator device (dangerous on personal phones)",
    )
    parser.add_argument(
        "--allow-destructive",
        action="store_true",
        help="Disable the destructive-control blocklist. Almost never correct.",
    )
    args = parser.parse_args()

    serial = args.serial
    if not serial:
        serials = list_devices()
        if not serials:
            print("error: no adb devices attached", file=sys.stderr)
            return 2
        if len(serials) > 1:
            print(f"error: multiple devices, pass --serial ({', '.join(serials)})",
                  file=sys.stderr)
            return 2
        serial = serials[0]

    device = Device(serial=serial, settle=args.settle)
    label = args.label or args.package.split(".")[-1].title()

    try:
        info = device.describe()
    except DeviceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not device.is_installed(args.package):
        print(f"error: {args.package} is not installed on {serial}", file=sys.stderr)
        return 2

    # ---- single screen --------------------------------------------------
    if args.screen_only:
        screen = device.dump()
        root = parse(screen.xml)
        findings = analyze(root, device.density)
        out = {
            "tool": "nativa11y-scan",
            "mode": "screen",
            "app": {"label": label, "package": args.package},
            "device": info,
            "activity": screen.activity,
            "node_count": sum(1 for _ in root.walk()),
            "finding_count": len(findings),
            "findings": [f.__dict__ for f in findings],
        }
        text = json.dumps(out, indent=2)
        if args.output:
            args.output.write_text(text)
        print(text)
        return 0

    # ---- crawl ----------------------------------------------------------
    if not is_emulator(device) and not args.allow_physical:
        print(
            f"refusing to crawl {info.get('model')} ({serial}): not an emulator.\n"
            "Automated tapping on a device signed in to real accounts can send\n"
            "messages, place orders, or move money. Re-run with --allow-physical\n"
            "only if this device has no real accounts.",
            file=sys.stderr,
        )
        return 3

    out_dir = args.out_dir or Path(f"scan-{args.package}")
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"scanning {label} ({args.package})")
    print(f"  device {info['model']} · Android {info['android_release']} · "
          f"{info['density_dpi']}dpi · {info['screen_dp']}dp")

    crawler = Crawler(
        device,
        args.package,
        max_depth=args.max_depth,
        max_actions=args.max_actions,
        max_targets_per_screen=args.max_targets,
        artifacts_dir=out_dir / "screens",
        capture_screenshots=not args.no_screenshots,
        allow_destructive=args.allow_destructive,
        on_event=print,
    )
    result = crawler.run()

    built = reporting.build(result, info, label)
    reporting.write_json(built, out_dir / "report.json")
    reporting.write_html(built, out_dir / "report.html")

    totals = built["totals"]
    print(
        f"\n{built['coverage']['screens_reached']} screens · "
        f"{totals['findings']} findings "
        f"({totals['by_severity'].get('serious', 0)} serious, "
        f"{totals['by_severity'].get('moderate', 0)} moderate, "
        f"{totals['by_severity'].get('advisory', 0)} advisory)"
    )
    print(f"report: {out_dir / 'report.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
