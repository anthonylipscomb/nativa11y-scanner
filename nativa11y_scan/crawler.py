"""Depth-first UI crawler that audits every screen it reaches.

Safety model — read this before pointing it at a real device:

* Never types text, so it cannot fill in a payment or login form.
* Refuses to tap controls whose accessible name matches a destructive pattern
  (pay, order, delete, send, sign out, ...). See ``DESTRUCTIVE``.
* Aborts the current branch if the foreground package leaves the target app,
  so it cannot wander into the launcher, a browser, or another app.
* Bounded by ``--max-actions`` and ``--max-depth``.

These rails reduce risk; they do not eliminate it. Crawl logged-out builds or
throwaway accounts, never a device signed in to banking or shopping apps.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from .device import Device, DeviceError
from .rules import (
    Finding,
    Node,
    analyze,
    parse,
    screen_signature,
    unrendered_containers,
)

DESTRUCTIVE = re.compile(
    r"\b("
    r"pay|paying|payment|purchase|buy|order|checkout|place\s+order|"
    r"confirm|submit|send|transfer|withdraw|deposit|"
    r"delete|remove|clear|erase|reset|wipe|cancel\s+(subscription|account|order)|"
    r"sign\s*out|log\s*out|unsubscribe|subscribe|upgrade|"
    r"call|dial|emergency|911|"
    r"share|post|publish|report|block|report\s+abuse|"
    r"uninstall|factory|format|deactivate|close\s+account"
    r")\b",
    re.IGNORECASE,
)

# Controls that leave the app entirely.
EXTERNAL = re.compile(
    r"\b(open\s+in|browser|website|help\s+cent|support|privacy|terms|rate\s+us|"
    r"facebook|twitter|instagram|google\s+play|app\s+store)\b",
    re.IGNORECASE,
)


@dataclass
class Step:
    """A replayable tap."""

    rid: str
    name: str
    clazz: str
    x: int
    y: int

    def matches(self, node: Node) -> bool:
        if self.rid and node.rid == self.rid:
            return True
        if self.name and node.effective_name() == self.name and node.clazz == self.clazz:
            return True
        return False

    def label(self) -> str:
        return self.name or self.rid.split("/")[-1] or self.clazz.split(".")[-1]


@dataclass
class ScreenRecord:
    signature: str
    activity: str
    path: list[str]
    node_count: int
    findings: list[Finding]
    not_assessed: int = 0
    screenshot: str | None = None
    xml_file: str | None = None


@dataclass
class CrawlResult:
    package: str
    screens: list[ScreenRecord] = field(default_factory=list)
    actions_taken: int = 0
    skipped: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Crawler:
    def __init__(
        self,
        device: Device,
        package: str,
        *,
        max_depth: int = 4,
        max_actions: int = 120,
        max_targets_per_screen: int = 12,
        artifacts_dir=None,
        capture_screenshots: bool = True,
        allow_destructive: bool = False,
        error_budget: int = 6,
        on_event=None,
    ) -> None:
        self.device = device
        self.package = package
        self.max_depth = max_depth
        self.max_actions = max_actions
        self.max_targets_per_screen = max_targets_per_screen
        self.artifacts_dir = artifacts_dir
        self.capture_screenshots = capture_screenshots
        self.allow_destructive = allow_destructive
        self.error_budget = error_budget
        self.on_event = on_event or (lambda *a, **k: None)
        self.result = CrawlResult(package=package)
        self._visited: set[str] = set()
        self._consecutive_errors = 0
        self._aborted = False

    # ---- helpers --------------------------------------------------------

    def _log(self, message: str) -> None:
        self.on_event(message)

    def _in_app(self) -> bool:
        try:
            pkg, _ = self.device.foreground()
        except DeviceError:
            return False
        # Many apps host dialogs in system UI packages; treat those as in-app.
        return pkg == self.package or pkg in ("", "com.android.systemui")

    def _note_error(self, message: str) -> None:
        """Record an error and bail out entirely if the device has wedged."""
        self.result.errors.append(message)
        self._consecutive_errors += 1
        if self._consecutive_errors >= self.error_budget:
            self._aborted = True
            self._log(f"  ! aborting: {self._consecutive_errors} consecutive device errors")

    def _note_success(self) -> None:
        self._consecutive_errors = 0

    def _capture(self):
        screen = self.device.dump()
        root = parse(screen.xml)
        return screen, root

    def _safe_targets(self, root: Node) -> list[Node]:
        from .rules import _is_actionable_target

        out = []
        for node in root.walk():
            if not _is_actionable_target(node):
                continue
            w, h = node.size
            if w < 8 or h < 8:
                continue
            name = node.effective_name()
            if not self.allow_destructive and name and DESTRUCTIVE.search(name):
                self.result.skipped.append(
                    {"reason": "destructive", "name": name, "resource_id": node.rid}
                )
                continue
            if name and EXTERNAL.search(name):
                self.result.skipped.append(
                    {"reason": "leaves_app", "name": name, "resource_id": node.rid}
                )
                continue
            out.append(node)
        # Deterministic order: top-to-bottom, left-to-right.
        out.sort(key=lambda n: (n.bounds[1], n.bounds[0]))
        return out[: self.max_targets_per_screen]

    def _clear_obstructions(self) -> None:
        """Dismiss ANR/crash dialogs and kill whatever foreign app is on top.

        An "isn't responding" dialog sits above everything and swallows Back, so
        a crawler that only presses Back will wedge here until its budget runs
        out. Killing the offending package removes the dialog with it.
        """
        try:
            pkg, activity = self.device.foreground()
        except DeviceError:
            return
        if not pkg or pkg == self.package:
            return

        blob = f"{pkg}/{activity}"
        if "Application Not Responding" in blob or "Application Error" in blob:
            # The dialog names the hung package after the colon.
            hung = blob.split(":")[-1].strip().strip("}")
            if hung and hung != self.package:
                self.result.errors.append(f"dismissed system dialog for {hung}")
                try:
                    self.device.force_stop(hung)
                except DeviceError:
                    pass
            return

        if pkg not in ("android", "com.android.systemui", self.package):
            # We navigated out into a different app; close it rather than
            # leaving it running behind us.
            self.result.skipped.append({"reason": "exited_to", "name": pkg})
            try:
                self.device.force_stop(pkg)
            except DeviceError:
                pass

    def _recover(self, path: list[Step]) -> bool:
        """Get back to the screen reached by ``path``. Returns success."""
        if self._aborted:
            return False
        self._clear_obstructions()
        try:
            for _ in range(3):
                if self._in_app():
                    break
                self.device.back()
            else:
                self._log("  ! left the app; relaunching")
                self.device.force_stop(self.package)
                self.device.launch(self.package)
        except DeviceError as exc:
            self._note_error(f"recover failed: {exc}")
            return False

        if not path:
            return self._in_app()
        return self._replay(path)

    def _replay(self, path: list[Step]) -> bool:
        """Relaunch and re-walk ``path`` by matching each step's element."""
        try:
            self.device.force_stop(self.package)
            self.device.launch(self.package)
        except DeviceError as exc:
            self._note_error(f"replay relaunch failed: {exc}")
            return False

        for step in path:
            if self._aborted:
                return False
            try:
                _, root = self._capture()
            except DeviceError as exc:
                self._note_error(f"replay dump failed: {exc}")
                return False
            match = next((n for n in root.walk() if step.matches(n)), None)
            x, y = match.center if match is not None else (step.x, step.y)
            try:
                self.device.tap(x, y)
            except DeviceError as exc:
                self._note_error(f"replay tap failed: {exc}")
                return False
            if not self._in_app():
                return False
        return True

    def _persist(self, record: ScreenRecord, xml: str, index: int) -> None:
        if not self.artifacts_dir:
            return
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{index:02d}-{record.signature}"
        xml_path = self.artifacts_dir / f"{stem}.xml"
        xml_path.write_text(xml)
        record.xml_file = xml_path.name
        # screencap costs ~6s on an emulator, so only pay it where there is
        # something to illustrate.
        if self.capture_screenshots and record.findings:
            try:
                png = self.artifacts_dir / f"{stem}.png"
                self.device.screenshot(png)
                record.screenshot = png.name
            except DeviceError as exc:
                self.result.errors.append(f"screenshot failed: {exc}")

    # ---- main loop ------------------------------------------------------

    def run(self) -> CrawlResult:
        try:
            self.device.force_stop(self.package)
            self.device.launch(self.package)
        except DeviceError as exc:
            self.result.errors.append(f"launch failed: {exc}")
            return self.result
        time.sleep(1.0)
        self._explore([], depth=0)
        try:
            self.device.force_stop(self.package)
        except DeviceError:
            pass
        return self.result

    def _explore(self, path: list[Step], depth: int, prepared=None) -> None:
        """Audit the current screen and recurse into anything it leads to.

        ``prepared`` is a (Screen, Node) pair the caller already captured — the
        dump costs seconds, so never take it twice for the same state.
        """
        if self._aborted or self.result.actions_taken >= self.max_actions:
            return
        if prepared is not None:
            screen, root = prepared
        else:
            try:
                screen, root = self._capture()
                self._note_success()
            except DeviceError as exc:
                self._note_error(str(exc))
                return

        signature = screen_signature(root, screen.activity)
        if signature in self._visited:
            return
        self._visited.add(signature)

        findings = analyze(root, self.device.density)
        record = ScreenRecord(
            signature=signature,
            activity=screen.activity or "(unknown)",
            path=[s.label() for s in path],
            node_count=sum(1 for _ in root.walk()),
            findings=findings,
            not_assessed=len(unrendered_containers(root, self.device.density)),
        )
        self._persist(record, screen.xml, len(self.result.screens))
        self.result.screens.append(record)
        trail = " > ".join(record.path) or "(launch)"
        self._log(
            f"  screen {len(self.result.screens):>2}  d{depth}  "
            f"{len(findings):>3} findings  {trail[:70]}"
        )

        if depth >= self.max_depth:
            return

        targets = self._safe_targets(root)
        for node in targets:
            if self._aborted or self.result.actions_taken >= self.max_actions:
                return
            step = Step(
                rid=node.rid,
                name=node.effective_name(),
                clazz=node.clazz,
                x=node.center[0],
                y=node.center[1],
            )

            self.result.actions_taken += 1
            try:
                self.device.tap(step.x, step.y)
                self._note_success()
            except DeviceError as exc:
                self._note_error(f"tap failed: {exc}")
                continue

            if not self._in_app():
                self._recover(path)
                continue

            try:
                next_screen, next_root = self._capture()
                self._note_success()
            except DeviceError as exc:
                self._note_error(str(exc))
                self._recover(path)
                continue

            next_sig = screen_signature(next_root, next_screen.activity)
            if next_sig == signature:
                continue  # tap changed nothing structural
            if next_sig in self._visited:
                if not self._go_back_to(signature, path):
                    return
                continue

            self._explore(path + [step], depth + 1, prepared=(next_screen, next_root))

            if not self._go_back_to(signature, path):
                return

    def _go_back_to(self, signature: str, path: list[Step]) -> bool:
        """Press Back and confirm we landed on ``signature``, replaying if not."""
        if self._aborted:
            return False
        try:
            self.device.back()
        except DeviceError as exc:
            self._note_error(f"back failed: {exc}")
        if self._back_landed(signature):
            return True
        return self._recover(path)

    def _back_landed(self, expected: str) -> bool:
        try:
            screen, root = self._capture()
        except DeviceError:
            return False
        if not self._in_app():
            return False
        return screen_signature(root, screen.activity) == expected
