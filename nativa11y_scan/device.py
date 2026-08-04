"""ADB wrapper for accessibility scanning."""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass

DUMP_REMOTE = "/sdcard/nativa11y_dump.xml"


class DeviceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Screen:
    """A captured UI state."""

    xml: str
    package: str
    activity: str


class Device:
    def __init__(self, serial: str | None = None, settle: float = 0.8) -> None:
        self.serial = serial
        self.settle = settle
        self._density: int | None = None
        self._size: tuple[int, int] | None = None

    # ---- plumbing -------------------------------------------------------

    def _cmd(self, *args: str) -> list[str]:
        base = ["adb"]
        if self.serial:
            base += ["-s", self.serial]
        return base + list(args)

    def sh(self, *args: str, timeout: int = 60) -> str:
        try:
            out = subprocess.run(
                self._cmd("shell", *args),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            # A cold emulator can take tens of seconds to service `input` or
            # `uiautomator`, which each spin up a JVM on device.
            raise DeviceError(f"adb shell {' '.join(args)}: timed out after {timeout}s") from exc
        if out.returncode != 0:
            raise DeviceError(f"adb shell {' '.join(args)}: {out.stderr.strip()}")
        return out.stdout

    def _binary(self, *args: str, timeout: int = 60) -> bytes:
        try:
            out = subprocess.run(self._cmd(*args), capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise DeviceError(f"adb {' '.join(args)}: timed out after {timeout}s") from exc
        if out.returncode != 0:
            raise DeviceError(f"adb {' '.join(args)}: {out.stderr.decode(errors='replace')}")
        return out.stdout

    # ---- metrics --------------------------------------------------------

    @property
    def density(self) -> int:
        """Effective screen density in dpi (override wins over physical)."""
        if self._density is None:
            raw = self.sh("wm", "density")
            override = re.search(r"Override density:\s*(\d+)", raw)
            physical = re.search(r"Physical density:\s*(\d+)", raw)
            match = override or physical
            if not match:
                raise DeviceError(f"could not parse density from: {raw!r}")
            self._density = int(match.group(1))
        return self._density

    @property
    def size(self) -> tuple[int, int]:
        if self._size is None:
            raw = self.sh("wm", "size")
            override = re.search(r"Override size:\s*(\d+)x(\d+)", raw)
            physical = re.search(r"Physical size:\s*(\d+)x(\d+)", raw)
            match = override or physical
            if not match:
                raise DeviceError(f"could not parse size from: {raw!r}")
            self._size = (int(match.group(1)), int(match.group(2)))
        return self._size

    def px_to_dp(self, px: int) -> float:
        return px * 160.0 / self.density

    def describe(self) -> dict[str, object]:
        w, h = self.size
        return {
            "model": self.sh("getprop", "ro.product.model").strip(),
            "manufacturer": self.sh("getprop", "ro.product.manufacturer").strip(),
            "android_release": self.sh("getprop", "ro.build.version.release").strip(),
            "sdk_int": int(self.sh("getprop", "ro.build.version.sdk").strip() or 0),
            "density_dpi": self.density,
            "screen_px": f"{w}x{h}",
            "screen_dp": f"{round(self.px_to_dp(w))}x{round(self.px_to_dp(h))}",
        }

    # ---- state ----------------------------------------------------------

    def foreground(self) -> tuple[str, str]:
        """Return (package, activity) of the focused window."""
        return parse_focus(self.sh("dumpsys", "window", "displays"))

    def dump(self, retries: int = 4) -> Screen:
        """Capture the current hierarchy, retrying while the UI is animating."""
        last: Exception | None = None
        for attempt in range(retries):
            try:
                self.sh("uiautomator", "dump", DUMP_REMOTE, timeout=45)
                xml = self._binary("exec-out", "cat", DUMP_REMOTE).decode(
                    "utf-8", errors="replace"
                )
                if "<hierarchy" in xml:
                    pkg, act = self.foreground()
                    return Screen(xml=xml, package=pkg, activity=act)
                last = DeviceError("dump produced no hierarchy")
            except (DeviceError, subprocess.TimeoutExpired) as exc:
                last = exc
            time.sleep(0.8 * (attempt + 1))
        raise DeviceError(f"uiautomator dump failed after {retries} attempts: {last}")

    # ---- actions --------------------------------------------------------

    def tap(self, x: int, y: int) -> None:
        self.sh("input", "tap", str(x), str(y))
        time.sleep(self.settle)

    def back(self) -> None:
        self.sh("input", "keyevent", "KEYCODE_BACK")
        time.sleep(self.settle)

    def launch(self, package: str) -> None:
        self.sh(
            "monkey",
            "-p",
            package,
            "-c",
            "android.intent.category.LAUNCHER",
            "1",
            timeout=45,
        )
        time.sleep(self.settle * 2)

    def force_stop(self, package: str) -> None:
        self.sh("am", "force-stop", package)
        time.sleep(0.5)

    def screenshot(self, path) -> None:
        data = self._binary("exec-out", "screencap", "-p", timeout=45)
        with open(path, "wb") as handle:
            handle.write(data)

    def is_installed(self, package: str) -> bool:
        return bool(self.sh("pm", "list", "packages", package).strip())


def parse_focus(raw: str) -> tuple[str, str]:
    """Extract (package, activity) from `dumpsys window displays` output.

    Not every focused window is an activity. System dialogs look like
    ``Window{20bb3c7 u0 Application Not Responding: com.example}`` with no
    ``package/activity`` pair. Matching only the pair reads those as "no window",
    which is indistinguishable from "still in the target app" and will wedge a
    crawler behind an ANR dialog until its action budget runs out. Return the raw
    descriptor instead so callers can tell the two apart.
    """
    match = re.search(r"mCurrentFocus=Window\{\S+\s+u\d+\s+(.+?)\}", raw)
    descriptor = match.group(1).strip() if match else ""

    if not descriptor or descriptor == "null":
        fallback = re.search(r"mFocusedApp=.*?\s+([\w.]+)/([\w.$]+)", raw)
        if fallback:
            return fallback.group(1), fallback.group(2)
        return "", ""

    if "/" in descriptor:
        package, _, activity = descriptor.partition("/")
        if re.fullmatch(r"[\w.]+", package):
            return package, activity

    # A system window: ANR, crash, volume panel, keyguard.
    return "android", descriptor


def list_devices() -> list[str]:
    out = subprocess.run(["adb", "devices"], capture_output=True, text=True)
    serials = []
    for line in out.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials
