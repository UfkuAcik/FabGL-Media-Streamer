"""
Captures crisp screenshots of the real PySide6 VideoStreamerApp GUI
(Video Mode, Audio Mode, and USB Flasher Dialog) using Big Buck Bunny.
"""

import os
import sys
import time

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from desktop.audio_dsp import AudioVisualizer
from desktop.gui import FlashDialog, VideoStreamerApp
from desktop.media_sources import FFmpegMediaSource
from desktop.video_dsp import GPUDspEngine

BBB_PATH = r"D:\01_Dosyalarim\Medya_ve_Retro\Videolar\Big Buck Bunny 60fps 4K - Official Blender Foundation Short Film (2160p_60fps_AV1-128kbit_AAC).mp4"
OUT_DIR = os.path.join(REPO_ROOT, "assets", "screenshots")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    win = VideoStreamerApp()
    win.resize(1280, 820)
    win.show()
    app.processEvents()
    time.sleep(0.3)

    # Read a vibrant frame from Big Buck Bunny
    media = FFmpegMediaSource()
    media.open_media(BBB_PATH)
    media.start_pipeline(start_time=146.0, target_fps=1.0, scale_w=320, scale_h=240, aspect_mode="crop")
    raw_rgb = media.read_video_frame(320 * 240 * 3)
    media.close()

    # 1. Video Mode screenshot
    win._load_media(BBB_PATH)
    win._set_media_mode(0)
    win.current_pos = 146.0
    win.time_lbl.setText("02:26 / 10:34")
    win.seek_slider.setValue(int(146.0 / 634.6 * 1000))
    win.status_bar.showMessage(
        "Wi-Fi 192.168.1.x:5555 | 320×240 | TX:17.8 ESP32:17.5 FPS | "
        "1.74 Mbps (5.16× HALF_PACK6) | AudioBuf:62% | SRAM:42KB PSRAM:3650KB | RSSI:-25dBm"
    )
    if raw_rgb:
        gpu = GPUDspEngine(320, 240)
        gpu.set_dsp_params(dither_mode=0, sharpness=1.15, contrast=1.06, saturation=1.12)
        _, preview_rgb = gpu.process_frame(raw_rgb, 320, 240)
        gpu.release()
        oi = QImage(raw_rgb, 320, 240, 960, QImage.Format.Format_RGB888).copy()
        db = np.ascontiguousarray(preview_rgb).tobytes()
        di = QImage(db, 320, 240, 960, QImage.Format.Format_RGB888).copy()
        win._render_previews(oi, di)
    app.processEvents()
    time.sleep(0.25)
    win.grab().save(os.path.join(OUT_DIR, "gui_video_mode.png"))
    print("Saved gui_video_mode.png")

    # 2. Audio Visualizer Mode screenshot
    win._set_media_mode(1)
    win.audio_file_lbl.setText("Big Buck Bunny — Blender Foundation OST")
    viz = AudioVisualizer(320, 240)
    viz.set_metadata("Big Buck Bunny", "Blender Foundation OST", "44.1k NS-PCM8")
    t = np.linspace(0, 0.05, 1024, dtype=np.float32)
    synth = (0.55 * np.sin(2 * np.pi * 180 * t) + 0.35 * np.sin(2 * np.pi * 620 * t) + 0.25 * np.sin(2 * np.pi * 2400 * t)).astype(np.float32)
    # Warm up bars smoothly
    for _ in range(8):
        vrgb = viz.render(synth, 44100, 68.0, 634.6)
    gpu = GPUDspEngine(320, 240)
    gpu.set_dsp_params(dither_mode=2, sharpness=0.6, contrast=1.08, saturation=1.20)
    _, vprev = gpu.process_frame(vrgb, 320, 240)
    gpu.release()
    oi = QImage(vrgb, 320, 240, 960, QImage.Format.Format_RGB888).copy()
    db = np.ascontiguousarray(vprev).tobytes()
    di = QImage(db, 320, 240, 960, QImage.Format.Format_RGB888).copy()
    win._render_previews(oi, di)
    app.processEvents()
    time.sleep(0.2)
    win.grab().save(os.path.join(OUT_DIR, "gui_audio_mode.png"))
    print("Saved gui_audio_mode.png")

    # 3. USB Flasher Dialog screenshot
    dlg = FlashDialog(win)
    dlg.progress.setValue(0)
    dlg.log_box.setPlainText(
        "Ready to flash Olimex ESP32-SBC-FabGL v2.0 (Wi-Fi + Bluetooth SPP).\n"
        "Select your USB COM port above and click 'Quick Flash (Prebuilt v2.0)'\n"
        "or 'Build & Flash (PlatformIO)' to compile from source."
    )
    dlg.show()
    app.processEvents()
    time.sleep(0.2)
    dlg.grab().save(os.path.join(OUT_DIR, "gui_flash_dialog.png"))
    dlg.close()
    print("Saved gui_flash_dialog.png")

    win.close()


if __name__ == "__main__":
    main()
