"""Aggregate crawl results into JSON and a self-contained HTML report."""

from __future__ import annotations

import html
import json
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone

SEVERITY_ORDER = {"serious": 0, "moderate": 1, "advisory": 2}
SEVERITY_COLOR = {"serious": "#b3261e", "moderate": "#a15c00", "advisory": "#5b6470"}


def build(result, device_info: dict, app_label: str) -> dict:
    screens = []
    rule_counts: Counter = Counter()
    severity_counts: Counter = Counter()
    unique: set = set()

    for screen in result.screens:
        findings = sorted(
            screen.findings, key=lambda f: SEVERITY_ORDER.get(f.severity, 9)
        )
        for finding in findings:
            rule_counts[finding.rule] += 1
            severity_counts[finding.severity] += 1
            unique.add(finding.key())
        screens.append(
            {
                "signature": screen.signature,
                "activity": screen.activity,
                "path": screen.path,
                "node_count": screen.node_count,
                "finding_count": len(findings),
                "not_assessed": screen.not_assessed,
                "screenshot": screen.screenshot,
                "xml_file": screen.xml_file,
                "findings": [asdict(f) for f in findings],
            }
        )

    return {
        "tool": "nativa11y-scan",
        "schema_version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "app": {"label": app_label, "package": result.package},
        "device": device_info,
        "coverage": {
            "screens_reached": len(result.screens),
            "actions_taken": result.actions_taken,
            "controls_skipped_for_safety": len(result.skipped),
            # Lazy-list items whose children had not composed when we captured.
            # Excluded rather than reported, since the absence of a name at that
            # instant is a composition race, not a defect.
            "containers_not_assessed": sum(s["not_assessed"] for s in screens),
        },
        "totals": {
            "findings": sum(s["finding_count"] for s in screens),
            "unique_defects": len(unique),
            "by_severity": dict(severity_counts),
            "by_rule": dict(rule_counts.most_common()),
        },
        "screens": screens,
        "skipped_controls": result.skipped,
        "errors": result.errors,
    }


def write_json(report: dict, path) -> None:
    path.write_text(json.dumps(report, indent=2))


def write_html(report: dict, path) -> None:
    e = html.escape
    app = report["app"]
    dev = report["device"]
    totals = report["totals"]

    sev_chips = "".join(
        f'<span class="chip" style="background:{SEVERITY_COLOR.get(k, "#555")}">'
        f"{v} {e(k)}</span>"
        for k, v in sorted(
            totals["by_severity"].items(), key=lambda kv: SEVERITY_ORDER.get(kv[0], 9)
        )
    )

    rows = []
    for screen in report["screens"]:
        if not screen["findings"]:
            continue
        trail = " › ".join(screen["path"]) or "(launch screen)"
        rows.append(
            f'<h3>{e(trail)} <small>{e(screen["activity"].split(".")[-1])} · '
            f'{screen["finding_count"]} findings</small></h3>'
        )
        rows.append("<table><thead><tr><th>Severity</th><th>Rule</th><th>Detail</th>"
                    "<th>WCAG</th><th>Element</th></tr></thead><tbody>")
        for f in screen["findings"]:
            color = SEVERITY_COLOR.get(f["severity"], "#555")
            element = f["resource_id"].split("/")[-1] or f["clazz"].split(".")[-1]
            rows.append(
                f'<tr><td><span class="sev" style="color:{color}">{e(f["severity"])}'
                f'</span></td><td><code>{e(f["rule"])}</code></td>'
                f'<td>{e(f["detail"])}</td><td>{e(f["wcag"])}</td>'
                f'<td><code>{e(element)}</code></td></tr>'
            )
        rows.append("</tbody></table>")

    body = "\n".join(rows) or "<p>No findings recorded.</p>"

    path.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Accessibility scan — {e(app['label'])}</title>
<style>
:root {{ --ink:#12161c; --muted:#5b6470; --line:#e3e6ea; }}
* {{ box-sizing:border-box; }}
body {{ font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  color:var(--ink); max-width:1000px; margin:0 auto; padding:2.5rem 1.25rem; }}
h1 {{ font-size:1.6rem; margin:0 0 .25rem; letter-spacing:-.02em; }}
h3 {{ margin:2rem 0 .5rem; font-size:1.05rem; }}
h3 small {{ font-weight:400; color:var(--muted); }}
.meta {{ color:var(--muted); font-size:.9rem; margin-bottom:1.25rem; }}
.chip {{ display:inline-block; color:#fff; border-radius:999px;
  padding:.15rem .6rem; font-size:.8rem; margin-right:.4rem; }}
table {{ border-collapse:collapse; width:100%; font-size:.86rem; }}
th,td {{ text-align:left; padding:.5rem .6rem; border-bottom:1px solid var(--line);
  vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; font-size:.78rem;
  text-transform:uppercase; letter-spacing:.04em; }}
code {{ font-size:.85em; background:#f4f5f7; padding:.1rem .3rem; border-radius:3px; }}
.sev {{ font-weight:600; }}
.note {{ background:#f7f8fa; border-left:3px solid var(--line);
  padding:.85rem 1rem; margin:1.5rem 0; font-size:.87rem; color:var(--muted); }}
</style></head><body>
<h1>Accessibility scan — {e(app['label'])}</h1>
<div class="meta">
  <code>{e(app['package'])}</code> · {e(dev.get('model',''))},
  Android {e(str(dev.get('android_release','')))},
  {e(str(dev.get('density_dpi','')))}dpi ({e(str(dev.get('screen_dp','')))}dp) ·
  {report['generated_at']}
</div>
<p>{sev_chips}</p>
<div class="meta">
  {report['coverage']['screens_reached']} screens reached ·
  {report['coverage']['actions_taken']} actions ·
  {report['coverage']['controls_skipped_for_safety']} controls skipped for safety
</div>
{body}
<div class="note">
Automated evaluation only. Automated checks surface a minority of WCAG failures —
they cannot assess focus order, meaningful sequence, alt-text quality, or screen
reader flow. This report is a conformance evaluation input, not a certification,
and does not establish legal compliance under the ADA, EAA, or Section 508.
</div>
</body></html>
""")
