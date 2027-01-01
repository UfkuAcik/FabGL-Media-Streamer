/*
 * Olimex ESP32-SBC-FabGL Media Receiver Firmware
 * ==============================================
 * Dual-Transport High-Performance VGA & DAC Audio Receiver
 *   - Wi-Fi Mode   : TCP :5555 (TCP_NODELAY) + UDP Audio :5557 + UDP Discovery :5556
 *   - BT Classic   : BluetoothSerial SPP ("FabGL-Receiver")
 *   - Video Codecs : RAW8, 6-bit PACK6, PackBits RLE, 16x16 Delta Tiles,
 *                    Half-Res (160x120) 2x2 Doubled RLE/PACK6
 *   - Audio Engine : Hardware Timer 3 (40 MHz base) -> GPIO25 Direct DAC
 *                    8-bit Noise-Shaped PCM + 4-bit IMA-ADPCM (4:1)
 *                    Silent auto-sleep DAC (GPIO 25 = 0V when idle)
 *   - Live Capture : PKT_CAPTURE_REQ (Network) & SNAP (USB Serial)
 *   - USB Control  : INFO, MODE WIFI/BT, SET_WIFI, SET_RES, SHIFT, SNAP, REBOOT
 *   - Resolutions  : 320x240 @ 60Hz (TV-Safe VESA DoubleScan)
 *
 * Hardware: Olimex ESP32-SBC-FabGL Rev B (ESP32-D0WD-V3, 4MB Flash, 8MB PSRAM)
 */

#include <Arduino.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include "BluetoothSerial.h"
#include "esp_bt.h"
#include "esp_bt_device.h"
#include "esp_wifi.h"
#include "esp_heap_caps.h"
#include "driver/dac.h"
#include "driver/gpio.h"
#include "soc/rtc_io_reg.h"
#include "soc/rtc_io_struct.h"
#include "soc/sens_reg.h"
#include "soc/sens_struct.h"
#include "fabgl.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "lwip/sockets.h"
#include "lwip/netdb.h"

// Optional hardcoded Wi-Fi fallback (leave as defaults to use NVS / PS/2 / USB config)
static const char* HARDCODED_WIFI_SSID     = "";
static const char* HARDCODED_WIFI_PASSWORD = "";

// Hardware Pin Definitions (Olimex ESP32-SBC-FabGL Rev B)
#define PIN_RED_0    GPIO_NUM_21
#define PIN_RED_1    GPIO_NUM_22
#define PIN_GREEN_0  GPIO_NUM_18
#define PIN_GREEN_1  GPIO_NUM_19
#define PIN_BLUE_0   GPIO_NUM_4
#define PIN_BLUE_1   GPIO_NUM_5
#define PIN_HSYNC    GPIO_NUM_23
#define PIN_VSYNC    GPIO_NUM_15
#define PIN_AUDIO    GPIO_NUM_25

static const uint16_t TCP_STREAM_PORT   = 5555;
static const uint16_t UDP_DISCOVER_PORT = 5556;
static const uint16_t UDP_AUDIO_PORT    = 5557;
static const char*    BT_DEVICE_NAME    = "FabGL-Receiver";
static const char*    FW_VERSION        = "1.0";
static const int      DEFAULT_SCREEN_OX = -12; // Step -6 (-12 px) symmetric VESA porches

// TV-safe VESA-exact 31.468 kHz / 60 Hz DoubleScan modeline (444 total clocks, 32-bit DMA aligned)
// HFrontPorch=24, HSync=52, HBackPorch=48 -> moveScreen(dx, 0) works cleanly in BOTH directions.
static const char* QVGA_SAFE_MODELINE =
    "\"320x240@60Hz\" 13.972 320 344 396 444 240 245 246 262 -HSync -VSync DoubleScan";

// Binary Protocol ('FGL2')
#define PROTOCOL_MAGIC        0x324C4746UL

#define PKT_VIDEO_RAW8        0x01
#define PKT_VIDEO_PACK6       0x02
#define PKT_VIDEO_RLE         0x03
#define PKT_VIDEO_DELTA       0x04
#define PKT_VIDEO_HALF_RLE    0x05
#define PKT_VIDEO_HALF_PACK6  0x06

#define PKT_AUDIO_PCM8        0x10
#define PKT_AUDIO_ADPCM       0x11

#define PKT_CONTROL           0x20
#define PKT_RESET             0x21

#define CTRL_SET_OSD          0x01
#define CTRL_SET_RES          0x02
#define CTRL_SET_MODE         0x03
#define CTRL_SET_VOLUME       0x04
#define CTRL_MOVE_SCREEN      0x05

#define PKT_CAPTURE_REQ       0x30
#define PKT_CAPTURE_RESP      0x31
#define PKT_TELEMETRY         0x40

#define MODE_WIFI             0
#define MODE_BT               1

#define MAX_FB_WIDTH          400
#define MAX_FB_HEIGHT         300
#define MAX_FB_SIZE           (MAX_FB_WIDTH * MAX_FB_HEIGHT)  // 120,000 bytes
#define RX_BUF_SIZE           (160 * 1024)

#pragma pack(push, 1)
struct PacketHeader {
  uint32_t magic;
  uint8_t  pkt_type;
  uint8_t  flags;
  uint16_t param1;
  uint16_t param2;
  uint32_t payload_len;
};

struct TelemetryPayload {
  float    real_fps;
  uint16_t width;
  uint16_t height;
  uint16_t audio_fill_pct;
  uint16_t free_heap_kb;
  uint16_t free_psram_kb;
  int16_t  wifi_rssi;
  uint8_t  transport_mode;
  uint8_t  flags;
  uint32_t frames_rendered;
  uint16_t reserved;
};
#pragma pack(pop)

// Lightweight VGABaseController subclass that omits VGAController's 8.3 KB IRAM
// vector primitive engine / VSync ISR, allowing Wi-Fi + Bluetooth Classic SPP
// to coexist comfortably in a single ESP32 firmware binary.
class StreamVGAController : public fabgl::VGABaseController {
public:
  using fabgl::VGABaseController::setResolution;
  void setResolution(fabgl::VGATimings const& timings, int viewPortWidth = -1,
                     int viewPortHeight = -1, bool doubleBuffered = false) override {
    fabgl::VGABaseController::setResolution(timings, viewPortWidth, viewPortHeight, doubleBuffered);
    for (int i = 0; i < m_viewPortHeight; ++i)
      fill(m_viewPort[i], 0, m_viewPortWidth, 0, 0, 0, false, false);
    startGPIOStream();
  }
  fabgl::NativePixelFormat nativePixelFormat() override { return fabgl::NativePixelFormat::SBGR2222; }
  void readScreen(fabgl::Rect const&, fabgl::RGB888*) override {}
  void suspendBackgroundPrimitiveExecution() override {}
  void resumeBackgroundPrimitiveExecution() override {}
protected:
  void allocateViewPort() override { fabgl::VGABaseController::allocateViewPort(MALLOC_CAP_DMA, m_viewPortWidth); }
  void onSetupDMABuffer(lldesc_t volatile*, bool, int, bool, int) override {}
  void setPixelAt(fabgl::PixelDesc const&, fabgl::Rect&) override {}
  void absDrawLine(int, int, int, int, fabgl::RGB888) override {}
  void rawFillRow(int, int, int, fabgl::RGB888) override {}
  void drawEllipse(fabgl::Size const&, fabgl::Rect&) override {}
  void clear(fabgl::Rect&) override {}
  void VScroll(int, fabgl::Rect&) override {}
  void HScroll(int, fabgl::Rect&) override {}
  void drawGlyph(fabgl::Glyph const&, fabgl::GlyphOptions, fabgl::RGB888, fabgl::RGB888, fabgl::Rect&) override {}
  void invertRect(fabgl::Rect const&, fabgl::Rect&) override {}
  void swapFGBG(fabgl::Rect const&, fabgl::Rect&) override {}
  void copyRect(fabgl::Rect const&, fabgl::Rect&) override {}
  int getBitmapSavePixelSize() override { return 1; }
  void rawDrawBitmap_Native(int, int, fabgl::Bitmap const*, int, int, int, int) override {}
  void rawDrawBitmap_Mask(int, int, fabgl::Bitmap const*, void*, int, int, int, int) override {}
  void rawDrawBitmap_RGBA2222(int, int, fabgl::Bitmap const*, void*, int, int, int, int) override {}
  void rawDrawBitmap_RGBA8888(int, int, fabgl::Bitmap const*, void*, int, int, int, int) override {}
};

// Global controllers & synchronization
static StreamVGAController* DisplayController = nullptr;
static fabgl::PS2Controller  PS2Controller;
static Preferences           g_prefs;
static BluetoothSerial       SerialBT;
static WiFiUDP               g_udp;
static SemaphoreHandle_t     g_vga_mutex        = nullptr;
static SemaphoreHandle_t     g_tx_mutex         = nullptr;
static SemaphoreHandle_t     g_audio_prod_mutex = nullptr;

// PSRAM buffers (preserves internal SRAM for Wi-Fi / BT / VGA DMA!)
static uint8_t* g_back_fb     = nullptr;
static uint8_t* g_rx_buf      = nullptr;
static uint8_t* g_osd_band    = nullptr;
static uint8_t* g_sram_bounce = nullptr; // Allocated only in Wi-Fi mode (saves 4KB in BT)

// 128 KB PSRAM lock-free ring buffer for BluetoothSerial::onData()
// Completely bypasses ESP32 Arduino's 512-byte _spp_rx_queue overflow bug!
#define BT_RING_SIZE (128 * 1024)
#define BT_RING_MASK (BT_RING_SIZE - 1)
static uint8_t*          g_bt_ring = nullptr;
static volatile uint32_t g_bt_head = 0;
static volatile uint32_t g_bt_tail = 0;

static void onBtSppData(const uint8_t* data, size_t len) {
  if (!g_bt_ring || len == 0) return;
  uint32_t h = g_bt_head;
  uint32_t t = g_bt_tail;
  uint32_t free_space = BT_RING_SIZE - 1 - ((h - t) & BT_RING_MASK);
  if (len > free_space) len = free_space;
  size_t first = BT_RING_SIZE - h;
  if (first > len) first = len;
  memcpy(g_bt_ring + h, data, first);
  if (len > first) {
    memcpy(g_bt_ring, data + first, len - first);
  }
  g_bt_head = (h + (uint32_t)len) & BT_RING_MASK;
}

// Hardware RGB222 -> VGA raw pixel LUT (includes HVSync bits)
static uint8_t  g_rgb222_to_raw[64];

// Active display & transport state
static volatile int      g_fb_width         = 320;
static volatile int      g_fb_height        = 240;
static volatile int      g_screen_ox        = DEFAULT_SCREEN_OX; // Default step -6 (-12 px)
static volatile int      g_screen_oy        = 0;
static volatile uint8_t  g_transport_mode   = MODE_WIFI;
static volatile bool     g_osd_enabled      = true;
static volatile int      g_audio_vol_scale  = 256; // 0..256 (1.0 = 256)
static volatile bool     g_is_streaming     = false;
static volatile bool     g_client_connected = false;
static volatile bool     g_in_setup_menu    = false;
static volatile bool     g_dashboard_dirty  = true;
static volatile bool     g_res_change_req   = false;
static volatile int      g_req_width        = 320;
static volatile int      g_req_height       = 240;

static String g_client_label = "";
static String g_wifi_ssid    = "";
static String g_wifi_pass    = "";
static String g_bt_mac_str   = "";

static volatile uint32_t g_frames_total = 0;
static volatile float    g_real_fps     = 0.0f;
static uint32_t g_fps_window_start      = 0;
static uint32_t g_fps_window_frames     = 0;
static uint32_t g_last_telemetry_ms     = 0;

enum DacPowerState : uint8_t {
  DAC_IDLE_OFF  = 0,
  DAC_RAMP_UP   = 1,
  DAC_ACTIVE    = 2,
  DAC_RAMP_DOWN = 3
};

// Stage-1 64 KB PSRAM Audio FIFO for Bluetooth Classic SPP mode
// Absorbs large RFCOMM video frame bursts so the 4 KB SRAM ISR ring never starves!
#define BT_AUDIO_PSRAM_SIZE (64 * 1024)
#define BT_AUDIO_PSRAM_MASK (BT_AUDIO_PSRAM_SIZE - 1)
static uint8_t*          g_bt_audio_psram   = nullptr;
static volatile uint32_t g_bt_audio_head    = 0;
static volatile uint32_t g_bt_audio_tail    = 0;

// Lock-free Internal SRAM Audio Ring Buffer
static uint8_t*          g_audio_buf        = nullptr;
static uint32_t          g_audio_buf_size   = 0;
static volatile uint32_t g_audio_head       = 0;
static volatile uint32_t g_audio_tail       = 0;
static volatile uint8_t  g_last_dac_val     = 0;
static volatile uint8_t  g_dac_state        = DAC_IDLE_OFF;
static volatile uint32_t g_dac_idle_ticks   = 0;
static volatile bool     g_dac_need_disable = false;
static volatile uint8_t  g_dac_ramp_div     = 0;
static hw_timer_t*       g_audio_hw_timer   = nullptr;
static volatile uint32_t g_audio_rate       = 0;
static volatile uint32_t g_audio_isr_ticks  = 0;
static volatile uint32_t g_audio_played     = 0;
static volatile uint32_t g_audio_underruns  = 0;
static volatile bool     g_audio_was_empty  = true;
static volatile uint8_t  g_dac_min          = 255;
static volatile uint8_t  g_dac_max          = 0;

// IMA-ADPCM standard tables
static const int16_t IMA_STEP_TABLE[89] = {
  7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
  19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
  50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
  130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
  337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
  876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
  2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
  5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
  15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
};

static const int8_t IMA_INDEX_TABLE[16] = {
  -1, -1, -1, -1, 2, 4, 6, 8,
  -1, -1, -1, -1, 2, 4, 6, 8
};

// Active socket for Wi-Fi TX replies (telemetry / capture)
static volatile int g_active_tcp_sock = -1;

// Forward declarations
void drawStandbyDashboard();
void runInteractiveSetupMenu();
bool applyResolution(int w, int h);

// -----------------------------------------------------------------------------
// NVS Configuration Helpers
// -----------------------------------------------------------------------------
static void loadConfig() {
  g_prefs.begin("fgl_cfg", true);
  g_transport_mode = g_prefs.getUChar("mode", MODE_WIFI);
  int w = g_prefs.getInt("width", 320);
  int h = g_prefs.getInt("height", 240);
  g_screen_ox = g_prefs.getInt("scr_ox3", DEFAULT_SCREEN_OX);
  g_screen_oy = g_prefs.getInt("scr_oy3", 0);
  g_prefs.end();
  if (g_screen_ox < -32) g_screen_ox = -32;
  if (g_screen_ox > 16) g_screen_ox = 16;
  if (g_screen_oy < -16) g_screen_oy = -16;
  if (g_screen_oy > 16) g_screen_oy = 16;

  if (g_transport_mode != MODE_WIFI && g_transport_mode != MODE_BT) {
    g_transport_mode = MODE_WIFI;
  }
  if ((w == 400 && h == 300) || (w == 320 && h == 240)) {
    g_fb_width = w;
    g_fb_height = h;
  }

  if (strlen(HARDCODED_WIFI_SSID) > 0) {
    g_wifi_ssid = HARDCODED_WIFI_SSID;
    g_wifi_pass = HARDCODED_WIFI_PASSWORD;
  } else {
    g_prefs.begin("fgl_wifi", true);
    g_wifi_ssid = g_prefs.getString("ssid", "");
    g_wifi_pass = g_prefs.getString("pass", "");
    g_prefs.end();
  }
}

static void saveModeToNVS(uint8_t mode) {
  g_prefs.begin("fgl_cfg", false);
  g_prefs.putUChar("mode", mode);
  g_prefs.end();
}

static void saveResToNVS(int w, int h) {
  g_prefs.begin("fgl_cfg", false);
  g_prefs.putInt("width", w);
  g_prefs.putInt("height", h);
  g_prefs.end();
}

static void saveScreenOffsetToNVS(int ox, int oy) {
  g_prefs.begin("fgl_cfg", false);
  g_prefs.putInt("scr_ox3", ox);
  g_prefs.putInt("scr_oy3", oy);
  g_prefs.end();
}

static void setScreenOffset(int target_ox, int target_oy) {
  if (target_ox < -32) target_ox = -32;
  if (target_ox > 16) target_ox = 16;
  if (target_oy < -16) target_oy = -16;
  if (target_oy > 16) target_oy = 16;
  int adx = target_ox - g_screen_ox;
  int ady = target_oy - g_screen_oy;
  g_screen_ox = target_ox;
  g_screen_oy = target_oy;
  saveScreenOffsetToNVS(target_ox, target_oy);
  if (DisplayController && (adx != 0 || ady != 0)) {
    xSemaphoreTake(g_vga_mutex, portMAX_DELAY);
    DisplayController->moveScreen(adx, ady);
    xSemaphoreGive(g_vga_mutex);
  }
}

static void shiftScreen(int dx, int dy) {
  setScreenOffset(g_screen_ox + dx, g_screen_oy + dy);
}

static void saveWiFiToNVS(const String& ssid, const String& pass) {
  g_prefs.begin("fgl_wifi", false);
  g_prefs.putString("ssid", ssid);
  g_prefs.putString("pass", pass);
  g_prefs.end();
  g_wifi_ssid = ssid;
  g_wifi_pass = pass;
}

// -----------------------------------------------------------------------------
// Precision Audio Engine: Timer 3 (40 MHz base) -> Direct Register DAC GPIO 25
// -----------------------------------------------------------------------------
static inline void IRAM_ATTR writeDirectDAC(uint8_t val) {
  RTCIO.pad_dac[0].dac = val;
}

static void sleepAudioDACPin() {
  g_dac_need_disable = false;
  dac_output_disable(DAC_CHANNEL_1);
  gpio_reset_pin(PIN_AUDIO);
  gpio_set_direction(PIN_AUDIO, GPIO_MODE_OUTPUT);
  gpio_set_level(PIN_AUDIO, 0);
}

static void wakeAudioDAC() {
  g_dac_idle_ticks = 0;
  g_dac_need_disable = false;
  if (g_dac_state == DAC_IDLE_OFF || g_dac_state == DAC_RAMP_DOWN) {
    gpio_reset_pin(PIN_AUDIO);
    dac_output_enable(DAC_CHANNEL_1);
    dac_output_voltage(DAC_CHANNEL_1, g_last_dac_val);
    CLEAR_PERI_REG_MASK(SENS_SAR_DAC_CTRL1_REG, SENS_SW_TONE_EN);
    CLEAR_PERI_REG_MASK(SENS_SAR_DAC_CTRL2_REG, SENS_DAC_CW_EN1_M);
    g_dac_state = DAC_RAMP_UP;
  }
}

void IRAM_ATTR onAudioTimerISR() {
  g_audio_isr_ticks++;
  uint8_t state = g_dac_state;
  if (state == DAC_IDLE_OFF) {
    return;
  }

  if (state == DAC_RAMP_UP) {
    uint8_t v = g_last_dac_val;
    if (v < 128) v++;
    g_last_dac_val = v;
    writeDirectDAC(v);
    if (v >= 128) {
      g_dac_state = DAC_ACTIVE;
      g_dac_idle_ticks = 0;
    }
    return;
  }

  if (state == DAC_RAMP_DOWN) {
    if (((++g_dac_ramp_div) & 1) == 0) {
      uint8_t v = g_last_dac_val;
      if (v > 0) {
        v--;
        g_last_dac_val = v;
        writeDirectDAC(v);
      }
      if (v == 0) {
        g_dac_state = DAC_IDLE_OFF;
        g_dac_need_disable = true;
      }
    }
    return;
  }

  // DAC_ACTIVE
  uint32_t h = g_audio_head;
  uint32_t t = g_audio_tail;
  uint8_t out_val;

  if (h != t && g_audio_buf != nullptr) {
    out_val = g_audio_buf[t];
    t++;
    if (t >= g_audio_buf_size) t = 0;
    g_audio_tail = t;
    g_last_dac_val = out_val;
    g_audio_played++;
    g_audio_was_empty = false;
    g_dac_idle_ticks = 0;
    if (out_val < g_dac_min) g_dac_min = out_val;
    if (out_val > g_dac_max) g_dac_max = out_val;
    writeDirectDAC(out_val);
  } else {
    if (g_is_streaming && !g_audio_was_empty) {
      g_audio_underruns++;
      g_audio_was_empty = true;
    }
    // Click-free smooth ramp to midpoint 128 on brief underrun
    uint8_t prev = g_last_dac_val;
    if (prev > 128) prev--;
    else if (prev < 128) prev++;
    g_last_dac_val = prev;
    writeDirectDAC(prev);
    // Auto-sleep DAC after ~330 ms of silence to eliminate BT/Wi-Fi RF idle dip noise
    g_dac_idle_ticks++;
    uint32_t sr = g_audio_rate;
    if (sr < 8000) sr = 22050;
    if (g_dac_idle_ticks > (sr / 3)) {
      g_dac_state = DAC_RAMP_DOWN;
      g_dac_ramp_div = 0;
    }
  }
}

static void initAudioBuffer(uint32_t preferred_bytes) {
  if (g_audio_buf) return;
  g_audio_buf = (uint8_t*)heap_caps_malloc(preferred_bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (g_audio_buf) {
    g_audio_buf_size = preferred_bytes;
  } else if (preferred_bytes > 24576 &&
             (g_audio_buf = (uint8_t*)heap_caps_malloc(24576, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)) != nullptr) {
    g_audio_buf_size = 24576;
  } else {
    uint32_t fallback = 12288;
    g_audio_buf = (uint8_t*)heap_caps_malloc(fallback, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (g_audio_buf) {
      g_audio_buf_size = fallback;
    } else {
      g_audio_buf_size = 0;
    }
  }
  if (g_audio_buf) {
    memset(g_audio_buf, 128, g_audio_buf_size);
  }
}

static void initAudioDAC(uint32_t sampleRate) {
  if (sampleRate < 8000 || sampleRate > 48000) sampleRate = 22050;
  if (g_audio_rate == sampleRate && g_audio_hw_timer != nullptr) return;

  // Prescaler 2 -> 80 MHz / 2 = 40 MHz timer clock for sub-0.01% pitch accuracy!
  uint64_t ticks = (40000000ULL + (sampleRate / 2)) / sampleRate;
  if (ticks < 800) ticks = 800; // cap at 50 kHz

  if (g_audio_hw_timer == nullptr) {
    // Full Timer 3 initialization happens ONCE (safely on Core 1 in setup()).
    // Keep DAC powered OFF and GPIO 25 held at 0V until audio actually arrives!
    g_last_dac_val = 0;
    g_dac_state = DAC_IDLE_OFF;
    sleepAudioDACPin();
    g_audio_rate = sampleRate;
    g_audio_hw_timer = timerBegin(3, 2, true);
    timerAttachInterrupt(g_audio_hw_timer, &onAudioTimerISR, true);
    timerAlarmWrite(g_audio_hw_timer, ticks, true);
    timerAlarmEnable(g_audio_hw_timer);
  } else {
    // Subsequent rate changes from Core 0 update ONLY the alarm period (cross-core safe!).
    g_audio_rate = sampleRate;
    timerAlarmWrite(g_audio_hw_timer, ticks, true);
  }
}

static void pumpBtAudioToSramLocked() {
  if (!g_bt_audio_psram || !g_audio_buf || g_audio_buf_size == 0) return;
  uint32_t ph = g_bt_audio_head;
  uint32_t pt = g_bt_audio_tail;
  uint32_t sh = g_audio_head;
  bool moved = false;
  while (pt != ph) {
    uint32_t next = sh + 1;
    if (next >= g_audio_buf_size) next = 0;
    if (next == g_audio_tail) break;
    g_audio_buf[sh] = g_bt_audio_psram[pt];
    sh = next;
    pt = (pt + 1) & BT_AUDIO_PSRAM_MASK;
    moved = true;
  }
  if (moved) {
    __sync_synchronize();
    g_audio_head = sh;
    g_bt_audio_tail = pt;
  }
}

static void pumpBtAudioToSram() {
  if (!g_bt_audio_psram || g_bt_audio_head == g_bt_audio_tail) return;
  if (g_audio_prod_mutex && xSemaphoreTake(g_audio_prod_mutex, pdMS_TO_TICKS(2)) == pdTRUE) {
    pumpBtAudioToSramLocked();
    xSemaphoreGive(g_audio_prod_mutex);
  }
}

static inline uint16_t getAudioFillPercent() {
  if (!g_audio_buf || g_audio_buf_size == 0) return 0;
  uint32_t sh = g_audio_head;
  uint32_t st = g_audio_tail;
  uint32_t sram_used = (sh >= st) ? (sh - st) : (g_audio_buf_size - st + sh);
  if (g_bt_audio_psram) {
    uint32_t ph = g_bt_audio_head;
    uint32_t pt = g_bt_audio_tail;
    uint32_t psram_used = (ph - pt) & BT_AUDIO_PSRAM_MASK;
    uint32_t pct = ((sram_used + psram_used) * 100UL) / 16384UL; // 16 KB = ~1024 ms @ 16 kHz
    return (uint16_t)(pct > 100 ? 100 : pct);
  }
  return (uint16_t)((sram_used * 100UL) / g_audio_buf_size);
}

static inline void pushAudioSample(uint8_t s) {
  if (!g_audio_buf || g_audio_buf_size == 0) return;
  int vol = g_audio_vol_scale;
  if (vol != 256) {
    int centered = ((int)s - 128) * vol;
    int out = (centered >> 8) + 128;
    if (out < 0) out = 0;
    else if (out > 255) out = 255;
    s = (uint8_t)out;
  }
  if (g_bt_audio_psram) {
    uint32_t ph = g_bt_audio_head;
    uint32_t next = (ph + 1) & BT_AUDIO_PSRAM_MASK;
    if (next != g_bt_audio_tail) {
      g_bt_audio_psram[ph] = s;
      __sync_synchronize();
      g_bt_audio_head = next;
    }
    return;
  }
  uint32_t h = g_audio_head;
  uint32_t next = h + 1;
  if (next >= g_audio_buf_size) next = 0;
  // Avoid overwriting unread sample (drop newest instead of tearing tail pointer)
  if (next != g_audio_tail) {
    g_audio_buf[h] = s;
    __sync_synchronize();
    g_audio_head = next;
  }
}

static void pushAudioPCM8(const uint8_t* data, size_t len) {
  if (!g_audio_buf || len == 0) return;
  if (g_audio_prod_mutex) xSemaphoreTake(g_audio_prod_mutex, portMAX_DELAY);
  wakeAudioDAC();
  for (size_t i = 0; i < len; ++i) {
    pushAudioSample(data[i]);
  }
  if (g_bt_audio_psram) pumpBtAudioToSramLocked();
  if (g_audio_prod_mutex) xSemaphoreGive(g_audio_prod_mutex);
}

static void decodeAndPushADPCM(const uint8_t* payload, size_t len, uint16_t sample_count) {
  if (len < 4 || sample_count == 0 || !g_audio_buf) return;
  if (g_audio_prod_mutex) xSemaphoreTake(g_audio_prod_mutex, portMAX_DELAY);
  wakeAudioDAC();
  int32_t predictor = (int16_t)(payload[0] | (payload[1] << 8));
  int8_t  index     = (int8_t)payload[2];
  if (index < 0) index = 0;
  if (index > 88) index = 88;

  pushAudioSample((uint8_t)((predictor + 32768) >> 8));

  uint16_t produced = 1;
  const uint8_t* nib_ptr = payload + 4;
  size_t rem_bytes = len - 4;

  for (size_t i = 0; i < rem_bytes && produced < sample_count; ++i) {
    uint8_t packed = nib_ptr[i];
    for (int half = 0; half < 2 && produced < sample_count; ++half) {
      uint8_t code = (half == 0) ? (packed & 0x0F) : ((packed >> 4) & 0x0F);
      int32_t step = IMA_STEP_TABLE[index];
      int32_t vpdiff = step >> 3;
      if (code & 4) vpdiff += step;
      if (code & 2) vpdiff += step >> 1;
      if (code & 1) vpdiff += step >> 2;
      if (code & 8) predictor -= vpdiff;
      else          predictor += vpdiff;
      if (predictor > 32767) predictor = 32767;
      else if (predictor < -32768) predictor = -32768;
      index += IMA_INDEX_TABLE[code];
      if (index < 0) index = 0;
      else if (index > 88) index = 88;
      pushAudioSample((uint8_t)((predictor + 32768) >> 8));
      produced++;
    }
  }
  if (g_bt_audio_psram) pumpBtAudioToSramLocked();
  if (g_audio_prod_mutex) xSemaphoreGive(g_audio_prod_mutex);
}

// -----------------------------------------------------------------------------
// Fast LUT-Based VGA Blitter & Live Framebuffer Capture
// -----------------------------------------------------------------------------
static void rebuildColorLUT() {
  if (!DisplayController) return;
  for (int i = 0; i < 64; ++i) {
    uint8_t r = i & 0x03;
    uint8_t g = (i >> 2) & 0x03;
    uint8_t b = (i >> 4) & 0x03;
    g_rgb222_to_raw[i] = DisplayController->createRawPixel(fabgl::RGB222(r, g, b));
  }
}

bool applyResolution(int w, int h) {
  if (!DisplayController) return false;
  // 320x240 QVGA is the rock-solid native DMA viewport alongside Wi-Fi/BT + audio buffers.
  // Calling FabGL setResolution() repeatedly after boot fragments internal DMA SRAM.
  static bool vga_initialized = false;
  if (vga_initialized) {
    return (g_fb_width == 320 && g_fb_height == 240);
  }

  xSemaphoreTake(g_vga_mutex, portMAX_DELAY);
  DisplayController->setResolution(QVGA_SAFE_MODELINE);
  if (g_screen_ox != 0 || g_screen_oy != 0) {
    DisplayController->moveScreen(g_screen_ox, g_screen_oy);
  }
  g_fb_width = DisplayController->getViewPortWidth();
  g_fb_height = DisplayController->getViewPortHeight();
  rebuildColorLUT();
  if (g_back_fb) {
    memset(g_back_fb, 0, MAX_FB_SIZE);
  }
  g_dashboard_dirty = true;
  vga_initialized = true;
  xSemaphoreGive(g_vga_mutex);

  saveResToNVS(g_fb_width, g_fb_height);
  return (w == 320 && h == 240);
}

static void overlayOsdBadge(uint8_t* fb, int w, int h, const char* text) {
  int len = strlen(text);
  int box_w = len * 6 + 10;
  int box_h = 12;
  int x1 = w - box_w - 14; // Safe-area inset prevents right-edge monitor overscan clipping
  int y1 = 6;
  int x2 = x1 + box_w;
  int y2 = y1 + box_h;
  if (x1 < 0 || y2 >= h) return;

  // Dark backdrop with cyan border (RGB222: cyan = (3<<4)|(3<<2)|0 = 0x3C)
  for (int y = y1; y <= y2; ++y) {
    uint8_t* row = fb + y * w;
    for (int x = x1; x <= x2; ++x) {
      if (y == y1 || y == y2 || x == x1 || x == x2) {
        row[x] = 0x3C; // cyan border
      } else {
        row[x] = 0x00; // black fill
      }
    }
  }

  // Draw crisp compact 5x7 glyphs using FabGL FONT_8x8 (cropped cols 0..5)
  const uint8_t* font_data = fabgl::FONT_8x8.data;
  if (!font_data) return;
  int cx = x1 + 5;
  int cy = y1 + 3;
  while (*text && cx + 6 <= x2) {
    uint8_t ch = (uint8_t)*text++;
    const uint8_t* glyph = font_data + (ch * 8);
    for (int r = 0; r < 8 && (cy + r) < y2; ++r) {
      uint8_t bits = glyph[r];
      for (int c = 0; c < 6; ++c) {
        if (bits & (0x80 >> c)) {
          fb[(cy + r) * w + cx + c] = 0x3F; // pure white
        }
      }
    }
    cx += 6;
  }
}

static void blitBackbufferToVGA(bool show_osd = true) {
  if (!DisplayController || !g_back_fb || (g_in_setup_menu && show_osd)) return;
  if (xSemaphoreTake(g_vga_mutex, pdMS_TO_TICKS(20)) != pdTRUE) return;

  int w = g_fb_width;
  int h = g_fb_height;
  int vh = DisplayController->getViewPortHeight();
  int vw = DisplayController->getViewPortWidth();
  if (h > vh) h = vh;
  if (w > vw) w = vw;

  // Optional live OSD badge drawn onto PSRAM scratch copy of top 20 lines only
  // so g_back_fb stays 100% pure for delta-tile decoding & internal SRAM stays free!
  bool draw_osd = show_osd && g_osd_enabled && g_osd_band != nullptr && h >= 24 && w >= 120;
  if (draw_osd) {
    memcpy(g_osd_band, g_back_fb, (size_t)w * 20);
    char badge[24];
    snprintf(badge, sizeof(badge), "%s %.1f FPS",
             (g_transport_mode == MODE_BT) ? "BT" : "WIFI", g_real_fps);
    overlayOsdBadge(g_osd_band, w, 20, badge);
  }

  for (int y = 0; y < h; ++y) {
    const uint8_t* src = (draw_osd && y < 20) ? (g_osd_band + y * w) : (g_back_fb + y * w);
    uint32_t* dst32 = (uint32_t*)DisplayController->getScanline(y);
    if (!dst32) continue;
    int x = 0;
    for (; x + 3 < w; x += 4) {
      uint32_t r0 = g_rgb222_to_raw[src[x] & 0x3F];
      uint32_t r1 = g_rgb222_to_raw[src[x + 1] & 0x3F];
      uint32_t r2 = g_rgb222_to_raw[src[x + 2] & 0x3F];
      uint32_t r3 = g_rgb222_to_raw[src[x + 3] & 0x3F];
      // Compensate FabGL VGA_PIXELINROW(row, X) == row[X ^ 2]
      dst32[x >> 2] = (r1 << 24) | (r0 << 16) | (r3 << 8) | r2;
    }
    uint8_t* dst8 = (uint8_t*)dst32;
    for (; x < w; ++x) {
      dst8[x ^ 2] = g_rgb222_to_raw[src[x] & 0x3F];
    }
  }

  xSemaphoreGive(g_vga_mutex);
}

static size_t captureLiveFramebuffer(uint8_t* out_rgb222, int* out_w, int* out_h) {
  if (!DisplayController || !out_rgb222) return 0;
  xSemaphoreTake(g_vga_mutex, portMAX_DELAY);
  int w = DisplayController->getViewPortWidth();
  int h = DisplayController->getViewPortHeight();
  if (w > MAX_FB_WIDTH) w = MAX_FB_WIDTH;
  if (h > MAX_FB_HEIGHT) h = MAX_FB_HEIGHT;
  for (int y = 0; y < h; ++y) {
    const uint8_t* scan = DisplayController->getScanline(y);
    uint8_t* dst = out_rgb222 + y * w;
    if (scan) {
      for (int x = 0; x < w; ++x) {
        dst[x] = scan[x ^ 2] & 0x3F;
      }
    } else {
      memset(dst, 0, w);
    }
  }
  xSemaphoreGive(g_vga_mutex);
  *out_w = w;
  *out_h = h;
  return (size_t)w * (size_t)h;
}

// -----------------------------------------------------------------------------
// Fast Decoders (RLE, 6-bit Pack, 16x16 Delta, Half-Res 2x2)
// -----------------------------------------------------------------------------
static size_t decodeRLE(const uint8_t* src, size_t src_len, uint8_t* dst, size_t dst_cap) {
  size_t si = 0, di = 0;
  while (si < src_len && di < dst_cap) {
    uint8_t ctrl = src[si++];
    if (ctrl < 128) {
      size_t count = (size_t)ctrl + 1;
      if (si + count > src_len) count = src_len - si;
      if (di + count > dst_cap) count = dst_cap - di;
      memcpy(dst + di, src + si, count);
      si += count;
      di += count;
    } else {
      if (si >= src_len) break;
      uint8_t val = src[si++];
      size_t count = (size_t)(ctrl - 128) + 3;
      if (di + count > dst_cap) count = dst_cap - di;
      memset(dst + di, val, count);
      di += count;
    }
  }
  return di;
}

static size_t decodePack6(const uint8_t* src, size_t src_len, uint8_t* dst, size_t dst_cap) {
  size_t si = 0, di = 0;
  while (si + 2 < src_len && di < dst_cap) {
    uint8_t b0 = src[si++];
    uint8_t b1 = src[si++];
    uint8_t b2 = src[si++];
    if (di < dst_cap) dst[di++] = b0 & 0x3F;
    if (di < dst_cap) dst[di++] = ((b0 >> 6) & 0x03) | ((b1 & 0x0F) << 2);
    if (di < dst_cap) dst[di++] = ((b1 >> 4) & 0x0F) | ((b2 & 0x03) << 4);
    if (di < dst_cap) dst[di++] = (b2 >> 2) & 0x3F;
  }
  return di;
}

static void upscaleHalfToBackFB(const uint8_t* half_src, int hw, int hh) {
  int fw = g_fb_width;
  int fh = g_fb_height;
  for (int y = 0; y < hh; ++y) {
    int dy0 = y * 2;
    if (dy0 >= fh) break;
    uint8_t* row0 = g_back_fb + dy0 * fw;
    uint8_t* row1 = (dy0 + 1 < fh) ? (g_back_fb + (dy0 + 1) * fw) : nullptr;
    const uint8_t* srow = half_src + y * hw;
    for (int x = 0; x < hw; ++x) {
      int dx = x * 2;
      if (dx >= fw) break;
      uint8_t p = srow[x] & 0x3F;
      row0[dx] = p;
      if (dx + 1 < fw) row0[dx + 1] = p;
      if (row1) {
        row1[dx] = p;
        if (dx + 1 < fw) row1[dx + 1] = p;
      }
    }
  }
}

static void applyDeltaTiles(const uint8_t* payload, size_t len, uint16_t tile_count, uint16_t tile_size, uint8_t flags) {
  if (tile_count == 0 || tile_size == 0 || tile_size > 32) return;
  int w = g_fb_width;
  int h = g_fb_height;
  int tiles_x = w / tile_size;
  if (tiles_x <= 0) return;

  uint8_t tile_buf[32 * 32];
  size_t off = 0;
  bool hybrid_rle = (flags & 0x01) != 0;

  for (uint16_t i = 0; i < tile_count && off + 4 <= len; ++i) {
    uint16_t tile_idx = (uint16_t)(payload[off] | (payload[off + 1] << 8));
    uint16_t dlen_raw = (uint16_t)(payload[off + 2] | (payload[off + 3] << 8));
    off += 4;
    bool is_raw_tile = !hybrid_rle || ((dlen_raw & 0x8000) != 0);
    uint16_t dlen = dlen_raw & 0x7FFF;
    if (off + dlen > len) break;

    int tx = (tile_idx % tiles_x) * tile_size;
    int ty = (tile_idx / tiles_x) * tile_size;
    const uint8_t* src_tile = payload + off;
    size_t expected = (size_t)tile_size * (size_t)tile_size;

    const uint8_t* pixels = src_tile;
    if (!is_raw_tile) {
      decodeRLE(src_tile, dlen, tile_buf, expected);
      pixels = tile_buf;
    }

    if (tx + tile_size <= w && ty + tile_size <= h) {
      for (int row = 0; row < tile_size; ++row) {
        memcpy(g_back_fb + (ty + row) * w + tx, pixels + row * tile_size, tile_size);
      }
    }
    off += dlen;
  }
}

// -----------------------------------------------------------------------------
// Software Framebuffer UI Helpers (Zero-IRAM replacement for FabGL Canvas)
// -----------------------------------------------------------------------------
static inline uint8_t rgb222(uint8_t r, uint8_t g, uint8_t b) {
  return (uint8_t)(((b >> 6) << 4) | ((g >> 6) << 2) | (r >> 6));
}

static void fbFillRect(int x1, int y1, int x2, int y2, uint8_t col) {
  if (!g_back_fb) return;
  int w = g_fb_width, h = g_fb_height;
  if (x2 < 0 || y2 < 0 || x1 >= w || y1 >= h) return;
  if (x1 < 0) x1 = 0;
  if (y1 < 0) y1 = 0;
  if (x2 >= w) x2 = w - 1;
  if (y2 >= h) y2 = h - 1;
  for (int y = y1; y <= y2; ++y) {
    memset(g_back_fb + y * w + x1, col, (size_t)(x2 - x1 + 1));
  }
}

static void fbDrawRect(int x1, int y1, int x2, int y2, uint8_t col) {
  if (!g_back_fb) return;
  int w = g_fb_width, h = g_fb_height;
  if (x2 < 0 || y2 < 0 || x1 >= w || y1 >= h) return;
  int cx1 = (x1 < 0) ? 0 : x1;
  int cy1 = (y1 < 0) ? 0 : y1;
  int cx2 = (x2 >= w) ? (w - 1) : x2;
  int cy2 = (y2 >= h) ? (h - 1) : y2;
  if (y1 >= 0 && y1 < h) {
    for (int x = cx1; x <= cx2; ++x) g_back_fb[y1 * w + x] = col;
  }
  if (y2 >= 0 && y2 < h) {
    for (int x = cx1; x <= cx2; ++x) g_back_fb[y2 * w + x] = col;
  }
  if (x1 >= 0 && x1 < w) {
    for (int y = cy1; y <= cy2; ++y) g_back_fb[y * w + x1] = col;
  }
  if (x2 >= 0 && x2 < w) {
    for (int y = cy1; y <= cy2; ++y) g_back_fb[y * w + x2] = col;
  }
}

static void fbDrawText(int x, int y, const char* text, uint8_t col) {
  if (!g_back_fb || !fabgl::FONT_8x8.data || !text) return;
  int w = g_fb_width, h = g_fb_height;
  const uint8_t* fd = fabgl::FONT_8x8.data;
  int cx = x;
  while (*text && cx + 8 <= w) {
    uint8_t ch = (uint8_t)*text++;
    const uint8_t* glyph = fd + ch * 8;
    for (int r = 0; r < 8; ++r) {
      int py = y + r;
      if (py < 0 || py >= h) continue;
      uint8_t bits = glyph[r];
      uint8_t* row = g_back_fb + py * w;
      for (int c = 0; c < 8; ++c) {
        if (bits & (0x80 >> c)) {
          int px = cx + c;
          if (px >= 0 && px < w) row[px] = col;
        }
      }
    }
    cx += 8;
  }
}

// -----------------------------------------------------------------------------
// Standby Dashboard & PS/2 Interactive Setup GUI (Direct RGB222 Software Render)
// -----------------------------------------------------------------------------
void drawStandbyDashboard() {
  if (!g_back_fb || g_in_setup_menu) return;

  int w = g_fb_width;
  int h = g_fb_height;
  int ox = (w - 320) / 2;
  int oy = (h - 240) / 2;

  const uint8_t c_bg      = rgb222(0, 0, 85);     // Deep navy
  const uint8_t c_panel   = rgb222(0, 0, 0);      // Crisp dark card
  const uint8_t c_hdr     = rgb222(0, 85, 170);   // Blue header
  const uint8_t c_cyan    = rgb222(0, 255, 255);
  const uint8_t c_blue    = rgb222(0, 170, 255);
  const uint8_t c_white   = rgb222(255, 255, 255);
  const uint8_t c_ltblue  = rgb222(170, 255, 255);
  const uint8_t c_green   = rgb222(0, 170, 85);
  const uint8_t c_brgreen = rgb222(85, 255, 170);
  const uint8_t c_red     = rgb222(170, 0, 0);
  const uint8_t c_pink    = rgb222(255, 170, 170);
  const uint8_t c_amber   = rgb222(170, 85, 0);
  const uint8_t c_yellow  = rgb222(255, 255, 0);

  fbFillRect(0, 0, w - 1, h - 1, c_bg);

  // Outer frame
  fbDrawRect(ox + 12, oy + 6, ox + 308, oy + 234, c_blue);
  fbDrawRect(ox + 14, oy + 8, ox + 306, oy + 232, c_cyan);

  // Header
  fbFillRect(ox + 18, oy + 12, ox + 302, oy + 40, c_hdr);
  fbDrawRect(ox + 18, oy + 12, ox + 302, oy + 40, c_cyan);
  fbDrawText(ox + 48, oy + 17, "OLIMEX ESP32-SBC-FabGL", c_white);
  fbDrawText(ox + 44, oy + 28, "Wi-Fi + BT Media Receiver", c_ltblue);

  // Transport Status Card
  fbFillRect(ox + 18, oy + 46, ox + 302, oy + 102, c_panel);
  if (g_transport_mode == MODE_BT) {
    fbDrawRect(ox + 18, oy + 46, ox + 302, oy + 102, c_blue);
    fbFillRect(ox + 22, oy + 50, ox + 298, oy + 66, c_hdr);
    fbDrawText(ox + 34, oy + 54, "MODE: BLUETOOTH CLASSIC SPP", c_white);
    fbDrawText(ox + 28, oy + 72, (String("NAME: ") + BT_DEVICE_NAME).c_str(), c_ltblue);
    fbDrawText(ox + 28, oy + 86, (String("MAC : ") + g_bt_mac_str).c_str(), c_brgreen);
  } else {
    fbDrawRect(ox + 18, oy + 46, ox + 302, oy + 102, c_brgreen);
    if (WiFi.status() == WL_CONNECTED) {
      fbFillRect(ox + 22, oy + 50, ox + 298, oy + 66, c_green);
      fbDrawText(ox + 34, oy + 54, "MODE: WI-FI  [CONNECTED]", c_white);
      fbDrawText(ox + 28, oy + 72, (String("IP  : ") + WiFi.localIP().toString() + ":5555").c_str(), c_cyan);
      String ssid_line = String("SSID: ") + WiFi.SSID().substring(0, 15) + " (" + String(WiFi.RSSI()) + "dBm)";
      fbDrawText(ox + 28, oy + 86, ssid_line.c_str(), c_ltblue);
    } else {
      fbFillRect(ox + 22, oy + 50, ox + 298, oy + 66, c_red);
      fbDrawText(ox + 34, oy + 54, "MODE: WI-FI  [OFFLINE]", c_white);
      fbDrawText(ox + 28, oy + 72, "Config via USB GUI or [F2]", c_pink);
      fbDrawText(ox + 28, oy + 86, (String("SSID: ") + (g_wifi_ssid.length() ? g_wifi_ssid.substring(0, 20) : "(none)")).c_str(), c_yellow);
    }
  }

  // Client Status Card
  fbFillRect(ox + 18, oy + 108, ox + 302, oy + 150, c_panel);
  fbDrawRect(ox + 18, oy + 108, ox + 302, oy + 150, g_client_connected ? c_brgreen : c_yellow);
  if (g_client_connected) {
    fbFillRect(ox + 22, oy + 112, ox + 298, oy + 128, c_green);
    fbDrawText(ox + 34, oy + 116, "HOST: CONNECTED (READY)", c_white);
    fbDrawText(ox + 28, oy + 135, (String("FROM: ") + g_client_label.substring(0, 24)).c_str(), c_brgreen);
  } else {
    fbFillRect(ox + 22, oy + 112, ox + 298, oy + 128, c_amber);
    fbDrawText(ox + 34, oy + 116, "HOST: WAITING FOR CLIENT", c_yellow);
    fbDrawText(ox + 28, oy + 135, "Run Launcher.bat on your PC", c_ltblue);
  }

  // Hardware Telemetry Card
  fbFillRect(ox + 18, oy + 156, ox + 302, oy + 194, c_panel);
  fbDrawRect(ox + 18, oy + 156, ox + 302, oy + 194, c_blue);
  char info1[40], info2[40];
  snprintf(info1, sizeof(info1), "VGA : %dx%d 64-Color RGB222", w, h);
  snprintf(info2, sizeof(info2), "MEM : SRAM %uKB | PSRAM %uKB",
           (unsigned)(ESP.getFreeHeap() / 1024), (unsigned)(ESP.getFreePsram() / 1024));
  fbDrawText(ox + 28, oy + 164, info1, c_ltblue);
  fbDrawText(ox + 28, oy + 179, info2, c_brgreen);

  // Footer
  fbFillRect(ox + 18, oy + 200, ox + 302, oy + 226, c_hdr);
  fbDrawRect(ox + 18, oy + 200, ox + 302, oy + 226, c_cyan);
  fbDrawText(ox + 26, oy + 209, "[F2] Wi-Fi Setup | [F3] Mode", c_yellow);

  blitBackbufferToVGA(false);
  g_dashboard_dirty = false;
}

void runInteractiveSetupMenu() {
  g_in_setup_menu = true;
  const uint8_t c_bg     = rgb222(0, 0, 85);
  const uint8_t c_panel  = rgb222(0, 0, 0);
  const uint8_t c_sel    = rgb222(0, 85, 255);
  const uint8_t c_cyan   = rgb222(0, 255, 255);
  const uint8_t c_white  = rgb222(255, 255, 255);
  const uint8_t c_yellow = rgb222(255, 255, 0);
  const uint8_t c_ltblue = rgb222(170, 255, 255);

  fbFillRect(0, 0, g_fb_width - 1, g_fb_height - 1, c_bg);
  fbDrawText(28, 28, "Scanning 2.4 GHz Wi-Fi...", c_yellow);
  blitBackbufferToVGA(false);

  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  delay(100);
  int n = WiFi.scanNetworks();
  String ssids[5];
  int count = (n > 5) ? 5 : n;
  for (int i = 0; i < count; ++i) ssids[i] = WiFi.SSID(i);

  int sel = 0;
  String pass = g_wifi_pass;
  bool redraw = true;
  auto kbd = PS2Controller.keyboard();

  while (g_in_setup_menu) {
    if (redraw) {
      fbFillRect(12, 12, 308, 228, c_bg);
      fbDrawRect(12, 12, 308, 228, c_cyan);
      fbDrawText(60, 20, "WI-FI SETUP (PS/2)", c_white);
      for (int i = 0; i < count; ++i) {
        int y = 40 + i * 16;
        fbFillRect(22, y, 298, y + 14, i == sel ? c_sel : c_panel);
        fbDrawText(28, y + 3, (String(i + 1) + ". " + ssids[i].substring(0, 28)).c_str(), c_white);
      }
      fbDrawText(22, 130, "Password:", c_yellow);
      fbFillRect(22, 142, 298, 158, c_panel);
      fbDrawRect(22, 142, 298, 158, c_cyan);
      fbDrawText(28, 146, (pass + "_").c_str(), c_white);
      fbDrawText(22, 180, "UP/DOWN select | ENTER save", c_ltblue);
      fbDrawText(22, 196, "ESC cancel | Saved to NVS", c_ltblue);
      blitBackbufferToVGA(false);
      redraw = false;
    }

    if (kbd && kbd->virtualKeyAvailable()) {
      bool down;
      auto vk = kbd->getNextVirtualKey(&down);
      if (down) {
        if (vk == fabgl::VK_UP && sel > 0) { sel--; redraw = true; }
        else if (vk == fabgl::VK_DOWN && sel < count - 1) { sel++; redraw = true; }
        else if (vk == fabgl::VK_ESCAPE) { g_in_setup_menu = false; g_dashboard_dirty = true; return; }
        else if (vk == fabgl::VK_BACKSPACE) { if (pass.length()) pass.remove(pass.length() - 1); redraw = true; }
        else if (vk == fabgl::VK_RETURN) { break; }
        else {
          char c = kbd->virtualKeyToASCII(vk);
          if (c >= 32 && c <= 126) { pass += c; redraw = true; }
        }
      }
    }
    vTaskDelay(pdMS_TO_TICKS(20));
  }

  if (count > 0) {
    saveWiFiToNVS(ssids[sel], pass);
    saveModeToNVS(MODE_WIFI);
    ESP.restart();
  }
  g_in_setup_menu = false;
  g_dashboard_dirty = true;
}

// -----------------------------------------------------------------------------
// Transport Read/Write Helpers (TCP Socket OR BluetoothSerial)
// -----------------------------------------------------------------------------
static bool sendResponsePacket(uint8_t pkt_type, uint8_t flags, uint16_t p1, uint16_t p2, const uint8_t* payload, uint32_t len) {
  PacketHeader hdr;
  hdr.magic = PROTOCOL_MAGIC;
  hdr.pkt_type = pkt_type;
  hdr.flags = flags;
  hdr.param1 = p1;
  hdr.param2 = p2;
  hdr.payload_len = len;

  bool ok = false;
  if (xSemaphoreTake(g_tx_mutex, pdMS_TO_TICKS(250)) != pdTRUE) return false;

  if (g_transport_mode == MODE_BT) {
    if (SerialBT.hasClient()) {
      size_t w1 = SerialBT.write((const uint8_t*)&hdr, sizeof(hdr));
      size_t w2 = 0;
      if (len > 0 && payload) {
        size_t sent = 0;
        while (sent < len && SerialBT.hasClient()) {
          size_t chk = (len - sent > 512) ? 512 : (len - sent);
          size_t wn = SerialBT.write(payload + sent, chk);
          if (wn == 0) { vTaskDelay(pdMS_TO_TICKS(2)); continue; }
          sent += wn;
        }
        w2 = sent;
      }
      ok = (w1 == sizeof(hdr) && w2 == len);
    }
  } else {
    int sock = g_active_tcp_sock;
    if (sock >= 0) {
      ssize_t s1 = send(sock, &hdr, sizeof(hdr), 0);
      size_t sent = 0;
      if (s1 == sizeof(hdr) && len > 0 && payload) {
        while (sent < len) {
          size_t chk = (len - sent > 4096) ? 4096 : (len - sent);
          ssize_t sn = send(sock, payload + sent, chk, 0);
          if (sn <= 0) break;
          sent += (size_t)sn;
        }
      }
      ok = (s1 == sizeof(hdr) && sent == len);
    }
  }

  xSemaphoreGive(g_tx_mutex);
  return ok;
}

static void maybeSendTelemetry() {
  uint32_t now = millis();
  if (now - g_last_telemetry_ms < 250) return;
  g_last_telemetry_ms = now;
  if (!g_client_connected) return;

  TelemetryPayload tp;
  tp.real_fps        = g_real_fps;
  tp.width           = (uint16_t)g_fb_width;
  tp.height          = (uint16_t)g_fb_height;
  tp.audio_fill_pct  = getAudioFillPercent();
  tp.free_heap_kb    = (uint16_t)(ESP.getFreeHeap() / 1024);
  tp.free_psram_kb   = (uint16_t)(ESP.getFreePsram() / 1024);
  tp.wifi_rssi       = (g_transport_mode == MODE_WIFI && WiFi.status() == WL_CONNECTED) ? (int16_t)WiFi.RSSI() : 0;
  tp.transport_mode  = g_transport_mode;
  tp.flags           = g_osd_enabled ? 0x01 : 0x00;
  tp.frames_rendered = g_frames_total;
  tp.reserved        = 0;

  sendResponsePacket(PKT_TELEMETRY, 0, 0, 0, (const uint8_t*)&tp, sizeof(tp));
}

static void onFrameCompleted() {
  g_frames_total++;
  g_fps_window_frames++;
  uint32_t now = millis();
  if (g_fps_window_start == 0) g_fps_window_start = now;
  uint32_t dt = now - g_fps_window_start;
  if (dt >= 500) {
    g_real_fps = (g_fps_window_frames * 1000.0f) / (float)dt;
    g_fps_window_frames = 0;
    g_fps_window_start = now;
  }
  g_is_streaming = true;
  blitBackbufferToVGA();
  maybeSendTelemetry();
}

static void handlePacket(const PacketHeader& hdr, const uint8_t* payload) {
  switch (hdr.pkt_type) {
    case PKT_VIDEO_RAW8: {
      size_t need = (size_t)g_fb_width * (size_t)g_fb_height;
      size_t n = (hdr.payload_len < need) ? hdr.payload_len : need;
      memcpy(g_back_fb, payload, n);
      onFrameCompleted();
      break;
    }

    case PKT_VIDEO_PACK6: {
      size_t cap = (size_t)g_fb_width * (size_t)g_fb_height;
      decodePack6(payload, hdr.payload_len, g_back_fb, cap);
      onFrameCompleted();
      break;
    }

    case PKT_VIDEO_RLE: {
      size_t cap = (size_t)g_fb_width * (size_t)g_fb_height;
      decodeRLE(payload, hdr.payload_len, g_back_fb, cap);
      onFrameCompleted();
      break;
    }

    case PKT_VIDEO_DELTA: {
      if (hdr.param1 > 0 && hdr.payload_len > 0) {
        applyDeltaTiles(payload, hdr.payload_len, hdr.param1, hdr.param2 ? hdr.param2 : 16, hdr.flags);
      }
      onFrameCompleted();
      break;
    }

    case PKT_VIDEO_HALF_RLE: {
      int hw = hdr.param1 ? hdr.param1 : (g_fb_width / 2);
      int hh = hdr.param2 ? hdr.param2 : (g_fb_height / 2);
      size_t hsz = (size_t)hw * (size_t)hh;
      static uint8_t* half_buf = nullptr;
      if (!half_buf) half_buf = (uint8_t*)ps_malloc(200 * 150);
      if (half_buf && hsz <= 200 * 150) {
        decodeRLE(payload, hdr.payload_len, half_buf, hsz);
        upscaleHalfToBackFB(half_buf, hw, hh);
        onFrameCompleted();
      }
      break;
    }

    case PKT_VIDEO_HALF_PACK6: {
      int hw = hdr.param1 ? hdr.param1 : (g_fb_width / 2);
      int hh = hdr.param2 ? hdr.param2 : (g_fb_height / 2);
      size_t hsz = (size_t)hw * (size_t)hh;
      static uint8_t* half_buf = nullptr;
      if (!half_buf) half_buf = (uint8_t*)ps_malloc(200 * 150);
      if (half_buf && hsz <= 200 * 150) {
        decodePack6(payload, hdr.payload_len, half_buf, hsz);
        upscaleHalfToBackFB(half_buf, hw, hh);
        onFrameCompleted();
      }
      break;
    }

    case PKT_AUDIO_PCM8: {
      initAudioDAC(hdr.param1);
      pushAudioPCM8(payload, hdr.payload_len);
      maybeSendTelemetry();
      break;
    }

    case PKT_AUDIO_ADPCM: {
      initAudioDAC(hdr.param1);
      decodeAndPushADPCM(payload, hdr.payload_len, hdr.param2);
      maybeSendTelemetry();
      break;
    }

    case PKT_CONTROL: {
      if (hdr.flags == CTRL_SET_OSD) {
        g_osd_enabled = (hdr.param1 != 0);
      } else if (hdr.flags == CTRL_SET_RES) {
        if ((hdr.param1 == 320 && hdr.param2 == 240) || (hdr.param1 == 400 && hdr.param2 == 300)) {
          if (hdr.param1 != g_fb_width || hdr.param2 != g_fb_height) {
            g_req_width = hdr.param1;
            g_req_height = hdr.param2;
            g_res_change_req = true;
            // Wait briefly for Core 1 to complete resize safely
            for (int i = 0; i < 40 && g_res_change_req; ++i) vTaskDelay(pdMS_TO_TICKS(10));
          }
        }
      } else if (hdr.flags == CTRL_SET_MODE) {
        uint8_t nm = (hdr.param1 == MODE_BT) ? MODE_BT : MODE_WIFI;
        saveModeToNVS(nm);
        vTaskDelay(pdMS_TO_TICKS(120));
        ESP.restart();
      } else if (hdr.flags == CTRL_SET_VOLUME) {
        g_audio_vol_scale = (hdr.param1 > 256) ? 256 : hdr.param1;
      } else if (hdr.flags == CTRL_MOVE_SCREEN) {
        int target_ox = (int16_t)hdr.param1;
        int target_oy = (int16_t)hdr.param2;
        setScreenOffset(target_ox, target_oy);
      }
      break;
    }

    case PKT_RESET: {
      g_is_streaming = false;
      g_audio_head = g_audio_tail;
      g_bt_audio_head = g_bt_audio_tail = 0;
      g_audio_underruns = 0;
      g_audio_was_empty = true;
      if (g_dac_state == DAC_ACTIVE || g_dac_state == DAC_RAMP_UP) {
        g_dac_state = DAC_RAMP_DOWN;
        g_dac_ramp_div = 0;
      }
      g_real_fps = 0.0f;
      g_fps_window_frames = 0;
      g_fps_window_start = 0;
      g_dashboard_dirty = true;
      break;
    }

    case PKT_CAPTURE_REQ: {
      static uint8_t* cap_buf = nullptr;
      if (!cap_buf) cap_buf = (uint8_t*)ps_malloc(MAX_FB_SIZE);
      if (cap_buf) {
        int cw = 0, ch = 0;
        size_t len = captureLiveFramebuffer(cap_buf, &cw, &ch);
        sendResponsePacket(PKT_CAPTURE_RESP, 0, (uint16_t)cw, (uint16_t)ch, cap_buf, (uint32_t)len);
      }
      break;
    }
  }
}

// -----------------------------------------------------------------------------
// Core 1: Dedicated Low-Latency UDP Audio Receiver (Port 5557, Wi-Fi Mode)
// Bypasses TCP head-of-line blocking behind large 57.6 KB video frames!
// -----------------------------------------------------------------------------
static void audioUdpTask(void* pvParameters) {
  static uint8_t udp_pkt[1600];
  while (true) {
    if (WiFi.status() != WL_CONNECTED) {
      vTaskDelay(pdMS_TO_TICKS(300));
      continue;
    }

    int usock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    if (usock < 0) {
      vTaskDelay(pdMS_TO_TICKS(300));
      continue;
    }

    int opt = 1;
    setsockopt(usock, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    int rcvbuf = 32768;
    setsockopt(usock, SOL_SOCKET, SO_RCVBUF, &rcvbuf, sizeof(rcvbuf));

    struct sockaddr_in uaddr;
    memset(&uaddr, 0, sizeof(uaddr));
    uaddr.sin_family = AF_INET;
    uaddr.sin_addr.s_addr = htonl(INADDR_ANY);
    uaddr.sin_port = htons(UDP_AUDIO_PORT);

    if (bind(usock, (struct sockaddr*)&uaddr, sizeof(uaddr)) != 0) {
      close(usock);
      vTaskDelay(pdMS_TO_TICKS(300));
      continue;
    }

    while (WiFi.status() == WL_CONNECTED) {
      int n = recvfrom(usock, udp_pkt, sizeof(udp_pkt), 0, nullptr, nullptr);
      if (n < 0) {
        int err = errno;
        if (err == EINTR || err == EAGAIN || err == EWOULDBLOCK) {
          vTaskDelay(1);
          continue;
        }
        break;
      }
      if (n < (int)sizeof(PacketHeader)) continue;
      PacketHeader hdr;
      memcpy(&hdr, udp_pkt, sizeof(PacketHeader));
      if (hdr.magic != PROTOCOL_MAGIC) continue;
      if (hdr.payload_len > (uint32_t)(n - (int)sizeof(PacketHeader))) continue;
      const uint8_t* payload = udp_pkt + sizeof(PacketHeader);
      if (hdr.pkt_type == PKT_AUDIO_PCM8) {
        initAudioDAC(hdr.param1);
        pushAudioPCM8(payload, hdr.payload_len);
      } else if (hdr.pkt_type == PKT_AUDIO_ADPCM) {
        initAudioDAC(hdr.param1);
        decodeAndPushADPCM(payload, hdr.payload_len, hdr.param2);
      }
    }

    close(usock);
    vTaskDelay(pdMS_TO_TICKS(300));
  }
}

// -----------------------------------------------------------------------------
// Core 0: Wi-Fi TCP Server Task (+ UDP Discovery Responder)
// -----------------------------------------------------------------------------
static bool readExactSocket(int sock, uint8_t* dst, size_t count) {
  // Receiving via an internal SRAM bounce buffer avoids slow PSRAM cache-miss writes
  // inside lwIP's socket recv() path and boosts 802.11n TCP throughput dramatically.
  bool is_psram_dst = (g_sram_bounce != nullptr) &&
                      ((uintptr_t)dst >= 0x3F800000UL && (uintptr_t)dst < 0x40000000UL);
  size_t total = 0;
  uint32_t last_rx = millis();
  while (total < count) {
    size_t rem = count - total;
    int r;
    if (is_psram_dst) {
      size_t want = (rem > 4096) ? 4096 : rem;
      r = recv(sock, g_sram_bounce, want, 0);
      if (r > 0) memcpy(dst + total, g_sram_bounce, (size_t)r);
    } else {
      r = recv(sock, dst + total, rem, 0);
    }
    if (r > 0) {
      total += (size_t)r;
      last_rx = millis();
    } else if (r == 0) {
      return false;
    } else {
      int err = errno;
      if (err == EAGAIN || err == EWOULDBLOCK || err == EINTR) {
        if (millis() - last_rx > 10000) return false;
        vTaskDelay(1);
        continue;
      }
      return false;
    }
  }
  return true;
}

static void wifiServerTask(void* pvParameters) {
  while (true) {
    if (WiFi.status() != WL_CONNECTED) {
      g_client_connected = false;
      vTaskDelay(pdMS_TO_TICKS(300));
      continue;
    }

    int srv = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (srv < 0) {
      vTaskDelay(pdMS_TO_TICKS(500));
      continue;
    }
    int opt = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    setsockopt(srv, IPPROTO_TCP, TCP_NODELAY, &opt, sizeof(opt));

    struct sockaddr_in addr;
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(TCP_STREAM_PORT);

    if (bind(srv, (struct sockaddr*)&addr, sizeof(addr)) != 0 || listen(srv, 2) != 0) {
      close(srv);
      vTaskDelay(pdMS_TO_TICKS(500));
      continue;
    }

    g_udp.begin(UDP_DISCOVER_PORT);

    while (WiFi.status() == WL_CONNECTED) {
      // Check UDP discovery packet while waiting for TCP client
      int pktsize = g_udp.parsePacket();
      if (pktsize > 0) {
        char req[32];
        int n = g_udp.read(req, sizeof(req) - 1);
        req[n > 0 ? n : 0] = '\0';
        if (strncmp(req, "FGL_DISCOVER", 12) == 0) {
          char resp[220];
          snprintf(resp, sizeof(resp),
                   "{\"name\":\"%s\",\"ip\":\"%s\",\"port\":%u,\"mac\":\"%s\",\"mode\":\"wifi\",\"w\":%d,\"h\":%d,\"ver\":\"%s\"}",
                   BT_DEVICE_NAME, WiFi.localIP().toString().c_str(), TCP_STREAM_PORT,
                   WiFi.macAddress().c_str(), g_fb_width, g_fb_height, FW_VERSION);
          g_udp.beginPacket(g_udp.remoteIP(), g_udp.remotePort());
          g_udp.write((const uint8_t*)resp, strlen(resp));
          g_udp.endPacket();
        }
      }

      // Non-blocking check for incoming TCP connection
      fd_set rfds;
      FD_ZERO(&rfds);
      FD_SET(srv, &rfds);
      struct timeval tv = {0, 80000};
      int sel = select(srv + 1, &rfds, nullptr, nullptr, &tv);
      if (sel <= 0) continue;

      struct sockaddr_in caddr;
      socklen_t clen = sizeof(caddr);
      int cli = accept(srv, (struct sockaddr*)&caddr, &clen);
      if (cli < 0) continue;

      int nodelay = 1;
      setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
      int rcvbuf = 64 * 1024;
      setsockopt(cli, SOL_SOCKET, SO_RCVBUF, &rcvbuf, sizeof(rcvbuf));
      struct timeval rtv = {10, 0};
      setsockopt(cli, SOL_SOCKET, SO_RCVTIMEO, &rtv, sizeof(rtv));

      char ipbuf[INET_ADDRSTRLEN];
      inet_ntop(AF_INET, &caddr.sin_addr, ipbuf, sizeof(ipbuf));
      g_active_tcp_sock = cli;
      g_client_label = String(ipbuf);
      g_client_connected = true;
      g_dashboard_dirty = true;

      PacketHeader hdr;
      while (true) {
        if (!readExactSocket(cli, (uint8_t*)&hdr, sizeof(hdr))) break;
        if (hdr.magic != PROTOCOL_MAGIC) continue;
        if (hdr.payload_len > RX_BUF_SIZE) break;
        if (hdr.payload_len > 0) {
          if (!readExactSocket(cli, g_rx_buf, hdr.payload_len)) break;
        }
        handlePacket(hdr, g_rx_buf);
      }

      g_active_tcp_sock = -1;
      close(cli);
      g_client_connected = false;
      g_is_streaming = false;
      g_client_label = "";
      g_real_fps = 0.0f;
      g_dashboard_dirty = true;
    }

    g_udp.stop();
    close(srv);
  }
}

// -----------------------------------------------------------------------------
// Core 0: Bluetooth Classic SPP Server Task
// -----------------------------------------------------------------------------
static bool readExactBT(uint8_t* dst, size_t count) {
  size_t total = 0;
  uint32_t last_rx = millis();
  while (total < count) {
    if (!SerialBT.hasClient()) return false;
    uint32_t h = g_bt_head;
    uint32_t t = g_bt_tail;
    uint32_t avail = (h - t) & BT_RING_MASK;
    if (avail > 0) {
      size_t want = count - total;
      if (avail < want) want = avail;
      size_t first = BT_RING_SIZE - t;
      if (first > want) first = want;
      memcpy(dst + total, g_bt_ring + t, first);
      if (want > first) {
        memcpy(dst + total + first, g_bt_ring, want - first);
      }
      g_bt_tail = (t + (uint32_t)want) & BT_RING_MASK;
      total += want;
      last_rx = millis();
    } else {
      if (millis() - last_rx > 10000) return false;
      vTaskDelay(1);
    }
  }
  return true;
}

static void btServerTask(void* pvParameters) {
  while (true) {
    if (!SerialBT.hasClient()) {
      if (g_client_connected) {
        g_client_connected = false;
        g_is_streaming = false;
        g_client_label = "";
        g_real_fps = 0.0f;
        g_dashboard_dirty = true;
      }
      g_bt_head = g_bt_tail = 0;
      vTaskDelay(pdMS_TO_TICKS(100));
      continue;
    }

    g_client_connected = true;
    g_client_label = "Bluetooth SPP Host";
    g_dashboard_dirty = true;

    PacketHeader hdr;
    while (SerialBT.hasClient()) {
      if (!readExactBT((uint8_t*)&hdr, sizeof(hdr))) break;
      if (hdr.magic != PROTOCOL_MAGIC) continue;
      if (hdr.payload_len > RX_BUF_SIZE) break;
      if (hdr.payload_len > 0) {
        if (!readExactBT(g_rx_buf, hdr.payload_len)) break;
      }
      handlePacket(hdr, g_rx_buf);
    }

    g_client_connected = false;
    g_is_streaming = false;
    g_client_label = "";
    g_real_fps = 0.0f;
    g_dashboard_dirty = true;
  }
}

// -----------------------------------------------------------------------------
// USB Serial Control Interface (115200 baud)
// -----------------------------------------------------------------------------
static void printInfoJSON() {
  String ip = (g_transport_mode == MODE_WIFI && WiFi.status() == WL_CONNECTED)
              ? WiFi.localIP().toString() : "";
  int rssi = (g_transport_mode == MODE_WIFI && WiFi.status() == WL_CONNECTED)
             ? WiFi.RSSI() : 0;
  Serial.printf(
    "{\"name\":\"%s\",\"ver\":\"%s\",\"mode\":\"%s\",\"ip\":\"%s\",\"ssid\":\"%s\","
    "\"rssi\":%d,\"bt_mac\":\"%s\",\"wifi_mac\":\"%s\",\"w\":%d,\"h\":%d,"
    "\"screen_ox\":%d,\"screen_oy\":%d,\"audio_rate\":%u,\"audio_fill\":%u,"
    "\"audio_played\":%u,\"audio_isr\":%u,\"audio_underruns\":%u,\"audio_udp_port\":%u,"
    "\"dac_state\":%u,\"dac_min\":%u,\"dac_max\":%u,"
    "\"free_heap_kb\":%u,\"free_psram_kb\":%u,\"audio_buf_kb\":%u,\"streaming\":%s,"
    "\"client\":%s,\"fps\":%.1f}\n",
    BT_DEVICE_NAME, FW_VERSION,
    (g_transport_mode == MODE_BT) ? "bt" : "wifi",
    ip.c_str(), g_wifi_ssid.c_str(), rssi,
    g_bt_mac_str.c_str(), WiFi.macAddress().c_str(),
    g_fb_width, g_fb_height,
    (int)g_screen_ox, (int)g_screen_oy,
    (unsigned)g_audio_rate, (unsigned)getAudioFillPercent(),
    (unsigned)g_audio_played, (unsigned)g_audio_isr_ticks,
    (unsigned)g_audio_underruns, (unsigned)UDP_AUDIO_PORT,
    (unsigned)g_dac_state, (unsigned)g_dac_min, (unsigned)g_dac_max,
    (unsigned)(ESP.getFreeHeap() / 1024),
    (unsigned)(ESP.getFreePsram() / 1024),
    (unsigned)(g_audio_buf_size / 1024),
    g_is_streaming ? "true" : "false",
    g_client_connected ? "true" : "false",
    g_real_fps
  );
}

static void handleSerialLine(const String& line) {
  if (line == "INFO") {
    printInfoJSON();
  } else if (line == "MODE WIFI") {
    saveModeToNVS(MODE_WIFI);
    Serial.println("OK MODE WIFI REBOOTING");
    Serial.flush();
    delay(150);
    ESP.restart();
  } else if (line == "MODE BT") {
    saveModeToNVS(MODE_BT);
    Serial.println("OK MODE BT REBOOTING");
    Serial.flush();
    delay(150);
    ESP.restart();
  } else if (line.startsWith("SET_WIFI ")) {
    String rest = line.substring(9);
    int tab = rest.indexOf('\t');
    if (tab > 0) {
      String ssid = rest.substring(0, tab);
      String pass = rest.substring(tab + 1);
      saveWiFiToNVS(ssid, pass);
      saveModeToNVS(MODE_WIFI);
      Serial.println("OK SET_WIFI SAVED");
      Serial.flush();
      delay(150);
      ESP.restart();
    } else {
      Serial.println("ERR SET_WIFI FORMAT");
    }
  } else if (line.startsWith("SET_RES ")) {
    int sp = line.indexOf(' ', 8);
    if (sp > 8) {
      int w = line.substring(8, sp).toInt();
      int h = line.substring(sp + 1).toInt();
      bool ok = applyResolution(w, h);
      Serial.printf("%s RES %dx%d HEAP=%uKB\n", ok ? "OK" : "FALLBACK",
                    g_fb_width, g_fb_height, (unsigned)(ESP.getFreeHeap() / 1024));
    }
  } else if (line == "SNAP") {
    static uint8_t* snap_buf = nullptr;
    if (!snap_buf) snap_buf = (uint8_t*)ps_malloc(MAX_FB_SIZE);
    if (snap_buf) {
      int cw = 0, ch = 0;
      size_t len = captureLiveFramebuffer(snap_buf, &cw, &ch);
      Serial.printf("SNAP_BEGIN %d %d %u\n", cw, ch, (unsigned)len);
      Serial.flush();
      Serial.write(snap_buf, len);
      Serial.flush();
    } else {
      Serial.println("ERR SNAP OOM");
    }
  } else if (line == "TEST_TONE") {
    initAudioDAC(22050);
    g_dac_min = 255;
    g_dac_max = 0;
    uint32_t p0 = g_audio_played;
    uint32_t i0 = g_audio_isr_ticks;
    wakeAudioDAC();
    int total = 8820; // 0.4s @ 22.05 kHz
    for (int k = 0; k < total; ++k) {
      float s = sinf(2.0f * 3.14159265f * 440.0f * (float)k / 22050.0f);
      uint8_t u = (uint8_t)(128.0f + s * 107.0f);
      if (g_bt_audio_psram) {
        while (((g_bt_audio_head + 1) & BT_AUDIO_PSRAM_MASK) == g_bt_audio_tail) {
          pumpBtAudioToSram();
          delay(1);
        }
        pushAudioSample(u);
        if ((k & 63) == 0) pumpBtAudioToSram();
      } else {
        while (((g_audio_head + 1) % g_audio_buf_size) == g_audio_tail) {
          delay(1);
        }
        pushAudioSample(u);
      }
    }
    if (g_bt_audio_psram) {
      uint32_t t_end = millis() + 600;
      while (millis() < t_end) {
        pumpBtAudioToSram();
        delay(2);
      }
    } else {
      delay(450);
    }
    Serial.printf("OK TEST_TONE isr=%u played=%u min=%u max=%u dac_state=%u\n",
                  (unsigned)(g_audio_isr_ticks - i0),
                  (unsigned)(g_audio_played - p0),
                  (unsigned)g_dac_min, (unsigned)g_dac_max,
                  (unsigned)g_dac_state);
  } else if (line.startsWith("SHIFT ")) {
    int sp = line.indexOf(' ', 6);
    if (sp > 6) {
      int ox = line.substring(6, sp).toInt();
      int oy = line.substring(sp + 1).toInt();
      setScreenOffset(ox, oy);
      Serial.printf("OK SHIFT ox=%d oy=%d\n", (int)g_screen_ox, (int)g_screen_oy);
    }
  } else if (line == "REBOOT") {
    Serial.println("OK REBOOTING");
    Serial.flush();
    delay(100);
    ESP.restart();
  }
}

static void pollSerialCommands() {
  static String cmd_buf = "";
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      cmd_buf.trim();
      if (cmd_buf.length() > 0) handleSerialLine(cmd_buf);
      cmd_buf = "";
    } else if (cmd_buf.length() < 200) {
      cmd_buf += c;
    }
  }
}

// -----------------------------------------------------------------------------
// Setup & Main Loop
// -----------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);

  g_vga_mutex        = xSemaphoreCreateMutex();
  g_tx_mutex         = xSemaphoreCreateMutex();
  g_audio_prod_mutex = xSemaphoreCreateMutex();

  loadConfig();

  // Allocate large frame, OSD scratch & packet buffers in 8MB PSRAM
  g_back_fb  = (uint8_t*)ps_malloc(MAX_FB_SIZE);
  g_rx_buf   = (uint8_t*)ps_malloc(RX_BUF_SIZE);
  g_osd_band = (uint8_t*)ps_malloc(MAX_FB_WIDTH * 20);
  if (!g_back_fb) g_back_fb = (uint8_t*)malloc(320 * 240);
  if (!g_rx_buf)  g_rx_buf  = (uint8_t*)malloc(80 * 1024);
  if (g_back_fb) memset(g_back_fb, 0, MAX_FB_SIZE);

  // Reserve contiguous internal DMA SRAM for FabGL 320x240 VGA FIRST,
  // BEFORE Wi-Fi/Bluetooth fragments the heap (critical for BT Classic SPP!).
  DisplayController = new StreamVGAController();
  DisplayController->begin(PIN_RED_1, PIN_RED_0, PIN_GREEN_1, PIN_GREEN_0,
                           PIN_BLUE_1, PIN_BLUE_0, PIN_HSYNC, PIN_VSYNC);
  applyResolution(320, 240);

  // Initialize selected wireless stack after VGA DMA buffer is locked in
  if (g_transport_mode == MODE_BT) {
    g_bt_ring = (uint8_t*)ps_malloc(BT_RING_SIZE);
    g_bt_head = g_bt_tail = 0;
    g_bt_audio_psram = (uint8_t*)ps_malloc(BT_AUDIO_PSRAM_SIZE);
    g_bt_audio_head = g_bt_audio_tail = 0;
    esp_bt_controller_mem_release(ESP_BT_MODE_BLE);
    SerialBT.onData(onBtSppData);
    SerialBT.begin(BT_DEVICE_NAME);
    const uint8_t* addr = esp_bt_dev_get_address();
    if (addr) {
      char macbuf[20];
      snprintf(macbuf, sizeof(macbuf), "%02X:%02X:%02X:%02X:%02X:%02X",
               addr[0], addr[1], addr[2], addr[3], addr[4], addr[5]);
      g_bt_mac_str = String(macbuf);
    }
    Serial.printf("[BT] Started Classic SPP '%s' (%s)\n", BT_DEVICE_NAME, g_bt_mac_str.c_str());
    initAudioBuffer(4 * 1024); // 256 ms @ 16 kHz ADPCM; saves 4 KB internal SRAM for Bluedroid
  } else {
    g_sram_bounce = (uint8_t*)heap_caps_malloc(4096, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    esp_bt_controller_mem_release(ESP_BT_MODE_BTDM);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    if (g_wifi_ssid.length() > 0) {
      Serial.printf("[WiFi] Connecting to '%s'...\n", g_wifi_ssid.c_str());
      WiFi.begin(g_wifi_ssid.c_str(), g_wifi_pass.c_str());
      uint32_t t0 = millis();
      while (WiFi.status() != WL_CONNECTED && millis() - t0 < 8000) {
        delay(200);
        pollSerialCommands();
      }
      if (WiFi.status() == WL_CONNECTED) {
        esp_wifi_set_ps(WIFI_PS_NONE);
        esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT40);
        esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N);
        Serial.printf("[WiFi] Connected: %s (RSSI %d dBm)\n",
                      WiFi.localIP().toString().c_str(), WiFi.RSSI());
      } else {
        Serial.println("[WiFi] Not connected yet (will retry in background).");
      }
    }
    initAudioBuffer(32 * 1024);
  }

  // Initialize Audio DAC Timer 3
  initAudioDAC(22050);

  // PS/2 Keyboard only (mouse unused; saves ~3-4 KB internal SRAM for BT Classic SPP)
  PS2Controller.begin(fabgl::PS2Preset::KeyboardPort0);

  // Initial Standby Dashboard
  drawStandbyDashboard();

  // Start network/BT worker task on Core 0 (+ dedicated UDP audio task on Core 1 for Wi-Fi)
  if (g_transport_mode == MODE_BT) {
    xTaskCreatePinnedToCore(btServerTask, "BTServer", 4096, nullptr, 3, nullptr, 0);
  } else {
    xTaskCreatePinnedToCore(audioUdpTask, "AudioUDP", 3072, nullptr, 4, nullptr, 1);
    xTaskCreatePinnedToCore(wifiServerTask, "WiFiServer", 12288, nullptr, 3, nullptr, 0);
  }

  Serial.printf("[READY] FabGL Receiver | Mode=%s | %dx%d | Heap=%uKB | PSRAM=%uKB\n",
                (g_transport_mode == MODE_BT) ? "BT" : "WIFI",
                g_fb_width, g_fb_height,
                (unsigned)(ESP.getFreeHeap() / 1024), (unsigned)(ESP.getFreePsram() / 1024));
}

