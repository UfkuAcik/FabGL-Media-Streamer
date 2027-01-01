<div align="center">

# 📺 Olimex ESP32-SBC-FabGL Media Streamer

**Real-Time Wi-Fi & Bluetooth Classic VGA Video, Hi-Fi Noise-Shaped DAC Audio & Live Desktop Streamer**

[![Hardware](https://img.shields.io/badge/Hardware-Olimex%20ESP32--SBC--FabGL-red.svg)](https://www.olimex.com/Products/Retro-Computers/ESP32-SBC-FabGL/)
[![Transport](https://img.shields.io/badge/Transport-Wi--Fi%202.4GHz%20%2B%20Bluetooth%20SPP-0082FC.svg)](#-dual-transport-wi-fi--bluetooth-classic)
[![VGA](https://img.shields.io/badge/VGA-320×240%2064--Color%2060Hz-38bdf8.svg)](http://www.fabglib.org/)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/GUI-PySide6%20%2F%20Qt-41CD52.svg)](https://pypi.org/project/PySide6/)
[![ModernGL](https://img.shields.io/badge/GPU%20DSP-ModernGL%20%2F%20GLSL-F59E0B.svg)](https://github.com/moderngl/moderngl)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

*Turn an affordable **Olimex ESP32-SBC-FabGL** board into a wireless retro multimedia receiver — streaming movies, music with live FFT visualizers, and your live PC desktop (with system audio) straight to any VGA or CRT monitor over **2.4 GHz Wi-Fi** or **Bluetooth Classic SPP**.*

</div>

---

**FabGL Media Streamer** transforms the open-hardware **Olimex ESP32-SBC-FabGL** single-board computer into a full-featured, dual-wireless VGA media & desktop receiver. On the PC side, a GPU-accelerated **ModernGL** shader converts video frames in **linear-light Oklab** color space with Contrast-Adaptive Sharpening (CAS) and six perceptual dithering modes, while a dedicated float32 audio engine applies stateful 3-band IIR EQ, noise shaping, **IMA-ADPCM** compression, and an optional hardware-matched **Buzzer Boost** profile for the onboard PB1221P buzzer. On the ESP32 side, a custom zero-IRAM `StreamVGAController` lets **both 2.4 GHz Wi-Fi and Bluetooth Classic SPP** coexist inside a single binary with full `320×240` 64-color RGB222 VGA output, a dedicated **UDP `:5557` audio channel** with silent auto-sleep DAC (`0V` idle in BT/Wi-Fi), 1-click USB firmware flashing, and a zero-console Windows `Launcher.bat`.

> [!IMPORTANT]
> **Wi-Fi Band Compatibility:** The **Olimex ESP32-SBC-FabGL** uses an ESP32-D0WD-V3 radio and **supports 2.4 GHz Wi-Fi ONLY (802.11 b/g/n)**. **5 GHz Wi-Fi networks are not supported.** Make sure your router broadcasts a 2.4 GHz SSID (or connect without a router using **Bluetooth Classic SPP** mode).

![Olimex ESP32-SBC-FabGL Media Streamer Hardware Overview](assets/olimex_fabgl_hardware.png)

---

## 📑 Table of Contents

- [Real Hardware VGA Framebuffer Gallery](#-real-hardware-vga-framebuffer-gallery)
- [Python Desktop GUI Showcase](#-python-desktop-gui-showcase)
- [Measured Hardware Benchmarks](#-measured-hardware-benchmarks)
- [Key Features](#-key-features)
- [System Architecture](#-system-architecture)
- [Quick Start (Launcher.bat + 1-Click USB Flasher)](#-quick-start)
- [Dual Transport: Wi-Fi & Bluetooth Classic](#-dual-transport-wi-fi--bluetooth-classic)
- [Hardware Setup & Pinout](#-hardware-setup--pinout)
- [Repository Structure](#-repository-structure)
- [Documentation & Credits](#-documentation--credits)
- [Support / Donate](#support--donate)

---

## 📸 Real Hardware VGA Framebuffer Gallery

Every image below was captured **directly from the live VGA DMA framebuffer** of a physical **Olimex ESP32-SBC-FabGL Rev B** board (including the hardware-rendered top-right FPS OSD badge) using *Big Buck Bunny 4K* (Blender Foundation).

### Side-by-Side Comparison (Exact Scene — Wi-Fi & Bluetooth Classic)

![Big Buck Bunny Real ESP32 VGA Comparison](assets/screenshots/vga_bbb_comparison.png)

### Individual Stream Modes & Standby Dashboards

| Oklab Bayer 8×8 + Temporal FRC + CAS (Wi-Fi) | Bluetooth Classic SPP (`160×120 2×` + 16 kHz ADPCM) |
| :---: | :---: |
| ![Oklab Bayer 8x8 + FRC + CAS](assets/screenshots/vga_bbb_wifi_bayer8_frc.png) | ![Bluetooth Classic SPP Stream](assets/screenshots/vga_bbb_bluetooth.png) |
| **Wi-Fi Smooth 2× (`160×120 → 320×240`, 17.7 FPS)** | **Audio Studio Visualizer (44.1 kHz NS-PCM8, 19.1 FPS)** |
| ![Wi-Fi Smooth 2x](assets/screenshots/vga_bbb_wifi_smooth2x.png) | ![VGA Audio Visualizer](assets/screenshots/vga_audio_visualizer.png) |
| **Standby Dashboard — Wi-Fi 2.4 GHz Mode** | **Standby Dashboard — Bluetooth Classic SPP Mode** |
| ![Wi-Fi Standby](assets/screenshots/vga_standby.png) | ![Bluetooth Standby](assets/screenshots/vga_standby_bt.png) |

---

## 🖥 Python Desktop GUI Showcase

| Video File Mode (Side-by-Side Live RGB24 vs RGB222 Preview) | Audio File Mode (FFT Spectrum & Oscilloscope Visualizer) |
| :---: | :---: |
| ![GUI Video Mode](assets/screenshots/gui_video_mode.png) | ![GUI Audio Mode](assets/screenshots/gui_audio_mode.png) |

| Built-In 1-Click USB ESP32 Firmware Flasher |
| :---: |
| ![GUI Flash Dialog](assets/screenshots/gui_flash_dialog.png) |

---

## 📊 Measured Hardware Benchmarks

Real telemetry collected on an **Olimex ESP32-SBC-FabGL Rev B** (`ESP32-D0WD-V3`, 4 MB Flash, 8 MB PSRAM, **2.4 GHz 802.11n** @ `-25 dBm` & Bluetooth Classic SPP RFCOMM). Full methodology and micro-benchmarks: **[docs/BENCHMARKS.md](docs/BENCHMARKS.md)**.

| Mode / Preset | Effective Res | ESP32 FPS | Bitrate | Compression | Audio Engine |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Live Desktop (Delta Tiles)** | `320×240` | **`23.95 FPS`** | **`146 kbps`** | **`77.9×`** | WASAPI Loopback (UDP `:5557`) |
| **Audio Studio Visualizer** | `320×240` | **`19.12 FPS`** | `1.35 Mbps` | **`8.56×`** | `44.1 kHz NS-PCM8` (UDP `:5557`) |
| **Wi-Fi Smooth 2× (Native Dither)** | `160×120→320×240` | **`17.67 FPS`** | `1.74 Mbps` | **`5.16×`** | `22.05 kHz ADPCM` (UDP `:5557`) |
| **Wi-Fi Baseline (No Dither)** | `320×240` | `10.49 FPS` | `1.99 Mbps` | `3.16×` | `32 kHz NS-PCM8` (UDP `:5557`) |
| **Bluetooth Classic SPP (Smooth 2×)** | `160×120→320×240` | **`8.66 FPS`** | `1.04 Mbps` | **`5.04×`** | `16 kHz ADPCM` (RFCOMM) |
| **Wi-Fi Static Bayer 8×8 Turbo** | `320×240` | `6.48 FPS` | `2.06 Mbps` | `1.70×` | `32 kHz NS-PCM8` (UDP `:5557`) |
| **Wi-Fi Oklab IGN Blue Noise + CAS** | `320×240` | `6.10 FPS` | `2.50 Mbps` | `1.31×` | `32 kHz NS-PCM8` (UDP `:5557`) |
| **Wi-Fi Oklab Bayer 8×8 + FRC + CAS** | `320×240` | `5.38 FPS` | `2.23 Mbps` | `1.31×` | `32 kHz NS-PCM8` (UDP `:5557`) |
| **Wi-Fi Floyd-Steinberg (CPU)** | `320×240` | `1.99 FPS` | `0.44 Mbps` | `1.29×` | `32 kHz NS-PCM8` (UDP `:5557`) |

**Dedicated UDP `:5557` Audio Stress Test** (real hardware, full-load `320×240` Wi-Fi TCP video + `32 kHz PCM8` UDP audio):
- **`audio_fill`**: rock-steady **`58%`** of the `32 KB` internal SRAM ring buffer
- **`audio_underruns`**: **`0`** across the entire playback window
- **Sample consumption rate**: exact **`32,000 samples/sec`** (`0.000%` pitch error via 40 MHz Timer 3)

---

## ✨ Key Features

### ESP32 Firmware (`firmware/src/main.cpp`)
- **Unified Single-Binary Wi-Fi + Bluetooth Classic SPP**: Custom zero-IRAM `StreamVGAController` dead-strips FabGL's 8.3 KB IRAM vector primitive engine so **both** wireless stacks coexist comfortably (`Flash 50.7%`, `Static RAM 19.2%`).
- **Stutter-Free Dedicated UDP `:5557` Audio Task (Core 1)**: Audio packets arrive on an independent UDP socket (`25 ms` unfragmented datagrams) into a **`32 KB` internal SRAM ring buffer** (Wi-Fi mode), completely bypassing TCP video head-of-line blocking for **zero underruns**.
- **Silent Auto-Sleep Audio DAC (`GPIO 25`)**: Smoothly ramps down to `0V` and disables `DAC_CHANNEL_1` after ~330 ms of silence or on `Stop`, eliminating idle RF dip noise in both **Bluetooth Classic SPP** and Wi-Fi modes.
- **TV-Safe VESA `31.468 kHz / 60 Hz` VGA Modeline**: Custom `13.972 MHz` DoubleScan timing (`444` total clocks, `HFrontPorch=24`, `HSync=52`, `HBackPorch=48`) prevents left/right clipping on consumer TVs and defaults to **`Locate "FabGL Screen": -6`** (`-12 px` symmetric porches, persisted in ESP32 NVS & GUI).
- **Full `320×240` VGA in Both Modes**: VGA DMA buffer is reserved *before* wireless initialization, keeping `~36 KB` free SRAM in Wi-Fi mode (with `32 KB` audio ring) and `14 KB` free SRAM in Bluetooth mode.
- **Zero-Drop 128 KB PSRAM Bluetooth Ring + Two-Stage 64 KB PSRAM → 4 KB SRAM Audio FIFO**: Bypasses Arduino-ESP32's buggy 512-byte `_spp_rx_queue` via `SerialBT.onData()` and shields the BT DAC ring from video frame bursts with audio-first RFCOMM pacing.
- **Internal SRAM TCP Bounce Buffer + HT40 Wi-Fi**: Avoids uncached PSRAM writes inside lwIP `recv()`, boosting TCP throughput by `+18%` (`2.79 → 3.28 Mbps`).
- **40 MHz Hardware Timer 3 Audio DAC (`GPIO 25`)**: Sub-0.01% pitch accuracy (`0.000%` exact at `16 kHz` & `32 kHz`), 4-bit **IMA-ADPCM** decoder (4:1), hardware volume control, and click-free underrun ramping.
- **Live Framebuffer Readback & Telemetry**: `PKT_CAPTURE_REQ` / USB `SNAP` read exact hardware RGB222 scanlines; `PKT_TELEMETRY` streams live FPS, audio buffer fill, SRAM/PSRAM, and Wi-Fi RSSI every 500 ms.

### Desktop Application (`desktop/`)
- **3 Complete Media Modes**: **Video File** (drag & drop, aspect-ratio `Fit / Crop / Stretch`, `lanczos` downscale), **Audio File** (embedded album art, 3 real-time VGA visualizer styles: *Spectrum + Art*, *Retro Oscilloscope*, *Cyber Neon Bars*), and **Live Desktop Share** (multi-monitor `mss` + **WASAPI system audio loopback**).
- **Toggleable Hardware-Matched `📢 Buzzer Boost`**: **OFF by default** so **3.5 mm headphone** output stays clean, flat, and undistorted. Toggle ON when listening on the onboard `PB1221P` magnetic buzzer (`GPIO 25 → R36 150Ω → Q3 BC817`) to enable a 320 Hz high-pass filter, `+7.5 dB` 2.1 kHz resonant presence boost, smooth AGC, and loudness maximizer.
- **Upgraded ModernGL GLSL DSP**: True **linear-light Oklab** dithering, **fixed FidelityFX-style CAS** sharpening with anti-ringing clamping, and **6 dither modes** (Bayer 8×8+FRC, IGN Blue Noise, Static Bayer 8×8, Retro Bayer 4×4, No Dither, Floyd-Steinberg).
- **Broadcast-Grade Stateful IIR Audio DSP**: Real-time **0–200% volume**, stateful **3-band IIR biquad EQ** (Bass / Mid / Treble), 1st-order DC blocker, soft-limiter compressor, **TPDF dither + 1st-order noise shaping**, and **IMA-ADPCM** encoding — zero block-edge clicks or repeating syllables.
- **Smart Protocol Encoder**: Automatically picks the smallest lossless representation per frame (**16×16 Dirty-Tile Delta** / **PackBits RLE** / **6-bit Packed RGB222**).
- **Polished Dark-Mode Controls**: Custom dark `QComboBox` dropdown popups, instant non-blocking `Stop` button with tactile `:pressed`/`:disabled` feedback, **`WiFi Cfg`**, **`Mode Select`** (synced to the left Wi-Fi/BT toggle), persistent **`Locate "FabGL Screen"`** (`◀ 0 ▶`), and **1-Click USB Flasher** (`~21s` via prebuilt `esptool` or source build via PlatformIO).

---

## 🏗 System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                       PC DESKTOP CLIENT (Python)                        │
│  [Video File]  │  [Audio File + FFT Viz]  │  [Desktop + WASAPI Audio]   │
│                          │                                              │
│    FFmpeg Float32/RGB24 Pipeline (Lanczos + Aspect Ratio Control)       │
│                          │                                              │
│    ModernGL GLSL DSP (Fixed CAS + Linear Oklab + 6 Dither Modes)        │
│    Audio DSP (3-Band EQ + Noise Shaping + Optional PB1221P Buzzer Boost)│
│                          │                                              │
│    Binary Protocol 'FGL2' (16×16 Delta │ RLE │ PACK6 │ IMA-ADPCM)       │
└───────────────┬───────────────────────────────┬─────────────────────────┘
                │ Video/Ctrl: Wi-Fi TCP :5555   │ Audio: Wi-Fi UDP :5557
                │ (or combined BT Classic SPP)  │ (zero HOL blocking!)
                ▼                               ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                  OLIMEX ESP32-SBC-FabGL                                 │
│  [Core 0] Wi-Fi TCP (SRAM bounce RX + UDP :5556) / BT (128KB PSRAM ring)│
│           └─ Video Decoder ─► PSRAM Backbuffer + Live FPS OSD           │
│                               └─ 32-bit LUT Blitter (x^2 DMA order)     │
│                                  └─ VGA Monitor (320×240, 64 colors)    │
│  [Core 1] AudioUDP (:5557, prio 4) ─► 32 KB SRAM Ring                   │
│           └─ Timer 3 (40 MHz) ─► GPIO 25 DAC (3.5mm Jack + BUZ1)        │
└─────────────────────────────────────────────────────────────────────────┘
```

Full wire protocol & memory documentation: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

---

## 🚀 Quick Start

### 1. Launch the Desktop App (`Launcher.bat`)

Simply double-click **`Launcher.bat`** on Windows:
- Automatically detects **Python 3.10+**.
- Checks every required package (`PySide6`, `numpy`, `moderngl`, `mss`, `pyserial`, `Pillow`, `esptool`, `SoundCard`).
- Auto-installs anything missing from `requirements.txt`.
- Once verified, opens the GUI cleanly via `pythonw.exe` and **closes the console window automatically**.

*(Optional prerequisite for broad video/audio codec support: **FFmpeg** in system `PATH`.)*

### 2. Flash the Olimex ESP32 via USB (Inside the GUI!)

1. Plug your **Olimex ESP32-SBC-FabGL** into USB.
2. Click **`⚡ Flash ESP32 (USB)`** in the top-right bar.
3. Select your board's COM port (auto-highlighted with `[ESP32 USB]`).
4. Click **`⚡ Quick Flash (Prebuilt)`** — flashes verified prebuilt binaries from `firmware/prebuilt/` in **~21 seconds** with zero compiler setup! *(Or click `Build & Flash (PlatformIO)` if you want to build from source.)*

---

## 📡 Dual Transport: Wi-Fi & Bluetooth Classic

### Wi-Fi Mode (2.4 GHz ONLY — Highest Quality & Framerate)
1. Click **`📡 WiFi Cfg`** in the GUI to save your **2.4 GHz** Wi-Fi SSID & password permanently to ESP32 NVS *(or plug a PS/2 keyboard and press `F2` on boot)*.
2. Click **`🔍 Discover`** (UDP auto-discovery on port `5556`) or enter the IP shown on the VGA monitor.
3. Click **`Connect`**, choose a mode (**Video / Audio / Live Desktop**), and hit **`▶ Play Stream`**.
4. *(Optional)* Use **`Locate "FabGL Screen"`** (`◀ 0 ▶`) to fine-tune horizontal centering on your monitor/TV (saved automatically), and toggle **`📢 Buzzer Boost`** ON only when using the onboard buzzer (keep OFF for 3.5 mm headphones).

### Bluetooth Classic SPP Mode (Router-Free Wireless!)
1. Click **`⇄ Mode Select`** (or press `F3` on a PS/2 keyboard) to reboot the ESP32 into **Bluetooth Classic SPP** mode (`FabGL-Receiver`).
2. Switch the GUI toggle to **`🔵 Bluetooth`**.
3. Select **`FabGL-Receiver`** (or its MAC/BT COM port), keep **`Smooth 160×120 (2×)`** + **`ADPCM 16 kHz`** selected for smooth real-time playback, and click **`Connect`** → **`▶ Play Stream`**.

*(The board also accepts `MODE WIFI`, `MODE BT`, `INFO`, `SET_WIFI`, `SHIFT <ox> <oy>`, `TEST_TONE`, `SNAP`, and `REBOOT` over 115200-baud USB serial.)*

---

## 🔌 Hardware Setup & Pinout

| Function | ESP32 GPIO | Notes |
| :--- | :---: | :--- |
| **VGA Red (MSB / LSB)** | `GPIO 22` / `GPIO 21` | DB15 Resistor DAC |
| **VGA Green (MSB / LSB)** | `GPIO 19` / `GPIO 18` | DB15 Resistor DAC |
| **VGA Blue (MSB / LSB)** | `GPIO 5` / `GPIO 4` | DB15 Resistor DAC |
| **VGA HSync / VSync** | `GPIO 23` / `GPIO 15` | TV-Safe 31.468 kHz / 60 Hz DoubleScan |
| **Audio DAC Output** | `GPIO 25` | 3.5 mm jack (`R41=270Ω, C19=22µF`) + `BUZ1` (`PB1221P`) |
| **PS/2 Keyboard** | `GPIO 32` / `GPIO 33` | Optional (`F2` Wi-Fi Setup, `F3` Mode Select) |

---

## 📁 Repository Structure

```text
FabGL-Media-Streamer/
├── Launcher.bat                        # Auto-setup & console-closing Windows launcher
├── olimex_streamer.py                  # Desktop GUI entrypoint
├── requirements.txt                    # Python dependencies
├── sample_media.mp4                    # Quick sample test video
├── desktop/                            # Modular Python desktop engine
│   ├── protocol.py                     # Binary Protocol ('FGL2'), Delta/RLE/PACK6, IMA-ADPCM
│   ├── video_dsp.py                    # ModernGL GLSL shader (Linear Oklab + CAS + 6 dithers)
│   ├── audio_dsp.py                    # 3-band EQ, Buzzer Boost (PB1221P), noise shaping, viz
│   ├── media_sources.py                # FFmpeg decoder, album art, mss + WASAPI loopback
│   ├── transport.py                    # Wi-Fi TCP + UDP :5557 audio, BT RFCOMM/COM, USB
│   ├── flasher.py                      # esptool prebuilt & PlatformIO USB firmware flasher
│   └── gui.py                          # PySide6 dark-theme desktop interface
├── firmware/
│   ├── platformio.ini                  # PlatformIO config (unified Wi-Fi + BT build)
│   ├── src/main.cpp                    # ESP32 firmware (StreamVGAController + UDP Audio)
│   ├── olimex_fabgl_streamer/          # Synced Arduino IDE sketch mirror
│   └── prebuilt/                       # Ready-to-flash binaries + manifest.json
├── tools/
│   ├── benchmark_and_capture.py        # Real-hardware benchmark & VGA capture suite
│   ├── build_hardware_diagram.py       # Annotated Olimex board overview generator
│   └── capture_gui_screenshots.py      # GUI screenshot generator
├── assets/
│   ├── olimex_fabgl_hardware.png       # Annotated Olimex ESP32-SBC-FabGL board overview
│   └── screenshots/                    # Authentic ESP32 VGA & GUI captures
└── docs/
    ├── ARCHITECTURE.md                 # Protocol spec, memory map, DSP math
    ├── BENCHMARKS.md                   # Complete real-hardware telemetry tables
    └── ESP32-SBC-FabGL_Rev_B.pdf       # Official Olimex schematic
```

---

## 📚 Documentation & Credits

- **[Architecture & Wire Protocol](docs/ARCHITECTURE.md)**
- **[Real Hardware Benchmarks](docs/BENCHMARKS.md)**
- **[Official Olimex Rev B Schematic](docs/ESP32-SBC-FabGL_Rev_B.pdf)**

**Credits**
- **[FabGL](http://www.fabglib.org/)** by **Fabrizio Di Vittorio** — ESP32 VGA & PS/2 library.
- **[Olimex](https://www.olimex.com/)** — Open-hardware ESP32-SBC-FabGL board.
- **[Blender Foundation](https://peach.blender.org/)** — *Big Buck Bunny* open-movie test footage.
- **[ModernGL](https://github.com/moderngl/moderngl)** — Fast OpenGL bindings for Python.
- Built by **[UfkuAcik](https://github.com/UfkuAcik)** under the [MIT License](LICENSE).

---

## Support / Donate

Enjoying this project? Instead of buying me a coffee, please consider supporting LÖSEV (Foundation for Children with Leukemia) with a donation.

- [Donate to LÖSEV (English)](https://www.losev.org.tr/en)
- [Donate to LÖSEV (Direct Page — TR)](https://www.losev.org.tr/bagis)
