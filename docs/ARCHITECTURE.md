# Architecture & Technical Specification (v2.0)

This document details the binary wire protocol, ESP32 memory layout, GPU GLSL DSP pipeline, and audio DAC subsystem of **Olimex ESP32-SBC-FabGL Media Streamer v2.0**.

---

## 1. Binary Wire Protocol v2.0 (`FGL2`)

Every control/video packet on both **Wi-Fi TCP (`:5555`)** and **Bluetooth Classic SPP (`FabGL-Streamer`)** starts with a fixed **14-byte little-endian packed header**. In Wi-Fi mode, audio packets travel over a dedicated **UDP port `:5557`** (unfragmented 25 ms datagrams) to eliminate TCP head-of-line blocking behind large video frames:

```c
#pragma pack(push, 1)
struct PacketHeader {
  uint32_t magic;        // 0x324C4746 ('FGL2')
  uint8_t  pkt_type;     // Packet opcode
  uint8_t  flags;        // Subcommand or codec flags
  uint16_t param1;       // Width / sample rate / tile count / control value
  uint16_t param2;       // Height / tile size / sample count
  uint32_t payload_len;  // Bytes following header
};
#pragma pack(pop)
```

### Packet Opcodes

| Opcode | Name | Direction | Description |
|---|---|---|---|
| `0x01` | `PKT_VIDEO_RAW8` | PC → ESP32 | Uncompressed RGB222 (`00BBGGRR`, 1 byte/px, `76,800 B` for `320×240`) |
| `0x02` | `PKT_VIDEO_PACK6` | PC → ESP32 | Lossless 6-bit packed RGB222 (4 px → 3 bytes, `57,600 B`, `-25%`) |
| `0x03` | `PKT_VIDEO_RLE` | PC → ESP32 | PackBits RLE (`<128`: literal `c+1`; `>=128`: repeat `(c-128)+3`) |
| `0x04` | `PKT_VIDEO_DELTA` | PC → ESP32 | Dirty 16×16 tile delta (`param1=count`, `param2=tile_size`, `flags&1`=hybrid RLE) |
| `0x05` | `PKT_VIDEO_HALF_RLE` | PC → ESP32 | Half-res (`160×120`) RLE, decoded & 2×2 pixel-doubled into `320×240` |
| `0x06` | `PKT_VIDEO_HALF_PACK6` | PC → ESP32 | Half-res (`160×120`) 6-bit packed (`14,400 B`), 2×2 pixel-doubled |
| `0x10` | `PKT_AUDIO_PCM8` | PC → ESP32 | Unsigned 8-bit noise-shaped PCM (`param1=sample_rate`) |
| `0x11` | `PKT_AUDIO_ADPCM` | PC → ESP32 | 4-bit Intel/DVI IMA-ADPCM (`param1=rate`, `param2=samples`, 4-byte state hdr) |
| `0x20` | `PKT_CONTROL` | PC → ESP32 | `flags`: `0x01` OSD, `0x02` Res, `0x03` Mode (`0=Wi-Fi, 1=BT`), `0x04` Vol, `0x05` Shift (`0,0` resets center) |
| `0x21` | `PKT_RESET` | PC → ESP32 | Stop streaming, silence DAC cleanly, redraw standby dashboard |
| `0x30` | `PKT_CAPTURE_REQ` | PC → ESP32 | Request exact live VGA hardware framebuffer readback |
| `0x31` | `PKT_CAPTURE_RESP` | ESP32 → PC | Raw RGB222 snapshot (`w×h` bytes, includes live OSD overlay) |
| `0x40` | `PKT_TELEMETRY` | ESP32 → PC | 24-byte live stats sent every 500 ms during playback |

### UDP Auto-Discovery (`:5556`)

Broadcast `FGL_DISCOVER` to UDP port `5556`. In Wi-Fi mode the ESP32 replies with JSON:
```json
{"name":"FabGL-Streamer","ip":"192.168.1.x","port":5555,"mac":"...","mode":"wifi","w":320,"h":240,"ver":"2.0.0"}
```

### USB Serial Control Interface (`115200 baud`)

- `INFO` — single-line JSON device status (mode, IP, RSSI, BT MAC, resolution, SRAM/PSRAM, FPS)
- `MODE WIFI` / `MODE BT` — persists transport mode in NVS (`fgl_cfg`) and reboots
- `SET_WIFI <ssid>\t<pass>` — persists 2.4 GHz credentials in NVS (`fgl_wifi`) and reboots
- `SNAP` — streams live VGA framebuffer bytes over USB (`SNAP_BEGIN <w> <h> <len>\n` + raw RGB222)
- `REBOOT` — clean software restart

---

## 2. Zero-IRAM `StreamVGAController` & Memory Architecture

The ESP32-D0WD-V3 has a strict `IRAM0` code ceiling and limited contiguous DMA-capable internal SRAM. Linking **both** `WiFi`, `BluetoothSerial` (Bluedroid Classic SPP), and stock `fabgl::VGAController` overflowed `iram0_0_seg` by 3,388 bytes because `vgacontroller.cpp.o` alone places **8,389 bytes** of VSync-ISR 2D vector drawing primitives into IRAM.

### Engineering Solutions in v2.0

1. **`StreamVGAController : public fabgl::VGABaseController`**
   - Keeps FabGL's hardware I2S1 DMA VGA signal generation while dead-stripping `vgacontroller.cpp.o`.
   - Frees **8,389 bytes** of IRAM, fitting both Wi-Fi and Bluetooth Classic SPP inside **one unified binary** (`Flash: 50.5%`, `Static RAM: 18.7%`, zero edits to FabGL).
