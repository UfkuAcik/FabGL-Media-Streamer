"""
USB Firmware Flasher for Olimex ESP32-SBC-FabGL
===============================================
Supports:
  1. Quick Flash (Prebuilt binaries via esptool — no compiler needed!)
  2. Build & Flash from Source (PlatformIO)
Streams real-time progress % and log output to callbacks for GUI display.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from typing import Callable, Dict, List, Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREBUILT_DIR = os.path.join(REPO_ROOT, "firmware", "prebuilt")
MANIFEST_PATH = os.path.join(PREBUILT_DIR, "manifest.json")
FIRMWARE_DIR = os.path.join(REPO_ROOT, "firmware")


def has_prebuilt_firmware() -> bool:
    if not os.path.exists(MANIFEST_PATH):
        return False
    try:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            m = json.load(f)
        for seg in m.get("segments", []):
            if not os.path.exists(os.path.join(PREBUILT_DIR, seg["file"])):
                return False
        return len(m.get("segments", [])) > 0
    except Exception:
        return False


def has_platformio() -> bool:
    return shutil.which("pio") is not None or shutil.which("platformio") is not None


def flash_prebuilt(
    port: str,
    baud: int = 921600,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int], None]] = None,
) -> bool:
    def log(msg: str):
        if on_log:
            on_log(msg)

    def prog(pct: int):
        if on_progress:
            on_progress(max(0, min(100, pct)))

    if not has_prebuilt_firmware():
        log("ERROR: Prebuilt firmware files missing in firmware/prebuilt/.")
        return False

    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        manifest: Dict = json.load(f)

    cmd: List[str] = [
        sys.executable, "-m", "esptool",
        "--chip", manifest.get("chip", "esp32"),
        "--port", port,
        "--baud", str(baud),
        "--before", "default-reset",
        "--after", "hard-reset",
        "write-flash", "-z",
        "--flash-mode", manifest.get("flash_mode", "dio"),
        "--flash-freq", manifest.get("flash_freq", "40m"),
        "--flash-size", manifest.get("flash_size", "4MB"),
    ]
    for seg in manifest["segments"]:
        cmd.append(seg["offset"])
        cmd.append(os.path.join(PREBUILT_DIR, seg["file"]))

    log(f"Flashing prebuilt v{manifest.get('version', '2.0')} to {port} @ {baud} baud...")
    prog(2)

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdout is not None
        pct_re = re.compile(r"\((\d{1,3})\s*%\)")
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            log(line)
            m = pct_re.search(line)
            if m:
                prog(int(m.group(1)))
        rc = proc.wait()
        if rc == 0:
            prog(100)
            log("SUCCESS: Firmware flashed & board rebooted!")
            return True
        log(f"ERROR: esptool exited with code {rc}")
        return False
    except Exception as e:
        log(f"ERROR: {e}")
        return False


def build_and_flash_pio(
    port: str,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int], None]] = None,
) -> bool:
    def log(msg: str):
        if on_log:
            on_log(msg)

    def prog(pct: int):
        if on_progress:
            on_progress(max(0, min(100, pct)))

    pio = shutil.which("pio") or shutil.which("platformio")
    if not pio:
        log("ERROR: PlatformIO CLI not found in PATH.")
        return False

    cmd = [pio, "run", "-d", FIRMWARE_DIR, "-t", "upload", "--upload-port", port]
    log(f"Building & flashing via PlatformIO on {port}...")
    prog(5)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdout is not None
        pct_re = re.compile(r"\((\d{1,3})\s*%\)")
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            log(line)
            if "Linking" in line:
                prog(45)
            elif "Uploading" in line:
                prog(55)
            m = pct_re.search(line)
            if m:
                prog(55 + int(int(m.group(1)) * 0.45))
        rc = proc.wait()
        if rc == 0:
            prog(100)
            log("SUCCESS: Build & upload complete!")
            return True
        log(f"ERROR: PlatformIO exited with code {rc}")
        return False
    except Exception as e:
        log(f"ERROR: {e}")
        return False
