# Real Hardware Benchmarks

All measurements below were captured **directly on physical hardware** — zero synthetic or estimated numbers.

## Test Bench Configuration

- **Receiver Board**: Olimex ESP32-SBC-FabGL Rev B (`ESP32-D0WD-V3 rev 3.0`, 240 MHz Dual Core, 4 MB Flash, 8 MB PSRAM)
- **Firmware**: v2.0.0 unified Wi-Fi + Bluetooth Classic SPP (`Flash 50.5%`, `Static RAM 18.7%`)
- **Host PC**: Windows 11/10, Python 3.11.9, **NVIDIA GeForce GTX 1070** (ModernGL OpenGL 3.3.0), FFmpeg 8.1.1
- **Wi-Fi Network**: 2.4 GHz 802.11n (Channel 6, `-24` to `-27 dBm` RSSI)
- **Bluetooth Link**: Classic SPP RFCOMM (native Windows `AF_BLUETOOTH` socket, direct connect)
- **Test Media**: *Big Buck Bunny 60fps 4K* (`3840×2160` AV1 60fps, AAC audio, scene at `02:26`) from Blender Foundation

---

## Pure Wireless Throughput Ceiling

| Transport | Payload Codec | Frame Size | Measured TX FPS | ESP32 FPS | Throughput |
|---|---|---|---|---|---|
| **Wi-Fi 802.11n (v2.0 initial)** | `PACK6` | `57.6 KB` | `6.0 FPS` | `5.9 FPS` | `2,721 kbps` (`2.79 Mbps`) |
| **Wi-Fi 802.11n (v2.0 SRAM RX + HT40)** | `PACK6` | `57.6 KB` | **`7.1 FPS`** | `6.0 FPS` | **`3,202 kbps` (`3.28 Mbps`, +18%)** |
| **Wi-Fi 802.11n (v2.0 initial)** | `RAW8` | `76.8 KB` | `4.8 FPS` | `5.4 FPS` | `2,883 kbps` (`2.95 Mbps`) |
| **Bluetooth Classic SPP (128 KB PSRAM ring)** | `HALF_PACK6` + ADPCM | `14.4 KB` | **`8.70 FPS`** | **`8.66 FPS`** | **`1,035.2 kbps` (`1.01 Mbps`, 0 drops)** |

---

## Live End-to-End Streaming Benchmarks

| Mode / Preset | Output Res | Target FPS | TX FPS | ESP32 FPS | Bitrate | Compression | Audio Mode | Free SRAM | Free PSRAM |
|---|---|---|---|---|---|---|---|---|---|
| **Live Desktop (Delta Tiles)** | `320×240` | `30` | `18.95` | **`23.95`** | **`146.0 kbps`** | **`77.90×`** | WASAPI Ready | `34 KB` | `3,688 KB` |
| **Audio Studio Visualizer** | `320×240` | `20` | `19.19` | **`19.12`** | `1,345.1 kbps` | **`8.56×`** | `44.1 kHz NS-PCM8` | `34 KB` | `3,688 KB` |
| **Wi-Fi Smooth 2× (Native Dither)** | `160×120→320×240` | `24` | `14.96` | **`17.67`** | `1,740.6 kbps` | **`5.16×`** | `22.05 kHz ADPCM` | `42 KB` | `3,650 KB` |
| **Wi-Fi Baseline (No Dither)** | `320×240` | `30` | `10.49` | `10.49` | `1,993.2 kbps` | `3.16×` | `32 kHz NS-PCM8` | `28 KB` | `3,688 KB` |
| **Bluetooth Classic SPP (Smooth 2×)** | `160×120→320×240` | `10` | **`8.70`** | **`8.66`** | `1,035.2 kbps` | **`5.04×`** | `16 kHz ADPCM` | `7 KB` | `3,631 KB` |
| **Wi-Fi Static Bayer 8×8 Turbo** | `320×240` | `60` | `5.85` | `6.48` | `2,063.5 kbps` | `1.70×` | `32 kHz NS-PCM8` | `28 KB` | `3,688 KB` |
| **Wi-Fi Oklab IGN Blue Noise + CAS** | `320×240` | `30` | `5.46` | `6.10` | `2,504.0 kbps` | `1.31×` | `32 kHz NS-PCM8` | `28 KB` | `3,688 KB` |
| **Wi-Fi Oklab Bayer 8×8 + FRC + CAS** | `320×240` | `30` | `4.86` | `5.38` | `2,227.9 kbps` | `1.31×` | `32 kHz NS-PCM8` | `28 KB` | `3,688 KB` |
| **Wi-Fi Floyd-Steinberg (CPU)** | `320×240` | `15` | `0.95` | `1.99` | `442.8 kbps` | `1.29×` | `32 kHz NS-PCM8` | `31 KB` | `3,688 KB` |

*(Note: Full-motion 4K AV1 dithered video generates high spatial entropy where `PACK6` beats RLE/Delta, hitting the ESP32's ~3.28 Mbps lwIP + I2S VGA DMA ceiling. Switching to `160×120→320×240 (Smooth 2×)`, `Audio Visualizer`, or `Live Desktop Delta` immediately scales framerate to **17–24 FPS** with **5–78× compression**.)*

---

## PC-Side DSP & Encoder Micro-Benchmarks

- **ModernGL GPU DSP** (GTX 1070, `320×240`): **~2.9 ms / frame** across all 5 GLSL shader modes (`14.80 ms` total for 5 passes).
- **6-bit Lossless Packer (`pack_rgb222_6bit`)**: **0.51 ms** / frame (`76.8 KB → 57.6 KB`).
- **RLE on Flat / UI Frame**: **1,196 B** (`64×` compression).
- **16×16 Dirty-Tile Delta (`DELTA(4)`)**: **166 B** (`462×` compression).
- **IMA-ADPCM Encoder (`1,067` samples @ 32 kHz)**: **537 B** vs `1,067 B` PCM8 (`1.99×` smaller than 8-bit PCM, **`3.97×`** smaller than 16-bit PCM).
- **1-Click USB Prebuilt Firmware Flash (`esptool @ 921600 baud`)**: **21 s** full write + hash verification (`COM5`).
