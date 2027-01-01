<div align="center">

# FabGL Media Streamer

**Wireless VGA video, noise-shaped DAC audio, and live desktop streaming for the Olimex ESP32-SBC-FabGL.**

[![ESP32](https://img.shields.io/badge/ESP32--WROVER-Wi--Fi%20%2B%20BT-ef4444?style=flat-square)](https://www.olimex.com/Products/Retro-Computers/ESP32-SBC-FabGL/)
[![VGA](https://img.shields.io/badge/VGA-320×240%20%7C%2064%20Colors-38bdf8?style=flat-square)](http://www.fabglib.org/)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/GUI-PySide6%20%2B%20ModernGL-10b981?style=flat-square)](https://pypi.org/project/PySide6/)
[![License](https://img.shields.io/badge/License-MIT-f59e0b?style=flat-square)](LICENSE)

</div>

<p align="center">
  <img src="assets/screenshots/vga_bbb_comparison.png" alt="Real ESP32 VGA Framebuffer Comparison — Big Buck Bunny" width="100%">
  <br>
  <sub><em>Authentic framebuffers captured directly from an Olimex ESP32-SBC-FabGL Rev B over Wi-Fi and Bluetooth Classic SPP (source: Big Buck Bunny 4K, Blender Foundation).</em></sub>
</p>

---

## Highlights

| ESP32 Firmware (`v2.0`) | Video & Audio DSP | Desktop App & UX |
| :--- | :--- | :--- |
| Unified **Wi-Fi + Bluetooth Classic SPP** in one binary (`Flash 50.7%`, `RAM 18.7%`) | **ModernGL GLSL** shader: linear-light **Oklab** + fixed **CAS** sharpening | **3 modes:** Video File, Audio File (live FFT visualizer), Live Desktop + WASAPI audio |
| Custom zero-IRAM **`StreamVGAController`** (`320×240` native in *both* modes) | **6 dither modes** incl. Bayer 8×8 + FRC, IGN Blue Noise & Floyd-Steinberg | **`Launcher.bat`** auto-installs deps, launches GUI & closes terminal |
| **128 KB PSRAM BT ring buffer** (`SerialBT.onData`) — zero dropped bytes @ `1.04 Mbps` | **Decoupled 40 ms audio pump** + 3-band EQ, limiter & TPDF noise shaping | **1-click USB flasher** (`esptool` prebuilt or PlatformIO) + **WiFi Cfg** |
| **40 MHz Timer 3** GPIO 25 DAC + **IMA-ADPCM** + NVS VGA centering (`◀ ▶`) | **Protocol v2.0 (`FGL2`)**: adaptive 16×16 Delta, RLE, PACK6 & Smooth 2× | Live telemetry bar (FPS, bitrate, compression, audio buffer, SRAM/PSRAM) |

---

## Quick Start

### 1. Run the Desktop Client
Double-click **[`Launcher.bat`](Launcher.bat)**. It checks Python 3.10+, installs anything missing from [`requirements.txt`](requirements.txt), launches the GUI detached via `pythonw.exe`, and closes the console automatically.

> *Optional:* Have **FFmpeg** in `PATH` for full video/audio codec support.

### 2. Flash the Board via USB
1. Plug the **Olimex ESP32-SBC-FabGL** into USB.
2. Click **`Flash ESP32 (USB)`** in the top-right bar of the GUI.
3. Select the `[ESP32 USB]` COM port and click **`Quick Flash (Prebuilt v2.0)`** (~21 seconds via `esptool`, no compiler needed).

---

## Connecting & Streaming

- **Wi-Fi Mode** *(best quality & framerate)*: Click **`WiFi Cfg`** to save your **2.4 GHz** SSID/password to ESP32 NVS over USB (or press `F2` on a PS/2 keyboard). Click **`Discover`**, then **`Connect`**.
- **Bluetooth Classic SPP Mode** *(no router required)*: Click **`Mode Select`** (or press `F3` on PS/2) to reboot into BT mode (`FabGL-Streamer`). Switch the GUI to **`Bluetooth`**, select **`Smooth 160×120 (2×)`** + **`ADPCM 16 kHz`**, and connect.
- **Centering VGA Output**: Use the **`VGA ◀ ▶`** buttons next to the volume slider to nudge the picture left/right if your monitor clips the edges (saved permanently to NVS).

---

## Interface & Hardware Captures

<p align="center">
  <img src="assets/screenshots/gui_video_mode.png" alt="Desktop GUI — Video Mode" width="100%">
</p>

<p align="center">
  <img src="assets/screenshots/vga_audio_visualizer.png" alt="Real ESP32 VGA Audio Studio Visualizer" width="48%">
  <img src="assets/screenshots/vga_bbb_wifi_bayer8_frc.png" alt="Real ESP32 VGA — Oklab Bayer 8x8 + FRC + CAS" width="48%">
</p>

<details>
<summary><b>More screenshots (Audio GUI, USB Flasher, Standby Dashboards & Bluetooth)</b></summary>
<br>

| Audio Visualizer Mode (GUI) | Built-In USB Firmware Flasher |
| :---: | :---: |
| ![GUI Audio Mode](assets/screenshots/gui_audio_mode.png) | ![USB Flasher Dialog](assets/screenshots/gui_flash_dialog.png) |
| **Wi-Fi Standby Dashboard (VGA)** | **Bluetooth Standby Dashboard (VGA)** |
| ![Wi-Fi Standby](assets/screenshots/vga_standby.png) | ![Bluetooth Standby](assets/screenshots/vga_standby_bt.png) |
| **Wi-Fi Smooth 2× (`160×120→320×240`)** | **Bluetooth Classic SPP (`160×120→320×240`)** |
| ![Wi-Fi Smooth 2x](assets/screenshots/vga_bbb_wifi_smooth2x.png) | ![Bluetooth Stream](assets/screenshots/vga_bbb_bluetooth.png) |

</details>

---

## Measured Performance

Real hardware telemetry on an **Olimex ESP32-SBC-FabGL Rev B** (`ESP32-D0WD-V3`, 8 MB PSRAM, 2.4 GHz 802.11n @ `-25 dBm`, BT Classic SPP RFCOMM). Full tables & micro-benchmarks: **[`docs/BENCHMARKS.md`](docs/BENCHMARKS.md)**.

| Preset | Resolution | ESP32 FPS | Bitrate | Compression | Audio |
| :--- | :---: | :---: | :---: | :---: | :--- |
| Live Desktop (Delta Tiles) | `320×240` | **`23.95`** | **`146 kbps`** | **`77.9×`** | WASAPI Loopback |
| Audio Studio Visualizer | `320×240` | **`19.12`** | `1.35 Mbps` | **`8.56×`** | `44.1 kHz NS-PCM8` |
| Wi-Fi Smooth 2× (Native Dither) | `160×120→320×240` | **`17.67`** | `1.74 Mbps` | **`5.16×`** | `22.05 kHz ADPCM` |
| Wi-Fi No-Dither Baseline | `320×240` | `10.49` | `1.99 Mbps` | `3.16×` | `32 kHz NS-PCM8` |
| **Bluetooth Classic SPP (Smooth 2×)** | `160×120→320×240` | **`8.66`** | `1.04 Mbps` | **`5.04×`** | `16 kHz ADPCM` |
| Wi-Fi Oklab Bayer 8×8 + FRC + CAS | `320×240` | `5.38` | `2.23 Mbps` | `1.31×` | `32 kHz NS-PCM8` |

---

## Pinout & Layout

| Signal | GPIO | Notes |
| :--- | :---: | :--- |
| VGA Red / Green / Blue | `22,21` / `19,18` / `5,4` | MSB, LSB (64-color RGB222) |
| VGA HSync / VSync | `23` / `15` | 60 Hz QVGA |
| Audio DAC | `25` | 3.5 mm jack (8-bit DAC Ch 1) |
| PS/2 Keyboard | `32` / `33` | Optional (`F2` Wi-Fi, `F3` Mode) |

<details>
<summary><b>Repository structure & technical docs</b></summary>

```text
├── Launcher.bat                 # Auto-setup & console-closing Windows launcher
├── olimex_streamer.py           # Desktop client entrypoint
├── requirements.txt             # Python dependencies
├── desktop/                     # protocol, video_dsp, audio_dsp, media_sources, transport, flasher, gui
├── firmware/
│   ├── platformio.ini           # Unified Wi-Fi + BT build config
│   ├── src/main.cpp             # ESP32 v2.0 firmware (mirrored to olimex_fabgl_streamer/)
│   └── prebuilt/                # Ready-to-flash .bin files + manifest.json
├── tools/                       # Hardware benchmark & screenshot utilities
├── assets/screenshots/          # Real ESP32 VGA & PySide6 GUI captures
└── docs/                        # ARCHITECTURE.md, BENCHMARKS.md, Rev B schematic PDF
```

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — Protocol v2.0 (`FGL2`), memory map, DMA blitter & DSP math
- [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) — Full hardware throughput & encoder measurements
- [`docs/ESP32-SBC-FabGL_Rev_B.pdf`](docs/ESP32-SBC-FabGL_Rev_B.pdf) — Official Olimex schematic

</details>

---

## Credits & License

Built with [FabGL](http://www.fabglib.org/) (Fabrizio Di Vittorio), [Olimex](https://www.olimex.com/), [ModernGL](https://github.com/moderngl/moderngl), and [Blender Foundation](https://peach.blender.org/) (*Big Buck Bunny*).  
Released under the [MIT License](LICENSE) by **[UfkuAcik](https://github.com/UfkuAcik)**.

## Support / Donate

Enjoying this project? Instead of buying me a coffee, please consider supporting LÖSEV (Foundation for Children with Leukemia) with a donation.

- [Donate to LÖSEV (English)](https://www.losev.org.tr/en)
- [Donate to LÖSEV (Direct Page — TR)](https://www.losev.org.tr/bagis)
