"""
Olimex ESP32-SBC-FabGL Media Streamer — PySide6 Desktop GUI
===========================================================
Clean, modern dark-theme workstation GUI supporting:
  - Dual Wireless Transport: Wi-Fi TCP (with UDP Auto-Discovery) & Bluetooth Classic SPP
  - 3 Media Modes: Video File, Audio File (with live VGA Visualizer), Live Desktop (+ WASAPI Audio)
  - Built-in 1-Click USB ESP32 Firmware Flasher (Prebuilt esptool / PlatformIO)
  - Built-in USB Wi-Fi Provisioning & Board Mode Switcher (Wi-Fi <-> Bluetooth)
  - Real-time GPU Video DSP (Linear Oklab + Fixed CAS + 6 Dither Modes)
  - Real-time Audio Dynamics DSP (3-Band EQ + Soft-Limiter + Noise Shaping + IMA-ADPCM)
  - Authentic ESP32 Hardware Framebuffer Screenshot Capture
  - Live ESP32 Telemetry Bar (TX FPS, Real ESP32 FPS, Bitrate, Ratio, Audio Fill, SRAM/PSRAM, RSSI)
"""

import os
import threading
import time
from typing import Dict, Optional

import numpy as np
from PySide6.QtCore import QSettings, Qt, QTimer, Signal, Slot, QThread
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QSizePolicy, QSlider, QStackedWidget, QStatusBar,
    QTextEdit, QVBoxLayout, QWidget,
)

from desktop.audio_dsp import AudioDspEngine, AudioVisualizer, VISUALIZER_STYLES
from desktop.flasher import (
    build_and_flash_pio,
    flash_prebuilt,
    has_platformio,
    has_prebuilt_firmware,
)
from desktop.media_sources import FFmpegMediaSource, ScreenCaptureSource
from desktop.protocol import (
    MODE_BT,
    MODE_WIFI,
    TCP_STREAM_PORT,
    decode_rgb222_to_rgb24,
    encode_delta_or_full,
    encode_half_res_delta,
    pack_audio_adpcm_packet,
    pack_audio_pcm8_packet,
)
from desktop.transport import (
    SerialDeviceHelper,
    StreamTransport,
    discover_wifi_devices,
    list_bt_targets,
    list_serial_ports,
)
from desktop.video_dsp import DITHER_MODES, GPUDspEngine

STYLESHEET = """
QMainWindow, QDialog {
    background-color: #0a0f1d;
}
QWidget {
    color: #e6edf5;
    font-family: 'Segoe UI', Roboto, Arial, sans-serif;
    font-size: 12px;
}
QGroupBox {
    border: 1px solid #1e2d4a;
    border-radius: 7px;
    margin-top: 10px;
    padding: 8px 8px 6px 8px;
    font-weight: 600;
    color: #38bdf8;
    background-color: #10182b;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}
QPushButton {
    background-color: #1d2d4e;
    color: #f1f5f9;
    border: 1px solid #2e4573;
    border-radius: 5px;
    padding: 5px 11px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #283f6b;
    border-color: #38bdf8;
    color: #7dd3fc;
}
QPushButton:pressed {
    background-color: #14223d;
    border-color: #0ea5e9;
    padding-top: 6px;
    padding-bottom: 4px;
}
QPushButton:disabled {
    background-color: #121a2d;
    color: #4b5a75;
    border-color: #1c263b;
}
QPushButton#primaryBtn {
    background-color: #0284c7;
    border-color: #38bdf8;
    color: #ffffff;
}
QPushButton#primaryBtn:hover { background-color: #0ea5e9; }
QPushButton#primaryBtn:pressed {
    background-color: #0369a1;
    padding-top: 6px;
    padding-bottom: 4px;
}
QPushButton#primaryBtn:disabled {
    background-color: #15253b;
    border-color: #233857;
    color: #546e8a;
}
QPushButton#playBtn {
    background-color: #059669;
    border-color: #10b981;
    color: #ffffff;
    font-size: 13px;
    padding: 6px 18px;
}
QPushButton#playBtn:hover { background-color: #10b981; }
QPushButton#playBtn:pressed {
    background-color: #047857;
    padding-top: 7px;
    padding-bottom: 5px;
}
QPushButton#playBtn:disabled {
    background-color: #122422;
    border-color: #1f3c38;
    color: #4d6b66;
}
QPushButton#stopBtn {
    background-color: #b91c1c;
    border-color: #ef4444;
    color: #ffffff;
    padding: 6px 14px;
}
QPushButton#stopBtn:hover { background-color: #dc2626; }
QPushButton#stopBtn:pressed {
    background-color: #7f1d1d;
    border-color: #b91c1c;
    padding-top: 7px;
    padding-bottom: 5px;
}
QPushButton#stopBtn:disabled {
    background-color: #1f1720;
    border-color: #36252f;
    color: #6b535e;
}
QPushButton#flashBtn {
    background-color: #7c3aed;
    border-color: #a78bfa;
    color: #ffffff;
}
QPushButton#flashBtn:hover { background-color: #8b5cf6; }
QPushButton#flashBtn:pressed {
    background-color: #6d28d9;
    padding-top: 6px;
    padding-bottom: 4px;
}
QPushButton#flashBtn:disabled {
    background-color: #1e1830;
    border-color: #31284f;
    color: #645985;
}
QPushButton#buzzerBoostBtn {
    background-color: #162238;
    border: 1px solid #2b4269;
    color: #cbd5e1;
    padding: 4px 10px;
}
QPushButton#buzzerBoostBtn:hover {
    border-color: #f59e0b;
    color: #fde68a;
}
QPushButton#buzzerBoostBtn:pressed {
    background-color: #0f172a;
    padding-top: 5px;
    padding-bottom: 3px;
}
QPushButton#buzzerBoostBtn:checked {
    background-color: #b45309;
    border: 1px solid #fbbf24;
    color: #ffffff;
}
QPushButton#buzzerBoostBtn:checked:hover {
    background-color: #d97706;
}
QPushButton#modeTabBtn {
    background-color: #131d33;
    border: 1px solid #243554;
    padding: 5px 14px;
}
QPushButton#modeTabBtn:checked {
    background-color: #0369a1;
    border-color: #38bdf8;
    color: #ffffff;
}
QPushButton#transportBtn {
    background-color: #131d33;
    border: 1px solid #243554;
    padding: 5px 12px;
}
QPushButton#transportBtn:checked {
    background-color: #0f766e;
    border-color: #2dd4bf;
    color: #ffffff;
}
QPushButton#dspAutoBtn {
    background-color: #0f766e;
    border: 1px solid #2dd4bf;
    color: #ffffff;
}
QPushButton#dspManualBtn {
    background-color: #c2410c;
    border: 1px solid #fb923c;
    color: #ffffff;
}
QLineEdit, QComboBox {
    background-color: #0c1324;
    color: #7dd3fc;
    border: 1px solid #253659;
    border-radius: 4px;
    padding: 4px 8px;
}
QLineEdit:focus, QComboBox:focus { border-color: #38bdf8; }
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border-left: 1px solid #1e2d4a;
    background-color: #131f36;
}
QComboBox::down-arrow {
    image: none;
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #7dd3fc;
}
QComboBox QAbstractItemView {
    background-color: #0c1426;
    color: #e2e8f0;
    border: 1px solid #38bdf8;
    selection-background-color: #0369a1;
    selection-color: #ffffff;
    outline: 0;
}
QComboBox QAbstractItemView::item {
    background-color: #0c1426;
    color: #e2e8f0;
    padding: 5px 8px;
    min-height: 22px;
}
QComboBox QAbstractItemView::item:selected,
QComboBox QAbstractItemView::item:hover {
    background-color: #0369a1;
    color: #ffffff;
}
QTextEdit {
    background-color: #060a14;
    color: #a7f3d0;
    border: 1px solid #1e2d4a;
    border-radius: 4px;
    font-family: Consolas, monospace;
    font-size: 11px;
}
QProgressBar {
    background-color: #0c1324;
    border: 1px solid #1e2d4a;
    border-radius: 4px;
    text-align: center;
    color: #ffffff;
    height: 18px;
}
QProgressBar::chunk {
    background-color: #0ea5e9;
    border-radius: 3px;
}
QSlider::groove:horizontal {
    height: 5px;
    background: #1b2a46;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #38bdf8;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #f8fafc;
    border: 1px solid #38bdf8;
    width: 12px;
    margin: -4px 0;
    border-radius: 6px;
}
QLabel#previewLabel {
    background-color: #04070f;
    border: 1px solid #1f2f4d;
    border-radius: 5px;
}
QLabel#badgeInfo {
    color: #38bdf8;
    background: #0d1d38;
    border: 1px solid #1e3a6d;
    border-radius: 4px;
    padding: 3px 8px;
    font-weight: 600;
}
QStatusBar {
    background-color: #070b15;
    color: #cbd5e1;
    border-top: 1px solid #1a2844;
    font-family: Consolas, 'Segoe UI', monospace;
    font-size: 11px;
}
"""


class FlashWorker(QThread):
    log_line = Signal(str)
    progress = Signal(int)
    finished_ok = Signal(bool)

    def __init__(self, port: str, use_pio: bool):
        super().__init__()
        self.port = port
        self.use_pio = use_pio

    def run(self):
        if self.use_pio:
            ok = build_and_flash_pio(self.port, self.log_line.emit, self.progress.emit)
        else:
            ok = flash_prebuilt(self.port, 921600, self.log_line.emit, self.progress.emit)
        self.finished_ok.emit(ok)


