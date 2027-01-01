"""Entrypoint for Olimex ESP32-SBC-FabGL Media Streamer v2.0."""

import os
import sys

# Ensure repo root is on sys.path even when launched from another working directory
_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from desktop.gui import main

if __name__ == "__main__":
    main()
