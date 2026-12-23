<div align="center">

# 📺 Olimex ESP32-SBC-FabGL Media Streamer

**High-Performance Real-Time Wi-Fi Video & Audio Streaming Platform for ESP32 & VGA**

[![ESP32](https://img.shields.io/badge/Hardware-ESP32--WROVER-red.svg)](https://www.olimex.com/Products/Retro-Computers/ESP32-SBC-FabGL/)
[![VGA Output](https://img.shields.io/badge/Display-VGA%2064--Color%2060Hz-blue.svg)](http://www.fabglib.org/)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/GUI-PySide6%20%2F%20Qt-brightgreen.svg)](https://pypi.org/project/PySide6/)
[![ModernGL](https://img.shields.io/badge/GPU%20DSP-ModernGL%20%2F%20GLSL-orange.svg)](https://github.com/moderngl/moderngl)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

*Stream videos, movies, and live PC desktop captures wirelessly to vintage VGA monitors and CRT displays at rock-solid 30 FPS with synchronous 8-bit DAC audio.*

---

</div>

## 📑 Table of Contents

- [Overview](#-overview)
- [System Architecture](#-system-architecture)
- [Key Features](#-key-features)
- [Hardware Setup & Pinout](#-hardware-setup--pinout)
- [Repository Structure](#-repository-structure)
- [Dual Wi-Fi Configuration Modes](#-dual-wi-fi-configuration-modes)
- [Firmware Installation (ESP32)](#-firmware-installation-esp32)
- [Desktop Client Setup (Python)](#-desktop-client-setup-python)
- [Next-Gen DSP Pipeline Details](#-next-gen-dsp-pipeline-details)
- [Troubleshooting & Low-Level Notes](#-troubleshooting--low-level-notes)
- [Credits & Acknowledgments](#-credits--acknowledgments)

---

## 🌟 Overview

The **Olimex ESP32-SBC-FabGL Media Streamer** is a complete, full-stack embedded multimedia streaming solution. It transforms the [Olimex ESP32-SBC-FabGL Rev B](https://www.olimex.com/Products/Retro-Computers/ESP32-SBC-FabGL/) single-board computer into a wireless VGA media player and second-screen display.

The system consists of two primary components:
1. **ESP32 Firmware (`firmware/olimex_fabgl_streamer`)**: A highly-optimized FreeRTOS dual-core firmware running a zero-copy BSD TCP socket receiver, DMA-synchronized VGA scanline blitter, lockless Top-Right FPS OSD badge, and a direct hardware register DAC audio generator on GPIO 25.
2. **Desktop Streamer GUI (`olimex_streamer.py`)**: A modern desktop application featuring GPU-accelerated GLSL shader processing (**Oklab Perceptual Dithering**, **Contrast-Adaptive Sharpening**, and **Temporal FRC**), audio dynamic range compression, high-performance screen capture, and native hardware FFmpeg decoding.

---

## 🏗 System Architecture

```text
┌────────────────────────────────────────────────────────────────────────┐
│                          PC / DESKTOP STREAMER                         │
│                                                                        │
│   Video File / Desktop Capture                                         │
│        │                                                               │
│   FFmpeg Hardware Decoder (NVDEC / QSV / CPU)                         │
│        │                                                               │
│   ModernGL GLSL GPU DSP Engine                                        │
│   ├─ Contrast-Adaptive Sharpening (CAS Unsharp Filter)                 │
│   ├─ Oklab Perceptual Color Dithering (64-color RGB222)               │
│   └─ Temporal Frame Rate Control (FRC 4096-color modulation)           │
│        │                                                               │
│   Audio Dynamics DSP Engine (tanh Soft-Limiter & Compressor)           │
│        │                                                               │
│   High-Speed BSD TCP Streamer (Paced Chunk Serialization)              │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ Wi-Fi 802.11n (Port 5555)
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                   OLIMEX ESP32-SBC-FabGL RECEIVER                      │
│                                                                        │
│  [Core 0] Network Task (Autonomous BSD Socket TCP Receiver)            │
│       │                                                                │
│       ├─ Audio Packets ────────► Hardware Timer 3 ISR (22.05 kHz)     │
│       │                          └─ RTCIO GPIO 25 Direct DAC (4ns)     │
│       │                                                                │
│       └─ Video Chunks  ────────► DMA Internal SRAM Buffer              │
│                                  └─ Lockless Real-Time FPS OSD Overlay │
│                                  └─ FabGL VGAController writeScreen    │
│                                           │                            │
│                                           ▼                            │
│                                  Standard VGA Monitor (64 Colors, 60Hz)│
└────────────────────────────────────────────────────────────────────────┘
```

---

## ✨ Key Features

### 🎮 ESP32 Firmware
- **Dual-Core FreeRTOS Pipelining**: Core 0 handles low-latency lwIP TCP network ingestion, while Core 1 executes display and audio tasks.
- **Hardware-Rendered Top-Right FPS OSD**: Built-in 8x8 font overlay directly blitted into SRAM scanlines for real-time framerate telemetry without heap allocations or display engine locks.
- **Ultra-Fast 4ns Hardware Register DAC Audio**: Audio played on GPIO 25 via `RTCIO.pad_dac[0].dac` driven by a dedicated Hardware Timer 3 ISR at 22.05 kHz.
- **Overscan Safe-Area Display**: Layout calibrated (`X: 24..296`) to guarantee full visibility on CRTs and vintage flat-panel VGA monitors.
- **Interactive On-Screen Wi-Fi Setup**: Full mouse/keyboard-driven GUI on VGA to scan, connect, and save Wi-Fi credentials into persistent NVS Flash memory.

### 🖥 Python Desktop Application
- **GPU-Accelerated GLSL Video Pipeline**: Real-time shader compilation via ModernGL for sub-3ms frame processing.
- **Oklab Perceptual Color Space Dithering**: Converts RGB to human-vision-calibrated Oklab coordinates for optimal 6-bit (64-color) palette quantization.
- **Contrast-Adaptive Sharpening (CAS)**: Recovers lost edge details from downscaled high-resolution sources.
- **Temporal FRC (Frame Rate Control)**: Dynamically alternates dithering phase between even and odd frames to achieve perceived 4096-color depth.
- **Live Side-by-Side Video Preview**: Compares the original frame with the quantized dithered VGA output in real-time.
- **Seamless Timeline Scrubbing**: Responsive seek slider with worker-thread pipeline restarts.
- **Live Desktop Screen Mirroring**: Capture and broadcast your desktop screen at 30 FPS using `mss`.

---

## 🔌 Hardware Setup & Pinout

### Required Hardware
- **[Olimex ESP32-SBC-FabGL Rev B](https://www.olimex.com/Products/Retro-Computers/ESP32-SBC-FabGL/)** (with ESP32-WROVER 8MB PSRAM)
- Standard VGA Monitor or CRT (DB15 connector)
- Standard 3.5mm Stereo Audio Cable / Speakers
- Micro-USB Cable (Power & UART)
- *(Optional)* PS/2 Keyboard & Mouse for interactive Wi-Fi setup

### Board Pinout Reference

| Function | ESP32 GPIO | Description |
|---|---|---|
| **VGA Red High** | GPIO 22 | Bit 1 (MSB) |
| **VGA Red Low** | GPIO 21 | Bit 0 (LSB) |
| **VGA Green High** | GPIO 19 | Bit 1 (MSB) |
| **VGA Green Low** | GPIO 18 | Bit 0 (LSB) |
| **VGA Blue High** | GPIO 5 | Bit 1 (MSB) |
| **VGA Blue Low** | GPIO 4 | Bit 0 (LSB) |
| **VGA HSync** | GPIO 23 | Horizontal Synchronization |
| **VGA VSync** | GPIO 15 | Vertical Synchronization |
| **Audio DAC Output** | GPIO 25 | Built-in 8-bit DAC Channel 1 |
| **PS/2 Port 0 (Kbd)** | GPIO 32 (CLK), GPIO 33 (DAT) | PS/2 Keyboard Interface |
| **PS/2 Port 1 (Mouse)** | GPIO 26 (CLK), GPIO 27 (DAT) | PS/2 Mouse Interface |

---

## 📁 Repository Structure

```text
FabGL-Media-Streamer/
├── firmware/
│   └── olimex_fabgl_streamer/
│       └── olimex_fabgl_streamer.ino # Dual-Core ESP32 Receiver Firmware
├── olimex_streamer.py                # PySide6 + ModernGL Desktop Streamer
├── sample_media.mp4                  # Sample test video
├── ESP32-SBC-FabGL_Rev_B.pdf         # Official hardware schematics
├── requirements.txt                  # Python dependencies
├── .gitignore                        # Git ignore file
└── README.md                         # Project documentation
```

---

## 🌐 Dual Wi-Fi Configuration Modes

You can connect the board to your local network using either method:

### Mode 1: Interactive On-Screen Wi-Fi Setup GUI (Recommended)
1. Plug a PS/2 Keyboard and/or PS/2 Mouse into the board ports.
2. Power on the board with the VGA monitor connected.
3. The board automatically scans nearby Wi-Fi networks and renders an interactive dialog on the screen.
4. Select your SSID, enter your password, and click **`[ CONNECT ]`**.
5. Credentials are saved permanently to ESP32 Flash memory (**NVS**). Future boots connect automatically in seconds!
6. Press **`F2`** anytime on your PS/2 keyboard to bring back the Wi-Fi configuration menu.

### Mode 2: Hardcoded Wi-Fi Credentials (Headless)
If you do not have PS/2 peripherals, edit `firmware/olimex_fabgl_streamer/olimex_fabgl_streamer.ino`:
```cpp
const char* HARDCODED_WIFI_SSID     = "Your_WiFi_Name";
const char* HARDCODED_WIFI_PASSWORD = "Your_WiFi_Password";
```
Compile and flash the firmware. The device will automatically connect to your network on boot.

---

## ⚡ Firmware Installation (ESP32)

### Method A: Arduino CLI (Fastest)
```bash
arduino-cli compile --fqbn esp32:esp32:esp32wrover:PartitionScheme=huge_app -u -p COM5 firmware/olimex_fabgl_streamer
```

### Method B: Arduino IDE
1. Install the **esp32** board package by Espressif (`v2.0.14` or later).
2. Install the **FabGL** library (`v1.0.9` or later) via Library Manager.
3. Select Board: **ESP32 Wrover Module**.
4. Set Partition Scheme: **Huge APP (3MB No OTA/1MB SPIFFS)**.
5. Set PSRAM: **Enabled**.
6. Select your COM port and click **Upload**.

---

## 💻 Desktop Client Setup (Python)

### 1. Prerequisites
- Python 3.10 or newer
- FFmpeg installed and available in system `PATH` (optional but recommended for broad codec support)
- OpenGL 3.3+ capable GPU (Intel HD 4000+, NVIDIA GeForce, AMD Radeon)

### 2. Installation
Clone the repository and install the dependencies:
```bash
git clone https://github.com/UfkuAcik/FabGL-Media-Streamer.git
cd FabGL-Media-Streamer
pip install -r requirements.txt
```

### 3. Launching
```bash
python olimex_streamer.py
```

1. Enter your board's IP address (displayed on the VGA monitor upon boot).
2. Click **Connect**.
3. Choose **Video File** or **Screen Capture** mode.
4. Click **▶ Play Stream**.

---

## 🔬 Next-Gen DSP Pipeline Details

### 1. Oklab Perceptual Dithering
Standard RGB Euclidean distance quantization produces noticeable color banding in green and dark blue shades because the human eye has non-linear luminance sensitivity. This project converts colors into the **Oklab** color space ($L, a, b$), computes perceptual distances, and applies an 8x8 Bayer threshold matrix to achieve smooth gradients on 64-color RGB222 displays.

### 2. Contrast-Adaptive Sharpening (CAS)
When downscaling 4K or 1080p content to QVGA (320x240), fine high-frequency details (text, textures, edges) are softened. The GPU CAS shader analyzes 3x3 pixel neighborhoods and selectively sharpens edges without amplifying dither noise.

### 3. Temporal FRC (Frame Rate Control)
By inverting the dithering phase on alternating frames at 60Hz/30Hz, the viewer's persistence of vision blends complementary pixel states, expanding the perceived color palette from **64 native hardware colors to over 4,096 shades**.

### 4. Audio Dynamics Compressor & Soft-Limiter
ESP32 8-bit DACs are susceptible to harsh clipping distortion when audio peaks reach saturation levels. The client audio engine applies a non-linear `tanh` transfer curve:
$$\text{Sample}_{\text{out}} = \tanh(1.2 \times \text{Sample}_{\text{in}}) \times 0.95$$
This simultaneously boosts quiet dialogue and softly compresses loud explosions, delivering distortion-free audio.

---

## 🛠 Troubleshooting & Low-Level Notes

- **VGA ViewPort Allocation**: FabGL requires contiguous internal SRAM for DMA line buffers. The audio buffer is tuned to 4 KB to leave ~262 KB of free SRAM, ensuring a full 320x240 viewport without clipping.
- **Hardware Timer Conflict**: FabGL uses Timer 0 internally for horizontal/vertical sync. The audio DAC is isolated to **Timer 3**, preventing sync loss and register collisions.
- **Audio Pin**: Audio output is exclusively on **GPIO 25** (DAC Channel 1). Ensure your 3.5mm jack or amplifier is wired to GPIO 25 and GND.
- **Firewall**: Ensure port **5555 (TCP)** is allowed through your PC's local firewall.

---

## 📜 Credits & Acknowledgments

- **[FabGL](http://www.fabglib.org/)** by **Fabrizio Di Vittorio** — Extraordinary display and audio library for the ESP32.
- **[Olimex](https://www.olimex.com/)** — Creator of the ESP32-SBC-FabGL open-source hardware board.
- **[ModernGL](https://github.com/moderngl/moderngl)** — High-performance OpenGL binding for Python.
- Developed with ❤️ by **[UfkuAcik](https://github.com/UfkuAcik)**.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).

---

## Support / Donate

Enjoying this project? Instead of buying me a coffee, please consider supporting LÖSEV (Foundation for Children with Leukemia) with a donation.

- [Donate to LÖSEV (English)](https://www.losev.org.tr/v6/en)
- [Donate to LÖSEV (Direct Page — TR)](https://www.losev.org.tr/bagis)