class FlashDialog(QDialog):
    """One-click USB ESP32 firmware flasher dialog."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Flash Olimex ESP32-SBC-FabGL (USB)")
        self.resize(560, 400)
        self.worker: Optional[FlashWorker] = None

        layout = QVBoxLayout(self)
        form = QHBoxLayout()
        form.addWidget(QLabel("USB Serial Port:"))
        self.port_combo = QComboBox()
        form.addWidget(self.port_combo, 1)
        self.refresh_btn = QPushButton("↻ Refresh")
        self.refresh_btn.clicked.connect(self._refresh_ports)
        form.addWidget(self.refresh_btn)
        layout.addLayout(form)

        method_row = QHBoxLayout()
        self.quick_btn = QPushButton("⚡ Quick Flash (Prebuilt)")
        self.quick_btn.setObjectName("flashBtn")
        self.quick_btn.setEnabled(has_prebuilt_firmware())
        self.quick_btn.clicked.connect(lambda: self._start_flash(False))
        method_row.addWidget(self.quick_btn)

        self.pio_btn = QPushButton("🔨 Build && Flash (PlatformIO)")
        self.pio_btn.setEnabled(has_platformio())
        self.pio_btn.clicked.connect(lambda: self._start_flash(True))
        method_row.addWidget(self.pio_btn)
        layout.addLayout(method_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        layout.addWidget(self.log_box, 1)

        info_parts = []
        info_parts.append("Prebuilt Firmware: READY" if has_prebuilt_firmware() else "Prebuilt Firmware: missing")
        info_parts.append("PlatformIO: READY" if has_platformio() else "PlatformIO: not installed")
        layout.addWidget(QLabel(" | ".join(info_parts)))

        self._refresh_ports()

    def _refresh_ports(self):
        self.port_combo.clear()
        ports = list_serial_ports()
        for p in ports:
            if p["is_bt"]:
                continue
            tag = " [ESP32 USB]" if p["is_esp_usb"] else ""
            self.port_combo.addItem(f"{p['device']} — {p['description']}{tag}", p["device"])
        if self.port_combo.count() == 0:
            self.port_combo.addItem("No USB serial ports detected", "")

    def _start_flash(self, use_pio: bool):
        port = self.port_combo.currentData()
        if not port:
            QMessageBox.warning(self, "No Port", "Select a valid USB serial port first.")
            return
        self.log_box.clear()
        self.progress.setValue(0)
        self.quick_btn.setEnabled(False)
        self.pio_btn.setEnabled(False)
        self.worker = FlashWorker(port, use_pio)
        self.worker.log_line.connect(self.log_box.append)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.finished_ok.connect(self._on_done)
        self.worker.start()

    def _on_done(self, ok: bool):
        self.quick_btn.setEnabled(has_prebuilt_firmware())
        self.pio_btn.setEnabled(has_platformio())
        if ok:
            self.log_box.append("\nBoard will reboot in ~1 second and show its status on VGA.")
        else:
            QMessageBox.warning(self, "Flash Failed", "Check the log output for details.")


class WiFiConfigDialog(QDialog):
    """Provision Wi-Fi credentials directly to ESP32 NVS over USB Serial."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Configure ESP32 Wi-Fi (USB)")
        self.resize(390, 190)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.port_combo = QComboBox()
        for p in list_serial_ports():
            if not p["is_bt"]:
                self.port_combo.addItem(f"{p['device']} — {p['description']}", p["device"])
        self.ssid_edit = QLineEdit()
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.Password)
        form.addRow("USB Port:", self.port_combo)
        form.addRow("2.4 GHz SSID:", self.ssid_edit)
        form.addRow("Password:", self.pass_edit)
        layout.addLayout(form)

        save_btn = QPushButton("Save to ESP32 Flash & Reboot")
        save_btn.setObjectName("primaryBtn")
        save_btn.clicked.connect(self._save)
        layout.addWidget(save_btn)

    def _save(self):
        port = self.port_combo.currentData()
        ssid = self.ssid_edit.text().strip()
        pw = self.pass_edit.text()
        if not port or not ssid:
            QMessageBox.warning(self, "Missing Fields", "Select USB port and enter SSID.")
            return
        ok = SerialDeviceHelper(port).set_wifi(ssid, pw)
        if ok:
            QMessageBox.information(self, "Saved", f"Wi-Fi '{ssid}' saved to ESP32 NVS. Board is rebooting into Wi-Fi mode.")
            self.accept()
        else:
            QMessageBox.warning(self, "Error", "Failed to save Wi-Fi credentials over USB serial.")