2. **VGA-First Allocation & TV-Safe Modeline**
   - Uses a VESA-exact `31.468 kHz / 60 Hz` DoubleScan modeline (`13.972 MHz`, `444` total clocks, `HFrontPorch=24`, `HSync=52`, `HBackPorch=48`) that prevents left/right clipping on consumer TVs/monitors and allows bidirectional `moveScreen(dx, 0)` centering.
   - Reserves its contiguous `76,800 B` DMA framebuffer **before** starting Bluedroid or Wi-Fi, guaranteeing full `320×240` viewport in **both** modes.
3. **128 KB PSRAM Bluetooth Ring Buffer (`SerialBT.onData`)**
   - Arduino-ESP32's `BluetoothSerial` uses a hardcoded 512-byte `_spp_rx_queue` that silently drops bytes above ~250 kbps.
   - Registering `SerialBT.onData()` bypasses `_spp_rx_queue` entirely and copies raw SPP payloads straight into a lock-free 128 KB PSRAM ring buffer (`g_bt_ring`), achieving **1,035 kbps zero-drop** wireless streaming.
4. **Internal SRAM TCP Bounce Buffer**
   - `readExactSocket()` receives Wi-Fi TCP chunks into a 4 KB internal SRAM bounce buffer before `memcpy` to PSRAM, avoiding slow uncached PSRAM writes inside lwIP and boosting throughput **+18%** (`2.79 → 3.28 Mbps`).
5. **PSRAM Offloading**
   - Backbuffer (`120 KB`), RX packet buffer (`160 KB`), OSD scratch band (`8 KB`), and BT ring buffer (`128 KB`) all live in the 8 MB PSRAM.

### Measured Memory Map (Olimex ESP32-SBC-FabGL Rev B)

| Mode | VGA Viewport | Audio Ring Buffer (Internal SRAM) | Free Internal SRAM (Standby) | Free PSRAM (Standby) |
|---|---|---|---|---|
| **Wi-Fi TCP + UDP `:5557` Audio** | `320×240` 64-color | `32 KB` (1,000 ms @ 32 kHz) | `~40 KB` | `3,797 KB` |
| **Bluetooth Classic SPP** | `320×240` 64-color | `4 KB` (256 ms @ 16 kHz) | `14 KB` (`7–8 KB` streaming) | `3,660 KB` |

---

## 3. GPU Video DSP Pipeline (`desktop/video_dsp.py`)

Compiled via **ModernGL (OpenGL 3.3+)** with an automatic vectorized NumPy fallback:

1. **AMD FidelityFX-style Contrast-Adaptive Sharpening (CAS)**
   - Positive adaptive high-pass filter with local `[min, max]` anti-ringing clamping (fixes the inverted-sign blur present in v1).
2. **True Linear-Light Oklab Color Space**
   - Applies exact `sRGB → Linear → Oklab` before perceptual dithering across luminance `L` and subtle opponent chroma `(a, b)`, then converts back `Oklab → Linear → sRGB` before hardware RGB222 quantization (`00BBGGRR`).
3. **6 Selectable Dithering Algorithms**
   - **Mode 0**: Oklab Bayer 8×8 + Temporal FRC (alternating frame phase)
   - **Mode 1**: Oklab Interleaved Gradient Noise / IGN (Jimenez 2014 — organic filmic texture, zero crosshatch grid)
   - **Mode 2**: Oklab Bayer 8×8 Static (optimal for 16×16 dirty-tile delta compression)
   - **Mode 3**: Bayer 4×4 Retro VGA (classic DOS/arcade look)
   - **Mode 4**: No Dither (nearest RGB222 baseline)
   - **Mode 5**: Serpentine Floyd-Steinberg Error Diffusion (highest still-frame photographic fidelity)

### Fast DMA Scanline Blitter (`x ^ 2` Compensation)

FabGL arranges raw RGB222 bytes in 32-bit DMA words as `[pixel 2, pixel 3, pixel 0, pixel 1]` (`VGA_PIXELINROW(row, X) = row[X ^ 2]`). The ESP32 blitter transforms 4 pixels at a time via a 64-entry precomputed LUT (including HSync/VSync bits):

```cpp
dst32[x >> 2] = (r1 << 24) | (r0 << 16) | (r3 << 8) | r2;
```

Frame capture (`PKT_CAPTURE_REQ` / `SNAP`) reverses this cleanly with `scan[x ^ 2] & 0x3F`.

---

## 4. Precision Audio DSP & DAC (`desktop/audio_dsp.py`, Timer 3)

- **40 MHz Timer 3 Base Clock** (`prescaler = 2`):
  - `32,000 Hz` → `1,250` ticks (**0.000% pitch error**)
  - `16,000 Hz` → `2,500` ticks (**0.000% pitch error**)
  - `44,100 Hz` → `907` ticks (**0.003% error**)
  - `22,050 Hz` → `1,814` ticks (**0.003% error**)
- **Float32 Desktop Processing**: Real-time volume (0–200%), 3-band FFT EQ (Bass/Mid/Treble), DC-offset reduction, and `tanh` soft-limiter compression.
- **TPDF Dither + 1st-Order Error-Feedback Noise Shaping** (state persisted across chunks): pushes 8-bit quantization hiss into less ear-sensitive upper frequencies.
- **Click-Free Underrun Ramping**: When the ring buffer empties, the ISR smoothly ramps `GPIO 25` toward midpoint `128` (`±1` per tick) rather than snapping abruptly.
- **4-bit IMA-ADPCM Path**: 2× smaller than 8-bit PCM (4× vs 16-bit PCM), ideal for Bluetooth Classic SPP and Smooth 2× Wi-Fi streaming.
