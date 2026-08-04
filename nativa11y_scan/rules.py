"""Density-aware accessibility rules over a uiautomator hierarchy.

Every rule carries the WCAG success criterion and EN 301 549 clause it maps to,
so findings drop straight into the ACR template.

Design bias: false negatives over false positives. A finding that a client can
refute costs more credibility than one we missed.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field

# WCAG 2.5.8 Target Size (Minimum), AA — 24x24 CSS px
MIN_TARGET_DP = 24.0
# Material / HIG recommendation, and WCAG 2.5.5 Target Size (Enhanced), AAA — 44-48dp
RECOMMENDED_TARGET_DP = 48.0

GENERIC_NAMES = {
    "button", "image", "icon", "label", "view", "item", "text", "link",
    "imageview", "imagebutton", "textview", "unlabeled", "untitled",
    "photo", "picture", "graphic", "n/a", "null", "todo", "test",
}

ROLE_WORDS = ("button", "image", "icon", "graphic", "link", "checkbox", "switch")

IMAGE_CLASSES = ("ImageView", "ImageButton", "AppCompatImageView", "AppCompatImageButton")


@dataclass
class Finding:
    severity: str          # serious | moderate | advisory
    rule: str
    detail: str
    wcag: str
    en301549: str
    resource_id: str
    bounds: str
    clazz: str
    name: str = ""

    def key(self) -> tuple:
        return (self.rule, self.resource_id, self.clazz, self.name, self.bounds)


@dataclass
class Node:
    attrib: dict
    children: list["Node"] = field(default_factory=list)
    parent: "Node | None" = None

    # -- convenience ------------------------------------------------------
    @property
    def clickable(self) -> bool:
        return self.attrib.get("clickable") == "true"

    @property
    def interactive(self) -> bool:
        return any(
            self.attrib.get(k) == "true"
            for k in ("clickable", "long-clickable", "checkable")
        )

    @property
    def enabled(self) -> bool:
        return self.attrib.get("enabled") != "false"

    @property
    def visible(self) -> bool:
        return self.attrib.get("displayed") != "false"

    @property
    def text(self) -> str:
        return (self.attrib.get("text") or "").strip()

    @property
    def desc(self) -> str:
        return (self.attrib.get("content-desc") or "").strip()

    @property
    def hint(self) -> str:
        return (self.attrib.get("hint") or "").strip()

    @property
    def name(self) -> str:
        """Accessible name as TalkBack would resolve it for this node alone."""
        return self.desc or self.text

    @property
    def clazz(self) -> str:
        return self.attrib.get("class") or ""

    @property
    def rid(self) -> str:
        return self.attrib.get("resource-id") or ""

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        raw = self.attrib.get("bounds") or ""
        match = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", raw)
        if not match:
            return (0, 0, 0, 0)
        return tuple(int(g) for g in match.groups())  # type: ignore[return-value]

    @property
    def size(self) -> tuple[int, int]:
        l, t, r, b = self.bounds
        return (r - l, b - t)

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.bounds
        return ((l + r) // 2, (t + b) // 2)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def has_labeled_descendant(self) -> bool:
        return any(n.name for n in self.walk() if n is not self)

    def has_clickable_ancestor(self) -> bool:
        node = self.parent
        while node is not None:
            if node.clickable:
                return True
            node = node.parent
        return False

    def effective_name(self) -> str:
        """Name TalkBack announces, including merged descendant text."""
        if self.name:
            return self.name
        parts = [n.name for n in self.walk() if n is not self and n.name]
        return " ".join(parts).strip()


def parse(xml_text: str) -> Node:
    root_el = ET.fromstring(xml_text)

    def build(el, parent=None) -> Node:
        node = Node(attrib=dict(el.attrib), parent=parent)
        node.children = [build(child, node) for child in el if child.tag == "node"]
        return node

    # <hierarchy> wraps the real root node(s)
    top = Node(attrib=dict(root_el.attrib))
    top.children = [build(child, top) for child in root_el if child.tag == "node"]
    return top


def screen_signature(root: Node, activity: str) -> str:
    """Structural fingerprint — stable across text/content changes."""
    parts = [activity]
    for node in root.walk():
        if not node.visible:
            continue
        rid = node.rid.split("/")[-1] if node.rid else ""
        if rid or node.interactive:
            parts.append(f"{node.clazz.split('.')[-1]}#{rid}")
    blob = "|".join(sorted(set(parts)))
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _is_actionable_target(node: Node) -> bool:
    """Outermost enabled+visible clickable — the thing a finger actually hits."""
    return (
        node.clickable
        and node.enabled
        and node.visible
        and not node.has_clickable_ancestor()
        and all(d > 0 for d in node.size)
    )


def _is_unrendered(node: Node, density: int) -> bool:
    """A large clickable container whose subtree has not composed yet.

    Lazy lists report an item's bounds before its children exist, so a card at
    the edge of the viewport shows up as a big empty clickable. It has no
    accessible name at that instant, but it is a composition race rather than a
    defect in the app, and reporting it wastes a client's time chasing nothing.

    Small empty clickables are *not* covered by this — an unlabeled icon button
    looks the same and is a genuine defect.
    """
    w_dp = node.size[0] * 160.0 / density
    h_dp = node.size[1] * 160.0 / density
    if w_dp < 96 or h_dp < 48:
        return False
    descendants = [n for n in node.walk() if n is not node]
    if len(descendants) > 3:
        return False
    return not any(n.name or n.text for n in descendants)


def unrendered_containers(root: Node, density: int) -> list[Node]:
    """Targets excluded from analysis because their content had not composed."""
    return [
        n for n in root.walk() if _is_actionable_target(n) and _is_unrendered(n, density)
    ]


def analyze(root: Node, density: int) -> list[Finding]:
    findings: list[Finding] = []
    px_to_dp = lambda px: px * 160.0 / density  # noqa: E731

    targets = [
        n
        for n in root.walk()
        if _is_actionable_target(n) and not _is_unrendered(n, density)
    ]

    for node in targets:
        w, h = node.size
        w_dp, h_dp = px_to_dp(w), px_to_dp(h)
        name = node.effective_name()

        # --- 1. Unlabeled interactive control (WCAG 4.1.2) ---------------
        if not name:
            findings.append(
                Finding(
                    severity="serious",
                    rule="missing_accessible_name",
                    detail=(
                        "Interactive control exposes no text, content-desc, or labeled "
                        "descendant. TalkBack announces it only by class name."
                    ),
                    wcag="4.1.2 Name, Role, Value (A)",
                    en301549="11.5.2.5 Object information",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                )
            )

        # --- 2. Target size (WCAG 2.5.8 AA / 2.5.5 AAA) -------------------
        smallest = min(w_dp, h_dp)
        if smallest < MIN_TARGET_DP:
            findings.append(
                Finding(
                    severity="serious",
                    rule="target_size_below_minimum",
                    detail=(
                        f"Touch target is {w_dp:.0f}x{h_dp:.0f}dp ({w}x{h}px at "
                        f"{density}dpi), below the {MIN_TARGET_DP:.0f}dp WCAG 2.5.8 minimum."
                    ),
                    wcag="2.5.8 Target Size (Minimum) (AA)",
                    en301549="11.5.2.x / WCAG 2.2 AA",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                    name=name,
                )
            )
        elif smallest < RECOMMENDED_TARGET_DP:
            findings.append(
                Finding(
                    severity="advisory",
                    rule="target_size_below_recommended",
                    detail=(
                        f"Touch target is {w_dp:.0f}x{h_dp:.0f}dp, under the 48dp "
                        "Material Design minimum. Passes WCAG 2.5.8 AA but is hard to "
                        "hit with motor impairment or tremor."
                    ),
                    wcag="2.5.5 Target Size (Enhanced) (AAA)",
                    en301549="Advisory — Material Design guidance",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                    name=name,
                )
            )

        # --- 3. Generic / non-descriptive name ---------------------------
        if name and name.strip().lower().rstrip(".:") in GENERIC_NAMES:
            findings.append(
                Finding(
                    severity="moderate",
                    rule="generic_accessible_name",
                    detail=(
                        f'Accessible name "{name}" does not describe the control\'s '
                        "purpose."
                    ),
                    wcag="2.4.6 Headings and Labels (AA)",
                    en301549="11.5.2.5 Object information",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                    name=name,
                )
            )

        # --- 4. Role baked into the name ---------------------------------
        lowered = name.lower()
        if name and any(lowered.endswith(f" {w}") for w in ROLE_WORDS):
            findings.append(
                Finding(
                    severity="advisory",
                    rule="role_in_accessible_name",
                    detail=(
                        f'Name "{name}" repeats the control role, which TalkBack already '
                        'announces (e.g. "Submit button button").'
                    ),
                    wcag="4.1.2 Name, Role, Value (A)",
                    en301549="11.5.2.5 Object information",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                    name=name,
                )
            )

        # --- 5. Label in Name mismatch (WCAG 2.5.3) ----------------------
        if node.desc and node.text and node.text.lower() not in node.desc.lower():
            findings.append(
                Finding(
                    severity="moderate",
                    rule="label_in_name_mismatch",
                    detail=(
                        f'Visible text "{node.text}" is not contained in the accessible '
                        f'name "{node.desc}". Voice-control users cannot activate it by '
                        "speaking the visible label."
                    ),
                    wcag="2.5.3 Label in Name (A)",
                    en301549="11.5.2.5 Object information",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                    name=node.desc,
                )
            )

    # --- 6. Duplicate names among sibling targets ------------------------
    by_name: dict[str, list[Node]] = {}
    for node in targets:
        name = node.effective_name()
        if name:
            by_name.setdefault(name.lower(), []).append(node)
    for name, group in by_name.items():
        if len(group) > 1 and len({n.rid for n in group}) <= 1:
            findings.append(
                Finding(
                    severity="moderate",
                    rule="duplicate_accessible_name",
                    detail=(
                        f'{len(group)} controls on this screen share the accessible name '
                        f'"{group[0].effective_name()}" with no distinguishing context.'
                    ),
                    wcag="4.1.2 Name, Role, Value (A)",
                    en301549="11.5.2.5 Object information",
                    resource_id=group[0].rid,
                    bounds=group[0].attrib.get("bounds", ""),
                    clazz=group[0].clazz,
                    name=group[0].effective_name(),
                )
            )

    # --- 7. Unlabeled text entry (WCAG 3.3.2) ----------------------------
    for node in root.walk():
        if "EditText" not in node.clazz:
            continue
        # Compose puts the placeholder/label on a descendant node rather than on
        # the EditText itself, so the whole subtree has to be consulted — the
        # field is labeled even though its own attributes are empty.
        if not (node.hint or node.effective_name()):
            findings.append(
                Finding(
                    severity="serious",
                    rule="text_field_missing_label",
                    detail="Text entry field has no label, hint, or content-desc.",
                    wcag="3.3.2 Labels or Instructions (A)",
                    en301549="11.5.2.5 Object information",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                )
            )

    # --- 8. Unlabeled image used as a control ----------------------------
    for node in targets:
        if any(cls in node.clazz for cls in IMAGE_CLASSES) and not node.effective_name():
            findings.append(
                Finding(
                    severity="serious",
                    rule="image_control_missing_name",
                    detail=(
                        "Image-based control has no content-desc. Screen reader users get "
                        "no indication of its purpose."
                    ),
                    wcag="1.1.1 Non-text Content (A)",
                    en301549="11.1.1.1 Non-text content",
                    resource_id=node.rid,
                    bounds=node.attrib.get("bounds", ""),
                    clazz=node.clazz,
                )
            )

    # de-duplicate — a node can legitimately trip only one instance of a rule
    seen: set[tuple] = set()
    unique: list[Finding] = []
    for finding in findings:
        if finding.key() not in seen:
            seen.add(finding.key())
            unique.append(finding)
    return unique


def to_dicts(findings: list[Finding]) -> list[dict]:
    return [asdict(f) for f in findings]