class VideoStreamerApp(QMainWindow):
    DEFAULT_SCREEN_STEP = -6
    frame_ready = Signal(QImage, QImage)
    conn_changed = Signal(bool, str)
    media_ended = Signal()
    status_msg = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Olimex ESP32-SBC-FabGL Media Streamer (Wi-Fi + Bluetooth)")
        self.resize(1240, 840)
        self.setStyleSheet(STYLESHEET)
        self.setAcceptDrops(True)

        # Core engines
        self.media = FFmpegMediaSource()
        self.screen_cap = ScreenCaptureSource()
        self.transport = StreamTransport()
        self.transport.on_disconnect = lambda msg: self.conn_changed.emit(False, msg)

        # Active state
        self.transport_mode = MODE_WIFI  # MODE_WIFI or MODE_BT
        self.media_mode = 0              # 0=Video, 1=Audio, 2=Desktop
        self.res_w = 320
        self.res_h = 240
        self.target_fps = 30.0
        self.audio_rate = 32000
        self.use_adpcm = False
        self.aspect_mode = "fit"
        self.bt_half_res = True
        self.wifi_half_res = False
        self.osd_enabled = True
        self.audio_mute = False
        self.volume = 1.0
        self.buzzer_boost = False
        self.bass_db = 0.0
        self.mid_db = 0.0
        self.treble_db = 0.0
        self.noise_shaping = True
        self.viz_style = 0

        self.custom_dsp = False
        self.dsp_params = {
            "brightness": 0.0,
            "contrast": 1.06,
            "saturation": 1.12,
            "gamma": 1.0,
            "sharpness": 1.15,
            "dither_mode": 0,
            "dither_strength": 1.0,
            "crt_glow": 0,
        }

        self.is_playing = False
        self.is_paused = False
        self.current_pos = 0.0
        self.media_duration = 0.0
        self._seek_req = False
        self._seek_time = 0.0
        self._stop_ev = threading.Event()
        self._pause_ev = threading.Event()
        self._pause_ev.set()
        self._worker: Optional[threading.Thread] = None
        self._settings = QSettings("FabGLMediaStreamer", "DesktopGUI")
        self.screen_step = max(-16, min(8, int(self._settings.value("vga/screen_step", self.DEFAULT_SCREEN_STEP))))
        self._cleanup_thread: Optional[threading.Thread] = None
        self._audio_pump: Optional[threading.Thread] = None
        self._audio_reset_ev = threading.Event()
        self._latest_viz_audio = np.zeros(256, dtype=np.float32)
        self.audio_level_pct = 0

        self._build_ui()
        self._connect_signals()
        self._refresh_bt_list()
        self._refresh_monitors()

        # Load sample_media.mp4 if present
        sample_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample_media.mp4")
        if os.path.exists(sample_path):
            self._load_media(sample_path)

        self._stat_timer = QTimer(self)
        self._stat_timer.timeout.connect(self._update_status_bar)
        self._stat_timer.start(400)

    def _build_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(7)

        # 1. Connection & Device Bar
        conn_box = QGroupBox("Wireless Connection && Olimex ESP32 Device Control")
        conn_l = QHBoxLayout(conn_box)
        conn_l.setSpacing(6)

        self.btn_wifi = QPushButton("📶 Wi-Fi")
        self.btn_wifi.setObjectName("transportBtn")
        self.btn_wifi.setCheckable(True)
        self.btn_wifi.setChecked(True)
        self.btn_bt = QPushButton("🔵 Bluetooth")
        self.btn_bt.setObjectName("transportBtn")
        self.btn_bt.setCheckable(True)
        conn_l.addWidget(self.btn_wifi)
        conn_l.addWidget(self.btn_bt)

        self.conn_stack = QStackedWidget()
        # Wi-Fi page (compact spacing between IP/Port labels and inputs!)
        wp = QWidget()
        wl = QHBoxLayout(wp)
        wl.setContentsMargins(6, 0, 0, 0)
        wl.setSpacing(5)
        ip_lbl = QLabel("IP:")
        ip_lbl.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        wl.addWidget(ip_lbl)
        self.ip_edit = QLineEdit("192.168.1.11")
        self.ip_edit.setFixedWidth(108)
        wl.addWidget(self.ip_edit)
        wl.addSpacing(6)
        port_lbl = QLabel("Port:")
        port_lbl.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        wl.addWidget(port_lbl)
        self.port_edit = QLineEdit(str(TCP_STREAM_PORT))
        self.port_edit.setFixedWidth(48)
        wl.addWidget(self.port_edit)
        wl.addSpacing(6)
        self.discover_btn = QPushButton("🔍 Discover")
        wl.addWidget(self.discover_btn)
        self.wifi_cfg_btn = QPushButton("📡 WiFi Cfg")
        self.wifi_cfg_btn.setToolTip("Save 2.4 GHz Wi-Fi credentials to ESP32 Flash via USB")
        wl.addWidget(self.wifi_cfg_btn)
        wl.addStretch(1)
        self.conn_stack.addWidget(wp)

        # Bluetooth page
        bp = QWidget()
        bl = QHBoxLayout(bp)
        bl.setContentsMargins(4, 0, 0, 0)
        self.bt_combo = QComboBox()
        self.bt_combo.setMinimumWidth(210)
        bl.addWidget(self.bt_combo, 1)
        self.bt_refresh_btn = QPushButton("↻")
        self.bt_refresh_btn.setFixedWidth(30)
        bl.addWidget(self.bt_refresh_btn)
        self.bt_preset_combo = QComboBox()
        self.bt_preset_combo.addItem("Smooth 160×120 (2×)", True)
        self.bt_preset_combo.addItem("Sharp 320×240 Delta", False)
        bl.addWidget(self.bt_preset_combo)
        self.conn_stack.addWidget(bp)

        conn_l.addWidget(self.conn_stack, 1)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setObjectName("primaryBtn")
        conn_l.addWidget(self.connect_btn)

        self.conn_lbl = QLabel("● Offline")
        self.conn_lbl.setStyleSheet("color: #f87171; font-weight: bold;")
        conn_l.addWidget(self.conn_lbl)

        self.switch_mode_btn = QPushButton("⇄ Mode Select")
        self.switch_mode_btn.setToolTip("Switch Olimex ESP32 between Wi-Fi and Bluetooth SPP mode and reboot")
        conn_l.addWidget(self.switch_mode_btn)

        self.snap_btn = QPushButton("📸 VGA SS")
        self.snap_btn.setToolTip("Capture exact live VGA framebuffer directly from ESP32")
        conn_l.addWidget(self.snap_btn)

        self.flash_btn = QPushButton("⚡ Flash ESP32 (USB)")
        self.flash_btn.setObjectName("flashBtn")
        conn_l.addWidget(self.flash_btn)

        root.addWidget(conn_box)

        # 2. Media Mode & Source Bar
        src_box = QGroupBox("Media Source && Stream Profile")
        src_l = QHBoxLayout(src_box)
        src_l.setSpacing(6)

        self.tab_video = QPushButton("🎬 Video File")
        self.tab_audio = QPushButton("🎵 Audio File")
        self.tab_desktop = QPushButton("🖥️ Live Desktop")
        for i, b in enumerate((self.tab_video, self.tab_audio, self.tab_desktop)):
            b.setObjectName("modeTabBtn")
            b.setCheckable(True)
            b.setChecked(i == 0)
            src_l.addWidget(b)

        self.src_stack = QStackedWidget()

        # Video options page
        vp = QWidget()
        vl = QHBoxLayout(vp)
        vl.setContentsMargins(6, 0, 0, 0)
        self.open_video_btn = QPushButton("📂 Open Video...")
        vl.addWidget(self.open_video_btn)
        self.video_file_lbl = QLabel("Drop or select video")
        self.video_file_lbl.setStyleSheet("color: #94a3b8;")
        vl.addWidget(self.video_file_lbl, 1)
        vl.addWidget(QLabel("Res:"))
        self.res_combo = QComboBox()
        self.res_combo.addItem("320×240 QVGA (Full Detail)", (320, 240))
        self.res_combo.addItem("160×120 → 320×240 (Smooth 2×)", (160, 120))
        vl.addWidget(self.res_combo)
        vl.addWidget(QLabel("Aspect:"))
        self.aspect_combo = QComboBox()
        self.aspect_combo.addItem("Fit (Letterbox)", "fit")
        self.aspect_combo.addItem("Crop 4:3", "crop")
        self.aspect_combo.addItem("Stretch", "stretch")
        vl.addWidget(self.aspect_combo)
        vl.addWidget(QLabel("FPS:"))
        self.fps_combo = QComboBox()
        for f in (8, 15, 20, 24, 30, 45, 60):
            self.fps_combo.addItem(f"{f}", float(f))
        self.fps_combo.setCurrentIndex(4)
        vl.addWidget(self.fps_combo)
        vl.addWidget(QLabel("Audio:"))
        self.audio_profile_combo = QComboBox()
        self.audio_profile_combo.addItem("PCM8 44.1 kHz", (44100, False))
        self.audio_profile_combo.addItem("PCM8 32 kHz (Exact)", (32000, False))
        self.audio_profile_combo.addItem("PCM8 22.05 kHz", (22050, False))
        self.audio_profile_combo.addItem("ADPCM 22.05 kHz (4:1)", (22050, True))
        self.audio_profile_combo.addItem("ADPCM 16 kHz (BT Best)", (16000, True))
        self.audio_profile_combo.setCurrentIndex(1)
        vl.addWidget(self.audio_profile_combo)
        self.src_stack.addWidget(vp)

        # Audio file options page
        ap = QWidget()
        al = QHBoxLayout(ap)
        al.setContentsMargins(6, 0, 0, 0)
        self.open_audio_btn = QPushButton("📂 Open Audio...")
        al.addWidget(self.open_audio_btn)
        self.audio_file_lbl = QLabel("MP3 / FLAC / WAV / OGG / AAC / M4A")
        self.audio_file_lbl.setStyleSheet("color: #94a3b8;")
        al.addWidget(self.audio_file_lbl, 1)
        al.addWidget(QLabel("Visualizer:"))
        self.viz_combo = QComboBox()
        for label, sid in VISUALIZER_STYLES:
            self.viz_combo.addItem(label, sid)
        al.addWidget(self.viz_combo)
        al.addWidget(QLabel("DAC Rate:"))
        self.audio_only_rate_combo = QComboBox()
        self.audio_only_rate_combo.addItem("44.1 kHz Hi-Fi PCM8", (44100, False))
        self.audio_only_rate_combo.addItem("32 kHz Exact PCM8", (32000, False))
        self.audio_only_rate_combo.addItem("22.05 kHz ADPCM (BT)", (22050, True))
        self.audio_only_rate_combo.addItem("16 kHz ADPCM (BT)", (16000, True))
        al.addWidget(self.audio_only_rate_combo)
        self.src_stack.addWidget(ap)

        # Desktop options page
        dp = QWidget()
        dl = QHBoxLayout(dp)
        dl.setContentsMargins(6, 0, 0, 0)
        dl.addWidget(QLabel("Monitor:"))
        self.mon_combo = QComboBox()
        dl.addWidget(self.mon_combo, 1)
        dl.addWidget(QLabel("Aspect:"))
        self.desk_aspect_combo = QComboBox()
        self.desk_aspect_combo.addItem("Fit", "fit")
        self.desk_aspect_combo.addItem("Crop 4:3", "crop")
        self.desk_aspect_combo.addItem("Stretch", "stretch")
        dl.addWidget(self.desk_aspect_combo)
        dl.addWidget(QLabel("FPS:"))
        self.desk_fps_combo = QComboBox()
        for f in (8, 10, 15, 20, 24, 30):
            self.desk_fps_combo.addItem(f"{f}", float(f))
        self.desk_fps_combo.setCurrentIndex(4)
        dl.addWidget(self.desk_fps_combo)
        self.sys_audio_chk = QCheckBox("🔊 Stream System Audio (WASAPI)")
        self.sys_audio_chk.setChecked(True)
        dl.addWidget(self.sys_audio_chk)
        self.src_stack.addWidget(dp)

        src_l.addWidget(self.src_stack, 1)
        root.addWidget(src_box)

        # 3. Dual Preview Panels
        prev_row = QHBoxLayout()
        left_box = QGroupBox("Source Media / Audio Visualizer (RGB24)")
        left_v = QVBoxLayout(left_box)
        self.orig_preview = QLabel("No Frame")
        self.orig_preview.setObjectName("previewLabel")
        self.orig_preview.setAlignment(Qt.AlignCenter)
        self.orig_preview.setMinimumSize(460, 320)
        left_v.addWidget(self.orig_preview)
        prev_row.addWidget(left_box)

        right_box = QGroupBox("Live Olimex VGA Output Preview (64-Color RGB222)")
        right_v = QVBoxLayout(right_box)
        self.dither_preview = QLabel("No Frame")
        self.dither_preview.setObjectName("previewLabel")
        self.dither_preview.setAlignment(Qt.AlignCenter)
        self.dither_preview.setMinimumSize(460, 320)
        right_v.addWidget(self.dither_preview)
        prev_row.addWidget(right_box)
        root.addLayout(prev_row, 1)

        # 4. Playback Controls
        ctrl_box = QGroupBox("Playback && Hardware Controls")
        ctrl_v = QVBoxLayout(ctrl_box)
        seek_row = QHBoxLayout()
        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setFixedWidth(92)
        seek_row.addWidget(self.time_lbl)
        self.seek_slider = QSlider(Qt.Horizontal)
        self.seek_slider.setRange(0, 1000)
        seek_row.addWidget(self.seek_slider, 1)
        ctrl_v.addLayout(seek_row)

        btn_row = QHBoxLayout()
        self.play_btn = QPushButton("▶ Play Stream")
        self.play_btn.setObjectName("playBtn")
        btn_row.addWidget(self.play_btn)
        self.pause_btn = QPushButton("⏸ Pause")
        self.pause_btn.setEnabled(False)
        btn_row.addWidget(self.pause_btn)
        self.stop_btn = QPushButton("⏹ Stop")
        self.stop_btn.setObjectName("stopBtn")
        self.stop_btn.setEnabled(False)
        btn_row.addWidget(self.stop_btn)

        btn_row.addSpacing(12)
        self.loop_chk = QCheckBox("Loop")
        self.loop_chk.setChecked(True)
        btn_row.addWidget(self.loop_chk)

        self.osd_chk = QCheckBox("VGA FPS OSD")
        self.osd_chk.setChecked(True)
        btn_row.addWidget(self.osd_chk)

        self.mute_chk = QCheckBox("Mute")
        btn_row.addWidget(self.mute_chk)

        btn_row.addSpacing(8)
        btn_row.addWidget(QLabel("🔊"))
        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 200)
        self.vol_slider.setValue(100)
        self.vol_slider.setFixedWidth(95)
        btn_row.addWidget(self.vol_slider)
        self.vol_lbl = QLabel("100%")
        self.vol_lbl.setFixedWidth(36)
        btn_row.addWidget(self.vol_lbl)

        self.vu_bar = QProgressBar()
        self.vu_bar.setRange(0, 100)
        self.vu_bar.setValue(0)
        self.vu_bar.setTextVisible(False)
        self.vu_bar.setFixedSize(48, 8)
        self.vu_bar.setToolTip("Live audio level sent to GPIO 25 DAC")
        btn_row.addWidget(self.vu_bar)

        self.buzzer_boost_btn = QPushButton("📢 Buzzer Boost")
        self.buzzer_boost_btn.setObjectName("buzzerBoostBtn")
        self.buzzer_boost_btn.setCheckable(True)
        self.buzzer_boost_btn.setChecked(False)
        self.buzzer_boost_btn.setToolTip(
            "Boost onboard PB1221P magnetic buzzer (320 Hz high-pass + 2.1 kHz presence EQ + AGC).\n"
            "Keep OFF when using 3.5 mm headphones for clean, unclipped audio!"
        )
        btn_row.addWidget(self.buzzer_boost_btn)

        btn_row.addSpacing(6)
        btn_row.addWidget(QLabel('Locate "FabGL Screen":'))
        self.vga_left_btn = QPushButton("◀")
        self.vga_left_btn.setFixedWidth(28)
        self.vga_left_btn.setStyleSheet("padding: 3px 2px;")
        self.vga_left_btn.setToolTip('Shift "FabGL Screen" left by 1 step (-2 px, saved automatically)')
        self.vga_left_btn.clicked.connect(lambda: self._adjust_screen_step(-1))
        self.vga_reset_btn = QPushButton(self._fmt_screen_step(self.screen_step))
        self.vga_reset_btn.setFixedWidth(36)
        self.vga_reset_btn.setStyleSheet("padding: 3px 2px;")
        self.vga_reset_btn.setToolTip(f'Current horizontal step (click to reset to default {self.DEFAULT_SCREEN_STEP})')
        self.vga_reset_btn.clicked.connect(lambda: self._adjust_screen_step(0, reset=True))
        self.vga_right_btn = QPushButton("▶")
        self.vga_right_btn.setFixedWidth(28)
        self.vga_right_btn.setStyleSheet("padding: 3px 2px;")
        self.vga_right_btn.setToolTip('Shift "FabGL Screen" right by 1 step (+2 px, saved automatically)')
        self.vga_right_btn.clicked.connect(lambda: self._adjust_screen_step(1))
        btn_row.addWidget(self.vga_left_btn)
        btn_row.addWidget(self.vga_reset_btn)
        btn_row.addWidget(self.vga_right_btn)

        btn_row.addStretch()
        self.active_badge = QLabel("320×240 • 30 FPS • Wi-Fi")
        self.active_badge.setObjectName("badgeInfo")
        btn_row.addWidget(self.active_badge)
        ctrl_v.addLayout(btn_row)
        root.addWidget(ctrl_box)

        # 5. Video & Audio DSP Control Center
        dsp_box = QGroupBox("GPU Video DSP (Linear Oklab + Fixed CAS) && Audio Dynamics DSP (EQ + Noise Shaping)")
        dsp_v = QVBoxLayout(dsp_box)
        dsp_top = QHBoxLayout()
        self.dsp_toggle_btn = QPushButton("✨ Auto-Optimal DSP: ACTIVE (Click to Customize)")
        self.dsp_toggle_btn.setObjectName("dspAutoBtn")
        dsp_top.addWidget(self.dsp_toggle_btn, 1)
        self.dsp_reset_btn = QPushButton("↺ Reset")
        self.dsp_reset_btn.setEnabled(False)
        dsp_top.addWidget(self.dsp_reset_btn)
        dsp_v.addLayout(dsp_top)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Dither:"))
        self.dither_combo = QComboBox()
        for name, _id in DITHER_MODES:
            self.dither_combo.addItem(name, _id)
        r1.addWidget(self.dither_combo, 2)
        r1.addWidget(QLabel("CAS Sharp:"))
        self.sharp_slider = QSlider(Qt.Horizontal)
        self.sharp_slider.setRange(0, 250)
        self.sharp_slider.setValue(115)
        r1.addWidget(self.sharp_slider, 1)
        r1.addWidget(QLabel("Dither Str:"))
        self.dstr_slider = QSlider(Qt.Horizontal)
        self.dstr_slider.setRange(0, 200)
        self.dstr_slider.setValue(100)
        r1.addWidget(self.dstr_slider, 1)
        self.crt_chk = QCheckBox("CRT Preview")
        r1.addWidget(self.crt_chk)
        dsp_v.addLayout(r1)

        r2 = QHBoxLayout()
        for lbl, attr, mn, mx, val in (
            ("Bright:", "bright_slider", -50, 50, 0),
            ("Contrast:", "contrast_slider", 50, 200, 106),
            ("Sat:", "sat_slider", 0, 220, 112),
            ("Gamma:", "gamma_slider", 60, 180, 100),
            ("Bass:", "bass_slider", -12, 12, 0),
            ("Mid:", "mid_slider", -12, 12, 0),
            ("Treble:", "treb_slider", -12, 12, 0),
        ):
            r2.addWidget(QLabel(lbl))
            sl = QSlider(Qt.Horizontal)
            sl.setRange(mn, mx)
            sl.setValue(val)
            setattr(self, attr, sl)
            r2.addWidget(sl, 1)
        self.ns_chk = QCheckBox("Noise Shaping")
        self.ns_chk.setChecked(True)
        r2.addWidget(self.ns_chk)
        dsp_v.addLayout(r2)
        root.addWidget(dsp_box)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready. Select Wi-Fi or Bluetooth, open media or desktop, and click Play.")
        self._apply_dsp_lock()

    def _connect_signals(self):
        self.btn_wifi.clicked.connect(lambda: self._set_transport_mode(MODE_WIFI))
        self.btn_bt.clicked.connect(lambda: self._set_transport_mode(MODE_BT))
        self.discover_btn.clicked.connect(self._discover_wifi)
        self.wifi_cfg_btn.clicked.connect(lambda: WiFiConfigDialog(self).exec())
        self.bt_refresh_btn.clicked.connect(self._refresh_bt_list)
        self.bt_preset_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.connect_btn.clicked.connect(self._toggle_connect)
        self.switch_mode_btn.clicked.connect(self._switch_board_mode)
        self.snap_btn.clicked.connect(self._capture_vga_ss)
        self.flash_btn.clicked.connect(lambda: FlashDialog(self).exec())

        self.tab_video.clicked.connect(lambda: self._set_media_mode(0))
        self.tab_audio.clicked.connect(lambda: self._set_media_mode(1))
        self.tab_desktop.clicked.connect(lambda: self._set_media_mode(2))

        self.open_video_btn.clicked.connect(lambda: self._open_file(False))
        self.open_audio_btn.clicked.connect(lambda: self._open_file(True))
        self.res_combo.currentIndexChanged.connect(self._on_res_changed)
        self.aspect_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.fps_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.audio_profile_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.viz_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.audio_only_rate_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.desk_aspect_combo.currentIndexChanged.connect(self._sync_profile_vars)
        self.desk_fps_combo.currentIndexChanged.connect(self._sync_profile_vars)

        self.play_btn.clicked.connect(self._play)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn.clicked.connect(lambda: self._stop(send_reset=True))
        self.seek_slider.sliderMoved.connect(self._seek)
        self.osd_chk.toggled.connect(self._on_osd_toggle)
        self.mute_chk.toggled.connect(self._sync_audio_vars)
        self.vol_slider.valueChanged.connect(self._sync_audio_vars)
        self.buzzer_boost_btn.toggled.connect(self._on_buzzer_boost_toggle)

        self.dsp_toggle_btn.clicked.connect(self._toggle_dsp_lock)
        self.dsp_reset_btn.clicked.connect(self._reset_dsp)
        for w in (
            self.dither_combo, self.sharp_slider, self.dstr_slider, self.crt_chk,
            self.bright_slider, self.contrast_slider, self.sat_slider, self.gamma_slider,
        ):
            if hasattr(w, "valueChanged"):
                w.valueChanged.connect(self._sync_dsp_vars)
            elif hasattr(w, "currentIndexChanged"):
                w.currentIndexChanged.connect(self._sync_dsp_vars)
            else:
                w.toggled.connect(self._sync_dsp_vars)
        for w in (self.bass_slider, self.mid_slider, self.treb_slider):
            w.valueChanged.connect(self._sync_audio_vars)
        self.ns_chk.toggled.connect(self._sync_audio_vars)

        self.frame_ready.connect(self._render_previews)
        self.conn_changed.connect(self._on_conn_changed)
        self.media_ended.connect(self._on_media_ended)
        self.status_msg.connect(self.status_bar.showMessage)

    # ------------------------------------------------------------------ Drag & Drop
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        urls = event.mimeData().urls()
        if not urls:
            return
        path = urls[0].toLocalFile()
        if os.path.isfile(path):
            ext = os.path.splitext(path)[1].lower()
            if ext in (".mp3", ".flac", ".wav", ".ogg", ".aac", ".m4a", ".opus"):
                self._set_media_mode(1)
            else:
                self._set_media_mode(0)
            self._load_media(path)

    # ------------------------------------------------------------------ Mode & Profile
    def _set_transport_mode(self, mode: int):
        self.transport_mode = mode
        self.btn_wifi.setChecked(mode == MODE_WIFI)
        self.btn_bt.setChecked(mode == MODE_BT)
        self.conn_stack.setCurrentIndex(0 if mode == MODE_WIFI else 1)
        if mode == MODE_BT:
            # Audio-first BT defaults: 8 FPS + ADPCM 16 kHz for freeze-free playback
            self.fps_combo.setCurrentIndex(0)
            self.audio_profile_combo.setCurrentIndex(4)
            self.audio_only_rate_combo.setCurrentIndex(3)
            self.desk_fps_combo.setCurrentIndex(0)
            self.res_combo.setCurrentIndex(0)
            self._refresh_bt_list()
        else:
            self.fps_combo.setCurrentIndex(4)
            self.audio_profile_combo.setCurrentIndex(1)
            self.audio_only_rate_combo.setCurrentIndex(0)
            self.desk_fps_combo.setCurrentIndex(5)
        tname = "Bluetooth Classic SPP" if mode == MODE_BT else "Wi-Fi 2.4 GHz"
        self.switch_mode_btn.setToolTip(f"Switch Olimex ESP32 board to {tname} mode and reboot")
        self._sync_profile_vars()

    def _set_media_mode(self, mode: int):
        self.media_mode = mode
        for i, b in enumerate((self.tab_video, self.tab_audio, self.tab_desktop)):
            b.setChecked(i == mode)
        self.src_stack.setCurrentIndex(mode)
        self.seek_slider.setEnabled(mode != 2)
        self.loop_chk.setEnabled(mode != 2)
        self._sync_profile_vars()

    def _on_res_changed(self):
        self._sync_profile_vars()
        if self.transport.is_connected:
            self.transport.set_resolution(self.res_w, self.res_h)

    def _sync_profile_vars(self):
        rw, rh = self.res_combo.currentData()
        self.wifi_half_res = (rw == 160 and rh == 120)
        self.res_w, self.res_h = 320, 240
        self.bt_half_res = bool(self.bt_preset_combo.currentData())
        self.viz_style = int(self.viz_combo.currentData() or 0)
        if self.media_mode == 0:
            self.aspect_mode = self.aspect_combo.currentData()
            self.target_fps = float(self.fps_combo.currentData())
            self.audio_rate, self.use_adpcm = self.audio_profile_combo.currentData()
        elif self.media_mode == 1:
            self.target_fps = 5.0 if self.transport_mode == MODE_BT else 20.0
            self.audio_rate, self.use_adpcm = self.audio_only_rate_combo.currentData()
        else:
            self.aspect_mode = self.desk_aspect_combo.currentData()
            self.target_fps = float(self.desk_fps_combo.currentData())
            self.audio_rate = 16000 if self.transport_mode == MODE_BT else 22050
            self.use_adpcm = (self.transport_mode == MODE_BT)

        tname = "BT SPP" if self.transport_mode == MODE_BT else "Wi-Fi"
        use_half = (self.transport_mode == MODE_BT and self.bt_half_res) or self.wifi_half_res
        res_txt = f"{self.res_w // 2}×{self.res_h // 2}→{self.res_w}×{self.res_h}" if use_half else f"{self.res_w}×{self.res_h}"
        self.active_badge.setText(f"{res_txt} • {int(self.target_fps)} FPS • {tname}")

    def _sync_audio_vars(self):
        v = self.vol_slider.value()
        self.volume = v / 100.0
        self.vol_lbl.setText(f"{v}%")
        self.audio_mute = self.mute_chk.isChecked()
        if hasattr(self, "buzzer_boost_btn"):
            self.buzzer_boost = self.buzzer_boost_btn.isChecked()
        self.bass_db = float(self.bass_slider.value())
        self.mid_db = float(self.mid_slider.value())
        self.treble_db = float(self.treb_slider.value())
        self.noise_shaping = self.ns_chk.isChecked()

    def _on_buzzer_boost_toggle(self, enabled: bool):
        self.buzzer_boost = bool(enabled)
        if enabled:
            self.status_bar.showMessage("Buzzer Boost ON: PB1221P 2.1 kHz EQ + AGC active (turn OFF for 3.5 mm headphones).")
        else:
            self.status_bar.showMessage("Buzzer Boost OFF: Clean linear audio mode (safe for 3.5 mm headphones).")

    def _sync_dsp_vars(self):
        self.dsp_params = {
            "dither_mode": int(self.dither_combo.currentData() or 0),
            "sharpness": self.sharp_slider.value() / 100.0,
            "dither_strength": self.dstr_slider.value() / 100.0,
            "brightness": self.bright_slider.value() / 100.0,
            "contrast": self.contrast_slider.value() / 100.0,
            "saturation": self.sat_slider.value() / 100.0,
            "gamma": self.gamma_slider.value() / 100.0,
            "crt_glow": 1 if self.crt_chk.isChecked() else 0,
        }

    def _toggle_dsp_lock(self):
        self.custom_dsp = not self.custom_dsp
        self._apply_dsp_lock()

    def _apply_dsp_lock(self):
        enabled = self.custom_dsp
        if enabled:
            self.dsp_toggle_btn.setText("⚙️ Manual Custom DSP: UNLOCKED (Click for Auto-Optimal)")
            self.dsp_toggle_btn.setObjectName("dspManualBtn")
        else:
            self.dsp_toggle_btn.setText("✨ Auto-Optimal DSP: ACTIVE (Click to Customize)")
            self.dsp_toggle_btn.setObjectName("dspAutoBtn")
            self._reset_dsp()
        self.dsp_toggle_btn.style().unpolish(self.dsp_toggle_btn)
        self.dsp_toggle_btn.style().polish(self.dsp_toggle_btn)
        self.dsp_reset_btn.setEnabled(enabled)
        for w in (
            self.dither_combo, self.sharp_slider, self.dstr_slider, self.crt_chk,
            self.bright_slider, self.contrast_slider, self.sat_slider, self.gamma_slider,
            self.bass_slider, self.mid_slider, self.treb_slider, self.ns_chk,
        ):
            w.setEnabled(enabled)
        self._sync_dsp_vars()
        self._sync_audio_vars()

    def _reset_dsp(self):
        self.dither_combo.setCurrentIndex(0)
        self.sharp_slider.setValue(115)
        self.dstr_slider.setValue(100)
        self.bright_slider.setValue(0)
        self.contrast_slider.setValue(106)
        self.sat_slider.setValue(112)
        self.gamma_slider.setValue(100)
        self.crt_chk.setChecked(False)
        self.bass_slider.setValue(0)
        self.mid_slider.setValue(0)
        self.treb_slider.setValue(0)
        self.ns_chk.setChecked(True)

    # ------------------------------------------------------------------ Discovery & Connection
    def _discover_wifi(self):
        self.status_bar.showMessage("Scanning LAN (UDP :5556) & USB Serial for Olimex ESP32...")
        QApplication.processEvents()
        found = discover_wifi_devices(timeout=1.2)
        if found:
            dev = found[0]
            self.ip_edit.setText(dev.get("ip", "192.168.1.7"))
            self.status_bar.showMessage(f"Found {dev.get('name')} @ {dev.get('ip')} ({dev.get('w')}×{dev.get('h')})")
            return
        # Fallback: query USB serial INFO
        for p in list_serial_ports():
            if p["is_esp_usb"]:
                info = SerialDeviceHelper(p["device"]).get_info()
                if info and info.get("ip"):
                    self.ip_edit.setText(info["ip"])
                    self.status_bar.showMessage(f"Found via {p['device']}: IP {info['ip']} (mode={info.get('mode')})")
                    return
                elif info:
                    self.status_bar.showMessage(f"Board on {p['device']} is in {info.get('mode')} mode (no IP).")
                    return
        self.status_bar.showMessage("No ESP32 device found automatically. Enter IP or configure Wi-Fi via USB.")

    def _refresh_bt_list(self):
        self.bt_combo.clear()
        for t in list_bt_targets():
            self.bt_combo.addItem(t["label"], t)
        if self.bt_combo.count() == 0:
            self.bt_combo.addItem("No Bluetooth devices found", None)

    def _refresh_monitors(self):
        self.mon_combo.clear()
        for m in ScreenCaptureSource.list_monitors():
            self.mon_combo.addItem(m["label"], m["index"])
        if self.mon_combo.count() > 1:
            self.mon_combo.setCurrentIndex(1)

    def _toggle_connect(self):
        if self.transport.is_connected:
            self.transport.disconnect()
            self._on_conn_changed(False, "Disconnected")
            return
        if self.transport_mode == MODE_WIFI:
            ip = self.ip_edit.text().strip()
            port = int(self.port_edit.text().strip() or TCP_STREAM_PORT)
            self.status_bar.showMessage(f"Connecting Wi-Fi TCP {ip}:{port}...")
            QApplication.processEvents()
            ok = self.transport.connect_wifi(ip, port)
            self._on_conn_changed(ok, f"Connected Wi-Fi {ip}:{port}" if ok else f"Wi-Fi connect failed: {ip}:{port}")
        else:
            item = self.bt_combo.currentData()
            if not item:
                QMessageBox.warning(self, "No BT Device", "Select a paired Bluetooth device or virtual COM port.")
                return
            self.status_bar.showMessage(f"Connecting {item['label']}...")
            QApplication.processEvents()
            if item["kind"] == "rfcomm":
                ok, msg = self.transport.connect_bluetooth_rfcomm(item["target"])
            else:
                ok, msg = self.transport.connect_bluetooth_com(item["target"])
            self._on_conn_changed(ok, msg)

    @Slot(bool, str)
    def _on_conn_changed(self, connected: bool, msg: str):
        if connected:
            self.conn_lbl.setText(f"● {self.transport.endpoint_label}")
            self.conn_lbl.setStyleSheet("color: #34d399; font-weight: bold;")
            self.connect_btn.setText("Disconnect")
            self.transport.set_osd(self.osd_enabled)
            self.transport.set_screen_offset(self.screen_step * 2, 0)
        else:
            self.conn_lbl.setText("● Offline")
            self.conn_lbl.setStyleSheet("color: #f87171; font-weight: bold;")
            self.connect_btn.setText("Connect")
            # Cleanly reset playback state if connection dropped mid-stream!
            if self.is_playing:
                self._stop(send_reset=False)
        self.status_bar.showMessage(msg)

    @staticmethod
    def _fmt_screen_step(step: int) -> str:
        return f"{step:+d}" if step != 0 else "0"

    def _adjust_screen_step(self, delta: int, reset: bool = False):
        new_step = self.DEFAULT_SCREEN_STEP if reset else max(-16, min(8, self.screen_step + delta))
        self.screen_step = new_step
        self._settings.setValue("vga/screen_step", self.screen_step)
        self.vga_reset_btn.setText(self._fmt_screen_step(self.screen_step))
        px = self.screen_step * 2
        if self.transport.is_connected:
            self.transport.set_screen_offset(px, 0)
            self.status_bar.showMessage(
                f'Locate "FabGL Screen": {self._fmt_screen_step(self.screen_step)} ({px:+d} px, saved)'
            )
        else:
            self.status_bar.showMessage(
                f'Locate "FabGL Screen": {self._fmt_screen_step(self.screen_step)} ({px:+d} px, saved — applies on connect)'
            )

    def _switch_board_mode(self):
        target_mode = self.transport_mode
        name = "Bluetooth Classic SPP" if target_mode == MODE_BT else "Wi-Fi 2.4 GHz"

        # Detect current board mode via active link or USB serial INFO
        current_mode: Optional[int] = None
        usb_port: Optional[str] = None
        if self.transport.is_connected:
            current_mode = self.transport.mode
        for p in list_serial_ports():
            if p["is_esp_usb"]:
                usb_port = p["device"]
                if current_mode is None:
                    info = SerialDeviceHelper(usb_port).get_info()
                    if info and info.get("mode"):
                        current_mode = MODE_BT if info["mode"] == "bt" else MODE_WIFI
                break

        if current_mode is not None and current_mode == target_mode:
            msg = (
                f"Olimex ESP32 is already in {name} mode.\n\n"
                f"Select the other mode on the left toggle (Wi-Fi / Bluetooth) to switch, "
                f"or click Yes to reboot into {name} anyway."
            )
            if QMessageBox.question(self, "Mode Select", msg) != QMessageBox.Yes:
                return
        else:
            if QMessageBox.question(
                self, "Mode Select", f"Apply selected mode ({name}) to Olimex ESP32 board and reboot?"
            ) != QMessageBox.Yes:
                return

        if self.transport.is_connected:
            if self.is_playing:
                self._stop(send_reset=False)
            self.transport.set_board_mode(target_mode)
            self.transport.disconnect()
            self._on_conn_changed(False, f"Rebooting board into {name} mode...")
            return
        if usb_port:
            if SerialDeviceHelper(usb_port).set_mode(target_mode):
                self.status_bar.showMessage(f"Sent mode switch via {usb_port} -> rebooting into {name} mode.")
                return
        QMessageBox.warning(self, "No Device", "Connect over Wi-Fi/BT or plug in USB to switch board mode.")

    def _on_osd_toggle(self, enabled: bool):
        self.osd_enabled = enabled
        if self.transport.is_connected:
            self.transport.set_osd(enabled)

    def _capture_vga_ss(self):
        cap = None
        if self.transport.is_connected:
            cap = self.transport.capture_framebuffer(timeout=4.0)
        if cap is None:
            for p in list_serial_ports():
                if p["is_esp_usb"]:
                    cap = SerialDeviceHelper(p["device"]).capture_snapshot(timeout=6.0)
                    break
        if cap is None:
            QMessageBox.warning(self, "Capture Failed", "Connect to ESP32 over Wi-Fi/BT or USB to capture VGA framebuffer.")
            return
        w, h, raw = cap
        rgb = decode_rgb222_to_rgb24(raw, w, h)
        from PIL import Image
        save_path, _ = QFileDialog.getSaveFileName(
            self, "Save VGA Framebuffer Screenshot", f"vga_capture_{w}x{h}.png", "PNG Image (*.png)"
        )
        if save_path:
            # Save crisp 2x nearest-neighbor scaled PNG
            Image.fromarray(rgb).resize((w * 2, h * 2), Image.Resampling.NEAREST).save(save_path)
            self.status_bar.showMessage(f"Saved authentic ESP32 VGA capture ({w}×{h}) -> {save_path}")

    # ------------------------------------------------------------------ Media Open & Playback
    def _open_file(self, audio_only: bool):
        filt = (
            "Audio Files (*.mp3 *.flac *.wav *.ogg *.aac *.m4a *.opus);;All Files (*.*)"
            if audio_only else
            "Media Files (*.mp4 *.mkv *.avi *.mov *.webm *.mpg *.ts *.mp3 *.flac *.wav);;All Files (*.*)"
        )
        path, _ = QFileDialog.getOpenFileName(self, "Select Media File", "", filt)
        if path:
            self._load_media(path)

    def _load_media(self, path: str):
        info = self.media.open_media(path)
        self.media_duration = info.get("duration", 0.0)
        self.current_pos = 0.0
        self.seek_slider.setValue(0)
        self.time_lbl.setText(f"00:00 / {self._fmt_time(self.media_duration)}")
        name = os.path.basename(path)
        if self.media_mode == 1 or not info.get("has_video", False):
            title = info.get("title") or os.path.splitext(name)[0]
            artist = info.get("artist") or info.get("audio_codec", "").upper()
            self.audio_file_lbl.setText(f"{title} — {artist}"[:42])
        self.video_file_lbl.setText(name[:32])
        self.status_bar.showMessage(
            f"Loaded: {name} | {info.get('width')}×{info.get('height')} {info.get('video_codec')} "
            f"@ {info.get('fps', 0):.1f}fps | Audio: {info.get('audio_codec')} {info.get('sample_rate')}Hz"
        )

    @staticmethod
    def _fmt_time(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60:02d}:{s % 60:02d}"

    def _play(self):
        if self.is_playing:
            if self.is_paused:
                self._toggle_pause()
            return
        if self._cleanup_thread and self._cleanup_thread.is_alive():
            self._cleanup_thread.join(timeout=0.5)
        self._sync_profile_vars()
        self._sync_audio_vars()
        self._sync_dsp_vars()

        if self.media_mode != 2 and not self.media.current_file:
            self._open_file(self.media_mode == 1)
            if not self.media.current_file:
                return

        if not self.transport.is_connected:
            self._toggle_connect()

        if self.transport.is_connected:
            self.transport.set_resolution(self.res_w, self.res_h)
            self.transport.set_osd(self.osd_enabled)

        self.is_playing = True
        self.is_paused = False
        self._stop_ev.clear()
        self._pause_ev.set()
        self.play_btn.setEnabled(False)
        self.pause_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)
        self._worker = threading.Thread(target=self._stream_worker, daemon=True)
        self._worker.start()

    def _toggle_pause(self):
        if not self.is_playing:
            return
        if self.is_paused:
            self.is_paused = False
            self._pause_ev.set()
            self.pause_btn.setText("⏸ Pause")
        else:
            self.is_paused = True
            self._pause_ev.clear()
            self.pause_btn.setText("▶ Resume")

    def _stop(self, send_reset: bool = True):
        # Immediately update UI and signal workers to halt (zero Qt main-thread freeze!)
        self.is_playing = False
        self.is_paused = False
        self._stop_ev.set()
        self._pause_ev.set()
        self.audio_level_pct = 0
        self.vu_bar.setValue(0)
        self.play_btn.setEnabled(True)
        self.pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.pause_btn.setText("⏸ Pause")

        old_pump = self._audio_pump
        old_worker = self._worker
        self._audio_pump = None
        self._worker = None

        # Immediately kill pipes / audio capture to unblock any waiting reads
        self.media.close()
        self.screen_cap.stop_audio()

        def _finish_cleanup():
            if old_pump and old_pump.is_alive():
                old_pump.join(timeout=0.8)
            if old_worker and old_worker.is_alive():
                old_worker.join(timeout=1.0)
            if send_reset and self.transport.is_connected and not self.is_playing:
                self.transport.send_reset()

        self._cleanup_thread = threading.Thread(target=_finish_cleanup, daemon=True)
        self._cleanup_thread.start()

    def _seek(self, val: int):
        if self.media_duration > 0:
            self._seek_time = (val / 1000.0) * self.media_duration
            self.current_pos = self._seek_time
            self._seek_req = True

    def _on_media_ended(self):
        if self.loop_chk.isChecked() and self.media_mode != 2 and self.is_playing:
            self.current_pos = 0.0
            self._seek_time = 0.0
            self._seek_req = True
        else:
            self._stop()

    # ------------------------------------------------------------------ Streaming Loops
    def _stream_worker(self):
        gpu_dsp = GPUDspEngine(self.res_w, self.res_h)
        audio_dsp = AudioDspEngine(self.audio_rate)
        viz = AudioVisualizer(self.res_w, self.res_h)
        try:
            if self.media_mode == 2:
                self._loop_desktop(gpu_dsp, audio_dsp)
            elif self.media_mode == 1:
                self._loop_audio(gpu_dsp, audio_dsp, viz)
            else:
                self._loop_video(gpu_dsp, audio_dsp)
        finally:
            gpu_dsp.release()
            self.screen_cap.stop_audio()

    def _encode_video(self, packed_u8, prev_u8, prev_half, frame_idx: int, already_half: bool = False):
        w, h = self.res_w, self.res_h
        is_key = (frame_idx % 45 == 0)
        use_half = (self.transport_mode == MODE_BT and self.bt_half_res) or (self.wifi_half_res and already_half)
        if use_half:
            pkt, codec, new_half = encode_half_res_delta(
                packed_u8, prev_half, w, h, force_keyframe=is_key, already_half=already_half
            )
            return pkt, codec, packed_u8, new_half
        pkt, codec = encode_delta_or_full(packed_u8, prev_u8, w, h, tile_size=16, force_keyframe=is_key)
        return pkt, codec, packed_u8, prev_half

    def _emit_preview(self, raw_rgb: bytes, preview_rgb: np.ndarray, w: int, h: int):
        orig_img = QImage(raw_rgb, w, h, w * 3, QImage.Format.Format_RGB888).copy()
        p_bytes = np.ascontiguousarray(preview_rgb).tobytes()
        dith_img = QImage(p_bytes, w, h, w * 3, QImage.Format.Format_RGB888).copy()
        self.frame_ready.emit(orig_img, dith_img)

    def _audio_pump_loop(self, is_desktop: bool, sr: int, adpcm: bool, is_audio_only: bool = False):
        """
        Dedicated wall-clock UDP audio pump decoupled from video FPS.
        - Uses strict non-zero-padded reads so syllables never get silence-punched or repeated.
        - Starts the pacing clock strictly AFTER prefill finishes (prevents startup burst overflow).
        - Uses 25 ms unfragmented UDP packets in Wi-Fi mode (20 ms in BT mode).
        """
        audio_dsp = AudioDspEngine(sr)
        is_bt = (self.transport_mode == MODE_BT)
        chunk_s = 0.040 if is_bt else 0.025
        chunk_samples = max(256, int(round(sr * chunk_s)))
        prefill_chunks = 12 if is_bt else 12  # ~480 ms in BT (64 KB PSRAM FIFO), ~300 ms in Wi-Fi (32 KB SRAM ring)

        # 1. Strict startup prefill (skip None reads cleanly while decoder/WASAPI spins up)
        filled = 0
        prefill_deadline = time.perf_counter() + 2.0
        while filled < prefill_chunks and not self._stop_ev.is_set() and time.perf_counter() < prefill_deadline:
            if not self._pause_ev.is_set():
                time.sleep(0.01)
                continue
            if is_desktop:
                f32 = self.screen_cap.read_audio_samples(chunk_samples, strict=True)
                eof = False
            else:
                f32, eof = self.media.read_audio_samples(chunk_samples, wait_ms=20.0, strict=True)
            if f32 is None:
                if is_audio_only and eof:
                    self.media_ended.emit()
                    return
                time.sleep(0.005)
                continue
            audio_dsp.set_params(
                sr, self.volume, self.audio_mute, self.noise_shaping,
                self.bass_db, self.mid_db, self.treble_db,
                buzzer_boost=self.buzzer_boost,
            )
            pcm_u8, pcm_i16, proc = audio_dsp.process_float32(f32)
            self._latest_viz_audio = proc
            self.audio_level_pct = int(min(100, np.sqrt(np.mean(proc * proc)) * 220.0)) if proc.size else 0
            apkt = pack_audio_adpcm_packet(pcm_i16, sr) if adpcm else pack_audio_pcm8_packet(pcm_u8, sr)
            if self.transport.is_connected:
                self.transport.send_audio(apkt)
            filled += 1
            if is_audio_only and eof:
                self.media_ended.emit()
                return

        # 2. Anchor pacing clock STRICTLY AFTER prefill completes (zero burst debt!)
        t0 = time.perf_counter()
        sent_samples = 0

        while not self._stop_ev.is_set():
            self._pause_ev.wait()
            if self._stop_ev.is_set():
                break
            if self._audio_reset_ev.is_set():
                self._audio_reset_ev.clear()
                audio_dsp.reset_state()
                t0 = time.perf_counter()
                sent_samples = 0
                continue

            # Closed-loop telemetry regulation keeps ring buffer rock-steady without bursts
            if self.transport.is_connected:
                fill = self.transport.telemetry.audio_fill_pct
                high_mark = 68 if is_bt else 65
                if fill > high_mark:
                    time.sleep(0.015)
                    t0 += 0.015
                    continue
                if is_bt and (time.perf_counter() - t0) > 1.0 and 0 <= fill < 25:
                    t0 -= 0.010
                elif not is_bt and (time.perf_counter() - t0) > 1.0 and 0 <= fill < 20:
                    t0 -= 0.008

            elapsed = time.perf_counter() - t0
            target_samples = int(round(elapsed * sr))
            need = target_samples - sent_samples
            if need < chunk_samples:
                time.sleep(0.005)
                continue
            if need > chunk_samples * 3:
                # Re-anchor cleanly after pause/stall instead of bursting 4x real-time!
                t0 = time.perf_counter()
                sent_samples = 0

            if is_desktop:
                f32 = self.screen_cap.read_audio_samples(chunk_samples, strict=True)
                eof = False
            else:
                f32, eof = self.media.read_audio_samples(chunk_samples, wait_ms=20.0, strict=True)
            if f32 is None:
                if is_audio_only and eof:
                    self.media_ended.emit()
                    time.sleep(0.15)
                    if self._stop_ev.is_set():
                        break
                    continue
                time.sleep(0.004)
                continue
            if is_audio_only and eof:
                self.media_ended.emit()
                time.sleep(0.15)
                if self._stop_ev.is_set():
                    break
                continue
            audio_dsp.set_params(
                sr, self.volume, self.audio_mute, self.noise_shaping,
                self.bass_db, self.mid_db, self.treble_db,
                buzzer_boost=self.buzzer_boost,
            )
            pcm_u8, pcm_i16, proc = audio_dsp.process_float32(f32)
            self._latest_viz_audio = proc
            self.audio_level_pct = int(min(100, np.sqrt(np.mean(proc * proc)) * 220.0)) if proc.size else 0
            apkt = pack_audio_adpcm_packet(pcm_i16, sr) if adpcm else pack_audio_pcm8_packet(pcm_u8, sr)
            if self.transport.is_connected:
                self.transport.send_audio(apkt)
            sent_samples += chunk_samples
            time.sleep(0.004)

    def _loop_video(self, gpu_dsp: GPUDspEngine, audio_dsp: AudioDspEngine):
        w, h = self.res_w, self.res_h
        fps = self.target_fps
        sr = self.audio_rate
        adpcm = self.use_adpcm

        half_mode = (self.transport_mode == MODE_BT and self.bt_half_res) or self.wifi_half_res
        dw, dh = (w // 2, h // 2) if half_mode else (w, h)
        self.media.start_pipeline(
            start_time=self.current_pos, target_fps=fps, audio_sample_rate=sr,
            scale_w=dw, scale_h=dh, aspect_mode=self.aspect_mode, audio_only=False,
        )
        # Start decoupled real-time audio pump so GPIO 25 DAC never starves!
        has_audio = self.media.media_info.get("has_audio", False)
        is_bt = (self.transport_mode == MODE_BT)
        if has_audio:
            self._audio_reset_ev.clear()
            self._audio_pump = threading.Thread(
                target=self._audio_pump_loop, args=(False, sr, adpcm), daemon=True
            )
            self._audio_pump.start()
            if is_bt:
                # Let 480 ms ADPCM prefill hit the Receiver BEFORE the first keyframe!
                time.sleep(0.28)

        frame_bytes = dw * dh * 3
        frame_dt = 1.0 / fps
        loop_t0 = time.perf_counter()
        next_t = loop_t0
        prev_u8 = None
        prev_half = None
        fidx = 0

        while not self._stop_ev.is_set():
            self._pause_ev.wait()
            if self._stop_ev.is_set():
                break
            if self._seek_req:
                self._seek_req = False
                self.current_pos = self._seek_time
                self.media.start_pipeline(
                    start_time=self._seek_time, target_fps=fps, audio_sample_rate=sr,
                    scale_w=dw, scale_h=dh, aspect_mode=self.aspect_mode, audio_only=False,
                )
                self._audio_reset_ev.set()
                prev_u8 = None
                prev_half = None
                next_t = time.perf_counter()
                continue

            raw_rgb = self.media.read_video_frame(frame_bytes)
            if raw_rgb is None:
                self.media_ended.emit()
                break

            # BT audio-first gate: never starve the 16 kHz ADPCM stream for a video frame!
            if is_bt and has_audio and self.transport.is_connected and (time.perf_counter() - loop_t0) > 0.5:
                if self.transport.telemetry.audio_fill_pct < 28:
                    time.sleep(0.04)
                    self.current_pos += frame_dt
                    next_t = time.perf_counter() + frame_dt
                    continue

            gpu_dsp.resize(dw, dh)
            gpu_dsp.set_dsp_params(**self.dsp_params)
            packed_u8, preview_rgb = gpu_dsp.process_frame(raw_rgb, dw, dh)
            v_pkt, codec, prev_u8, prev_half = self._encode_video(packed_u8, prev_u8, prev_half, fidx, already_half=half_mode)
            fidx += 1

            if self.transport.is_connected:
                self.transport.send_media_frame(v_pkt, None, raw_video_bytes=w * h, codec_name=codec)
                if is_bt:
                    time.sleep(0.015)  # Yield _tx_lock so audio pump sends immediately

            self._emit_preview(raw_rgb, preview_rgb, dw, dh)
            self.current_pos += frame_dt
            next_t += frame_dt
            sleep_s = next_t - time.perf_counter()
            if sleep_s > 0:
                time.sleep(sleep_s)
            else:
                next_t = time.perf_counter()

    def _loop_audio(self, gpu_dsp: GPUDspEngine, audio_dsp: AudioDspEngine, viz: AudioVisualizer):
        w, h = self.res_w, self.res_h
        is_bt = (self.transport_mode == MODE_BT)
        half_mode = is_bt and self.bt_half_res
        vw, vh = (w // 2, h // 2) if half_mode else (w, h)
        fps = self.target_fps
        sr = self.audio_rate
        adpcm = self.use_adpcm
        info = self.media.media_info
        badge = f"{sr/1000:.1f}k {'ADPCM' if adpcm else 'NS-PCM8'}"
        title = info.get("title") or os.path.splitext(os.path.basename(self.media.current_file or ""))[0]
        artist = info.get("artist") or "FabGL Audio Studio"
        viz.resize(w, h)
        viz.set_metadata(title, artist, badge, self.media.cover_art)

        self.media.start_pipeline(
            start_time=self.current_pos, target_fps=fps, audio_sample_rate=sr, audio_only=True
        )
        self._latest_viz_audio = np.zeros(256, dtype=np.float32)
        self._audio_reset_ev.clear()
        self._audio_pump = threading.Thread(
            target=self._audio_pump_loop, args=(False, sr, adpcm, True), daemon=True
        )
        self._audio_pump.start()
        if is_bt:
            time.sleep(0.28)

        frame_dt = 1.0 / fps
        loop_t0 = time.perf_counter()
        next_t = loop_t0
        prev_u8 = None
        prev_half = None
        fidx = 0

        while not self._stop_ev.is_set():
            self._pause_ev.wait()
            if self._stop_ev.is_set():
                break
            if self._seek_req:
                self._seek_req = False
                self.current_pos = self._seek_time
                self.media.start_pipeline(
                    start_time=self._seek_time, target_fps=fps, audio_sample_rate=sr, audio_only=True
                )
                self._audio_reset_ev.set()
                next_t = time.perf_counter()
                continue

            if is_bt and self.transport.is_connected and (time.perf_counter() - loop_t0) > 0.5:
                if self.transport.telemetry.audio_fill_pct < 28:
                    time.sleep(0.04)
                    self.current_pos += frame_dt
                    next_t = time.perf_counter() + frame_dt
                    continue

            proc_f32 = self._latest_viz_audio
            viz.style = self.viz_style
            raw_rgb_full = viz.render(proc_f32, sr, self.current_pos, self.media_duration)
            if half_mode:
                from PIL import Image
                raw_rgb = Image.frombytes("RGB", (w, h), raw_rgb_full).resize((vw, vh), Image.Resampling.BILINEAR).tobytes()
            else:
                raw_rgb = raw_rgb_full
            gpu_dsp.resize(vw, vh)
            gpu_dsp.set_dsp_params(**self.dsp_params)
            packed_u8, preview_rgb = gpu_dsp.process_frame(raw_rgb, vw, vh)
            v_pkt, codec, prev_u8, prev_half = self._encode_video(packed_u8, prev_u8, prev_half, fidx, already_half=half_mode)
            fidx += 1

            if self.transport.is_connected:
                self.transport.send_media_frame(v_pkt, None, raw_video_bytes=w * h, codec_name=codec)
                if is_bt:
                    time.sleep(0.015)

            self._emit_preview(raw_rgb, preview_rgb, vw, vh)
            self.current_pos += frame_dt
            next_t += frame_dt
            sleep_s = next_t - time.perf_counter()
            if sleep_s > 0:
                time.sleep(sleep_s)
            else:
                next_t = time.perf_counter()

    def _loop_desktop(self, gpu_dsp: GPUDspEngine, audio_dsp: AudioDspEngine):
        import mss
        w, h = self.res_w, self.res_h
        is_bt = (self.transport_mode == MODE_BT)
        half_mode = is_bt and self.bt_half_res
        dw, dh = (w // 2, h // 2) if half_mode else (w, h)
        fps = self.target_fps
        sr = self.audio_rate
        adpcm = self.use_adpcm
        has_audio = self.sys_audio_chk.isChecked()
        self.screen_cap.monitor_idx = int(self.mon_combo.currentData() or 1)
        if has_audio:
            self.screen_cap.start_audio(sr)
            self._audio_reset_ev.clear()
            self._audio_pump = threading.Thread(
                target=self._audio_pump_loop, args=(True, sr, adpcm), daemon=True
            )
            self._audio_pump.start()
            if is_bt:
                time.sleep(0.28)

        frame_dt = 1.0 / fps
        loop_t0 = time.perf_counter()
        next_t = loop_t0
        prev_u8 = None
        prev_half = None
        fidx = 0

        # Own mss.mss() strictly inside this worker thread so restarts never crash GDI!
        with mss.mss() as sct:
            while not self._stop_ev.is_set():
                self._pause_ev.wait()
                if self._stop_ev.is_set():
                    break

                if is_bt and has_audio and self.transport.is_connected and (time.perf_counter() - loop_t0) > 0.5:
                    if self.transport.telemetry.audio_fill_pct < 28:
                        time.sleep(0.04)
                        next_t = time.perf_counter() + frame_dt
                        continue

                raw_rgb, cw, ch = self.screen_cap.capture_with_sct(sct, dw, dh, self.aspect_mode)
                if raw_rgb:
                    gpu_dsp.resize(dw, dh)
                    gpu_dsp.set_dsp_params(**self.dsp_params)
                    packed_u8, preview_rgb = gpu_dsp.process_frame(raw_rgb, cw, ch)
                    v_pkt, codec, prev_u8, prev_half = self._encode_video(packed_u8, prev_u8, prev_half, fidx, already_half=half_mode)
                    fidx += 1
                    if self.transport.is_connected:
                        self.transport.send_media_frame(v_pkt, None, raw_video_bytes=w * h, codec_name=codec)
                        if is_bt:
                            time.sleep(0.015)
                    self._emit_preview(raw_rgb, preview_rgb, cw, ch)

                next_t += frame_dt
                sleep_s = next_t - time.perf_counter()
                if sleep_s > 0:
                    time.sleep(sleep_s)
                else:
                    next_t = time.perf_counter()

    # ------------------------------------------------------------------ UI Updates
    @Slot(QImage, QImage)
    def _render_previews(self, orig_img: QImage, dither_img: QImage):
        if not orig_img.isNull():
            self.orig_preview.setPixmap(
                QPixmap.fromImage(orig_img).scaled(
                    self.orig_preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        if not dither_img.isNull():
            self.dither_preview.setPixmap(
                QPixmap.fromImage(dither_img).scaled(
                    self.dither_preview.size(), Qt.KeepAspectRatio, Qt.FastTransformation
                )
            )

    def _update_status_bar(self):
        self.vu_bar.setValue(self.audio_level_pct if self.is_playing else 0)
        if self.media_duration > 0 and self.is_playing and self.media_mode != 2:
            self.time_lbl.setText(f"{self._fmt_time(self.current_pos)} / {self._fmt_time(self.media_duration)}")
            self.seek_slider.blockSignals(True)
            self.seek_slider.setValue(int(min(1.0, self.current_pos / self.media_duration) * 1000))
            self.seek_slider.blockSignals(False)

        if self.transport.is_connected:
            t = self.transport.telemetry
            kbps = self.transport.bitrate_kbps
            rate_s = f"{kbps / 1024:.2f} Mbps" if kbps >= 1000 else f"{kbps:.0f} kbps"
            rssi_s = f" | RSSI:{t.wifi_rssi}dBm" if t.transport_mode == MODE_WIFI and t.wifi_rssi else ""
            self.status_bar.showMessage(
                f"{self.transport.endpoint_label} | {t.width}×{t.height} | "
                f"TX:{self.transport.tx_fps:.1f} ESP32:{t.real_fps:.1f} FPS | "
                f"{rate_s} ({self.transport.compression_ratio:.2f}× {self.transport.last_codec}) | "
                f"AudioBuf:{t.audio_fill_pct}% | SRAM:{t.free_heap_kb}KB PSRAM:{t.free_psram_kb}KB{rssi_s}"
            )

    def closeEvent(self, event):
        self._stop()
        self.transport.disconnect()
        self.screen_cap.close()
        event.accept()


def main():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    win = VideoStreamerApp()
    win.show()
    app.exec()