void loop() {
  pollSerialCommands();

  // Keep BT 4 KB SRAM audio ring topped up from 64 KB PSRAM FIFO (zero ISR PSRAM stalls!)
  if (g_bt_audio_psram != nullptr) {
    pumpBtAudioToSram();
  }

  // Safely power down GPIO 25 DAC pin after ISR finishes ramping down to 0V
  if (g_dac_need_disable && g_dac_state == DAC_IDLE_OFF) {
    sleepAudioDACPin();
  }

  // Keep telemetry fresh even when video FPS is low
  if (g_client_connected && g_is_streaming) {
    maybeSendTelemetry();
  }

  // Handle cross-core VGA resolution switch requests safely
  if (g_res_change_req) {
    applyResolution(g_req_width, g_req_height);
    g_res_change_req = false;
  }

  if (!g_is_streaming && !g_in_setup_menu) {
    if (g_dashboard_dirty) {
      drawStandbyDashboard();
    }
    auto kbd = PS2Controller.keyboard();
    if (kbd && kbd->virtualKeyAvailable()) {
      bool down;
      auto vk = kbd->getNextVirtualKey(&down);
      if (down && vk == fabgl::VK_F2) {
        runInteractiveSetupMenu();
      } else if (down && vk == fabgl::VK_F3) {
        saveModeToNVS((g_transport_mode == MODE_WIFI) ? MODE_BT : MODE_WIFI);
        ESP.restart();
      }
    }
  }

  vTaskDelay(pdMS_TO_TICKS((g_transport_mode == MODE_BT && g_is_streaming) ? 4 : 15));
}
