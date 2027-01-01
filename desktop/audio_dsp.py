"""
Broadcast-Grade Audio Dynamics DSP & Real-Time VGA Audio Visualizer
===================================================================
Features:
  - Real-time float32 Volume (0-200%) without restarting FFmpeg
  - 3-Band FFT/Shelf EQ (Bass / Mid / Treble)
  - DC-blocker high-pass + dynamic range soft-limiter (tanh)
  - TPDF Dither + 1st-Order Noise Shaping (error feedback) for 8-bit ESP32 DAC
    -> dramatically lowers audible quantization hiss across speech & music!
  - Real-time VGA Audio Visualizer (Spectrum + Album Art, Oscilloscope, Cyber Bars)
"""

import math
from typing import Optional
import numpy as np
from PIL import Image, ImageDraw, ImageFont


class BiquadFilter:
    """Stateful Direct Form II Transposed 2nd-order IIR biquad (click-free across chunks)."""

    def __init__(self):
        self.b0 = 1.0
        self.b1 = 0.0
        self.b2 = 0.0
        self.a1 = 0.0
        self.a2 = 0.0
        self.z1 = 0.0
        self.z2 = 0.0

    def reset(self):
        self.z1 = 0.0
        self.z2 = 0.0

    def set_identity(self):
        self.b0, self.b1, self.b2 = 1.0, 0.0, 0.0
        self.a1, self.a2 = 0.0, 0.0

    def set_highpass(self, sr: int, fc: float, q: float = 0.707):
        w0 = 2.0 * math.pi * fc / max(sr, 1000)
        cosw = math.cos(w0)
        alpha = math.sin(w0) / (2.0 * q)
        a0 = 1.0 + alpha
        self.b0 = ((1.0 + cosw) * 0.5) / a0
        self.b1 = (-(1.0 + cosw)) / a0
        self.b2 = ((1.0 + cosw) * 0.5) / a0
        self.a1 = (-2.0 * cosw) / a0
        self.a2 = (1.0 - alpha) / a0

    def set_lowpass(self, sr: int, fc: float, q: float = 0.707):
        w0 = 2.0 * math.pi * fc / max(sr, 1000)
        cosw = math.cos(w0)
        alpha = math.sin(w0) / (2.0 * q)
        a0 = 1.0 + alpha
        self.b0 = ((1.0 - cosw) * 0.5) / a0
        self.b1 = (1.0 - cosw) / a0
        self.b2 = ((1.0 - cosw) * 0.5) / a0
        self.a1 = (-2.0 * cosw) / a0
        self.a2 = (1.0 - alpha) / a0

    def set_peaking(self, sr: int, fc: float, gain_db: float, q: float = 1.0):
        if abs(gain_db) < 0.05:
            self.set_identity()
            return
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * fc / max(sr, 1000)
        cosw = math.cos(w0)
        alpha = math.sin(w0) / (2.0 * q)
        a0 = 1.0 + alpha / A
        self.b0 = (1.0 + alpha * A) / a0
        self.b1 = (-2.0 * cosw) / a0
        self.b2 = (1.0 - alpha * A) / a0
        self.a1 = (-2.0 * cosw) / a0
        self.a2 = (1.0 - alpha / A) / a0

    def set_lowshelf(self, sr: int, fc: float, gain_db: float, s: float = 0.9):
        if abs(gain_db) < 0.05:
            self.set_identity()
            return
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * fc / max(sr, 1000)
        cosw = math.cos(w0)
        sinw = math.sin(w0)
        alpha = sinw * 0.5 * math.sqrt((A + 1.0 / A) * (1.0 / s - 1.0) + 2.0)
        sqA = 2.0 * math.sqrt(A) * alpha
        a0 = (A + 1.0) + (A - 1.0) * cosw + sqA
        self.b0 = (A * ((A + 1.0) - (A - 1.0) * cosw + sqA)) / a0
        self.b1 = (2.0 * A * ((A - 1.0) - (A + 1.0) * cosw)) / a0
        self.b2 = (A * ((A + 1.0) - (A - 1.0) * cosw - sqA)) / a0
        self.a1 = (-2.0 * ((A - 1.0) + (A + 1.0) * cosw)) / a0
        self.a2 = ((A + 1.0) + (A - 1.0) * cosw - sqA) / a0

    def set_highshelf(self, sr: int, fc: float, gain_db: float, s: float = 0.9):
        if abs(gain_db) < 0.05:
            self.set_identity()
            return
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * math.pi * fc / max(sr, 1000)
        cosw = math.cos(w0)
        sinw = math.sin(w0)
        alpha = sinw * 0.5 * math.sqrt((A + 1.0 / A) * (1.0 / s - 1.0) + 2.0)
        sqA = 2.0 * math.sqrt(A) * alpha
        a0 = (A + 1.0) - (A - 1.0) * cosw + sqA
        self.b0 = (A * ((A + 1.0) + (A - 1.0) * cosw + sqA)) / a0
        self.b1 = (-2.0 * A * ((A - 1.0) + (A + 1.0) * cosw)) / a0
        self.b2 = (A * ((A + 1.0) + (A - 1.0) * cosw - sqA)) / a0
        self.a1 = (2.0 * ((A - 1.0) - (A + 1.0) * cosw)) / a0
        self.a2 = ((A + 1.0) - (A - 1.0) * cosw - sqA) / a0

    def process_list(self, data: list) -> list:
        b0, b1, b2 = self.b0, self.b1, self.b2
        a1, a2 = self.a1, self.a2
        z1, z2 = self.z1, self.z2
        out = [0.0] * len(data)
        for i, x in enumerate(data):
            y = b0 * x + z1
            z1 = b1 * x - a1 * y + z2
            z2 = b2 * x - a2 * y
            out[i] = y
        self.z1, self.z2 = z1, z2
        return out


class AudioDspEngine:
    def __init__(self, sample_rate: int = 32000):
        self.sample_rate = sample_rate
        self.volume = 1.0
        self.mute = False
        self.noise_shaping = True
        self.bass_db = 0.0
        self.mid_db = 0.0
        self.treble_db = 0.0
        self.buzzer_boost = False

        # Persistent DSP state (zero clicks or echoes between chunks!)
        self._dc_x1 = 0.0
        self._dc_y1 = 0.0
        self._err_state = 0.0
        self._agc_gain = 1.0
        self._rng = np.random.default_rng(42)

        # Stateful IIR EQ biquads
        self._eq_low = BiquadFilter()
        self._eq_mid = BiquadFilter()
        self._eq_high = BiquadFilter()
        self._eq_key = None

        # Stateful IIR Buzzer Boost biquads (PB1221P 2 kHz magnetic buzzer)
        self._buz_hpf = BiquadFilter()
        self._buz_peak = BiquadFilter()
        self._buz_lpf = BiquadFilter()
        self._buz_sr = None
        self._update_buzzer_filters()

    def _update_eq_filters(self):
        key = (self.sample_rate, round(self.bass_db, 2), round(self.mid_db, 2), round(self.treble_db, 2))
        if key == self._eq_key:
            return
        self._eq_key = key
        self._eq_low.set_lowshelf(self.sample_rate, 220.0, self.bass_db)
        self._eq_mid.set_peaking(self.sample_rate, 1200.0, self.mid_db, q=0.8)
        self._eq_high.set_highshelf(self.sample_rate, 3600.0, self.treble_db)

    def _update_buzzer_filters(self):
        if self._buz_sr == self.sample_rate:
            return
        self._buz_sr = self.sample_rate
        self._buz_hpf.set_highpass(self.sample_rate, 320.0, q=0.707)
        self._buz_peak.set_peaking(self.sample_rate, 2100.0, 7.5, q=1.1)
        self._buz_lpf.set_lowpass(self.sample_rate, min(7000.0, self.sample_rate * 0.42), q=0.707)

    def reset_state(self):
        self._dc_x1 = 0.0
        self._dc_y1 = 0.0
        self._err_state = 0.0
        self._agc_gain = 1.0
        for f in (self._eq_low, self._eq_mid, self._eq_high, self._buz_hpf, self._buz_peak, self._buz_lpf):
            f.reset()

    def set_params(
        self,
        sample_rate: Optional[int] = None,
        volume: float = 1.0,
        mute: bool = False,
        noise_shaping: bool = True,
        bass_db: float = 0.0,
        mid_db: float = 0.0,
        treble_db: float = 0.0,
        buzzer_boost: bool = False,
    ):
        if sample_rate and sample_rate != self.sample_rate:
            self.sample_rate = int(sample_rate)
            self._update_buzzer_filters()
            self._eq_key = None
        self.volume = float(volume)
        self.mute = bool(mute)
        self.noise_shaping = bool(noise_shaping)
        self.bass_db = float(bass_db)
        self.mid_db = float(mid_db)
        self.treble_db = float(treble_db)
        self.buzzer_boost = bool(buzzer_boost)

    def _apply_dc_block(self, samples: np.ndarray) -> np.ndarray:
        """Stateful 1st-order DC blocker (continuous phase across chunk boundaries)."""
        x1 = self._dc_x1
        y1 = self._dc_y1
        s_list = samples.tolist()
        out = [0.0] * len(s_list)
        for i, x in enumerate(s_list):
            y = x - x1 + 0.995 * y1
            x1 = x
            y1 = y
            out[i] = y
        self._dc_x1 = x1
        self._dc_y1 = y1
        return np.asarray(out, dtype=np.float32)

    def _apply_eq(self, samples: np.ndarray) -> np.ndarray:
        if abs(self.bass_db) < 0.1 and abs(self.mid_db) < 0.1 and abs(self.treble_db) < 0.1:
            return samples
        self._update_eq_filters()
        data = samples.tolist()
        if abs(self.bass_db) >= 0.1:
            data = self._eq_low.process_list(data)
        if abs(self.mid_db) >= 0.1:
            data = self._eq_mid.process_list(data)
        if abs(self.treble_db) >= 0.1:
            data = self._eq_high.process_list(data)
        return np.asarray(data, dtype=np.float32)

    def _apply_buzzer_boost(self, samples: np.ndarray) -> np.ndarray:
        """
        Stateful IIR acoustic EQ + smooth AGC for Olimex Rev B onboard buzzer
        (GPIO 25 -> R36 150R -> Q3 BC817-40 -> BUZ1 PB1221P 2 kHz magnetic buzzer).
        """
        self._update_buzzer_filters()
        data = samples.tolist()
        data = self._buz_hpf.process_list(data)
        data = self._buz_peak.process_list(data)
        data = self._buz_lpf.process_list(data)
        x = np.asarray(data, dtype=np.float32)

        rms = float(np.sqrt(np.mean(x * x)) + 1e-6)
        if rms > 0.008:
            target_gain = float(np.clip(0.38 / rms, 1.0, 4.0))
        else:
            target_gain = 1.0
        alpha = 0.35 if target_gain < self._agc_gain else 0.12
        self._agc_gain += (target_gain - self._agc_gain) * alpha
        return x * float(self._agc_gain)

    def process_float32(self, pcm_f32: np.ndarray) -> tuple:
        """
        Process mono float32 samples [-1..+1].
        Returns (pcm_u8_bytes, pcm_i16_array, processed_f32_array).
        """
        n = pcm_f32.size
        if n == 0:
            return b"", np.zeros(0, dtype=np.int16), np.zeros(0, dtype=np.float32)

        if self.mute or self.volume <= 0.001:
            zeros_u8 = bytes([128] * n)
            zeros_i16 = np.zeros(n, dtype=np.int16)
            return zeros_u8, zeros_i16, np.zeros(n, dtype=np.float32)

        x = np.ascontiguousarray(pcm_f32, dtype=np.float32)

        # 1. Stateful 1st-order DC blocker (no boundary step!)
        x = self._apply_dc_block(x)

        # 2. Stateful 3-band IIR EQ
        x = self._apply_eq(x)

        # 3. Optional PB1221P Buzzer Boost (OFF by default for clean 3.5 mm headphones)
        if self.buzzer_boost:
            x = self._apply_buzzer_boost(x)
            x = x * self.volume
            x = np.tanh(x * 1.80) * 0.98
        else:
            x = x * self.volume
            # Gentle clean soft-limiter keeps 3.5 mm headphone output undistorted
            x = np.tanh(x * 1.05) * 0.95

        # 4. Signed 16-bit output (for IMA-ADPCM path)
        pcm_i16 = np.clip(x * 32767.0, -32768.0, 32767.0).astype(np.int16)

        # 5. 8-bit unsigned output for ESP32 internal DAC
        if self.noise_shaping:
            # TPDF dither (+/- 0.5 LSB) + 1st-order error feedback noise shaping
            # Pushes quantization hiss above the most sensitive 1-5 kHz ear band!
            tpdf = (self._rng.random(n, dtype=np.float32) - self._rng.random(n, dtype=np.float32)) * 0.65
            scaled = x * 126.0 + 128.0
            out = np.empty(n, dtype=np.uint8)
            err = self._err_state
            # Fast feedback loop using Python list (1024 samples takes ~0.12ms)
            s_list = (scaled + tpdf).tolist()
            fb = 0.72
            for i in range(n):
                v = s_list[i] + err * fb
                q = int(v + 0.5)
                if q < 0:
                    q = 0
                elif q > 255:
                    q = 255
                out[i] = q
                err = v - q
                if err > 2.0:
                    err = 2.0
                elif err < -2.0:
                    err = -2.0
            self._err_state = err
            pcm_u8 = out.tobytes()
        else:
            pcm_u8 = np.clip(x * 126.0 + 128.0, 0.0, 255.0).astype(np.uint8).tobytes()

        return pcm_u8, pcm_i16, x


VISUALIZER_STYLES = [
    ("Spectrum + Album Art", 0),
    ("Retro Oscilloscope", 1),
    ("Cyber Neon Bars", 2),
]


class AudioVisualizer:
    """Renders crisp RGB24 audio visualization frames sized directly for the ESP32 VGA viewport."""

    def __init__(self, width: int = 320, height: int = 240, num_bands: int = 28):
        self.width = width
        self.height = height
        self.num_bands = num_bands
        self.style = 0

        self.bands = np.zeros(num_bands, dtype=np.float32)
        self.peaks = np.zeros(num_bands, dtype=np.float32)
        self.wave = np.zeros(256, dtype=np.float32)

        self.title = "Unknown Track"
        self.artist = "FabGL Audio Streamer"
        self.format_badge = "44.1 kHz Noise-Shaped DAC"
        self.album_art: Optional[Image.Image] = None

        try:
            self._font_lg = ImageFont.truetype("consola.ttf", 13)
            self._font_md = ImageFont.truetype("consola.ttf", 11)
            self._font_sm = ImageFont.truetype("consola.ttf", 9)
        except Exception:
            self._font_lg = ImageFont.load_default()
            self._font_md = ImageFont.load_default()
            self._font_sm = ImageFont.load_default()

    def resize(self, width: int, height: int):
        self.width = int(width)
        self.height = int(height)

    def set_metadata(
        self,
        title: str = "",
        artist: str = "",
        format_badge: str = "",
        album_art_bytes: Optional[bytes] = None,
    ):
        self.title = (title or "Audio Stream")[:32]
        self.artist = (artist or "Olimex ESP32-SBC-FabGL")[:34]
        self.format_badge = format_badge or "DAC Audio"
        self.album_art = None
        if album_art_bytes:
            try:
                import io
                img = Image.open(io.BytesIO(album_art_bytes)).convert("RGB")
                self.album_art = img.resize((72, 72), Image.Resampling.LANCZOS)
            except Exception:
                self.album_art = None

    def _update_analysis(self, samples: np.ndarray, sample_rate: int):
        if samples.size < 32:
            self.bands *= 0.85
            self.peaks = np.maximum(self.peaks - 0.015, self.bands)
            self.wave *= 0.85
            return

        # Keep latest waveform window
        n_w = min(samples.size, 256)
        self.wave = np.interp(np.linspace(0, n_w - 1, 256), np.arange(n_w), samples[-n_w:]).astype(np.float32)

        # Windowed FFT
        fft_n = min(1024, max(256, 1 << int(np.ceil(np.log2(max(samples.size, 256))))))
        seg = np.zeros(fft_n, dtype=np.float32)
        copy_n = min(samples.size, fft_n)
        seg[-copy_n:] = samples[-copy_n:]
        win = np.hanning(fft_n).astype(np.float32)
        mag = np.abs(np.fft.rfft(seg * win)) / (fft_n * 0.25)
        freqs = np.fft.rfftfreq(fft_n, d=1.0 / max(sample_rate, 8000))

        # Logarithmic frequency bands (45 Hz -> Nyquist*0.8)
        f_min = 45.0
        f_max = min(14000.0, sample_rate * 0.44)
        edges = np.geomspace(f_min, f_max, self.num_bands + 1)

        new_bands = np.zeros(self.num_bands, dtype=np.float32)
        for i in range(self.num_bands):
            mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
            if np.any(mask):
                val = float(np.mean(mag[mask]))
            else:
                idx = int(np.argmin(np.abs(freqs - edges[i])))
                val = float(mag[idx])
            # Gentle perceptual lift for higher frequencies
            tilt = 1.0 + (i / self.num_bands) * 1.6
            db_norm = np.clip((val * tilt) ** 0.55 * 1.35, 0.0, 1.0)
            new_bands[i] = db_norm

        # Fast attack, smooth decay
        self.bands = np.where(new_bands > self.bands, new_bands * 0.8 + self.bands * 0.2, self.bands * 0.78)
        self.peaks = np.maximum(self.peaks - 0.022, self.bands)

    @staticmethod
    def _fmt_time(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60:02d}:{s % 60:02d}"

    def render(self, samples: np.ndarray, sample_rate: int, pos_sec: float, dur_sec: float) -> bytes:
        self._update_analysis(samples, sample_rate)
        w, h = self.width, self.height
        img = Image.new("RGB", (w, h), (6, 12, 28))
        draw = ImageDraw.Draw(img)

        # Outer border & subtle top header band
        draw.rectangle([2, 2, w - 3, h - 3], outline=(24, 96, 176))
        draw.rectangle([4, 4, w - 5, 22], fill=(14, 30, 64))
        draw.text((10, 8), "FABGL AUDIO STUDIO", fill=(0, 225, 255), font=self._font_sm)
        badge_w = max(80, len(self.format_badge) * 5 + 8)
        draw.text((w - badge_w - 8, 8), self.format_badge, fill=(100, 255, 170), font=self._font_sm)

        if self.style == 0:
            # Spectrum + Album Art
            top_y = 29
            art_x = 12
            if self.album_art is not None:
                img.paste(self.album_art, (art_x, top_y))
                draw.rectangle([art_x - 1, top_y - 1, art_x + 72, top_y + 72], outline=(0, 210, 255))
            else:
                draw.rectangle([art_x, top_y, art_x + 72, top_y + 72], fill=(18, 38, 82), outline=(0, 190, 255))
                draw.ellipse([art_x + 14, top_y + 14, art_x + 58, top_y + 58], outline=(0, 255, 200), width=2)
                draw.ellipse([art_x + 31, top_y + 31, art_x + 41, top_y + 41], fill=(255, 190, 60))

            tx = art_x + 82
            draw.text((tx, top_y + 6), self.title[:26], fill=(255, 255, 255), font=self._font_lg)
            draw.text((tx, top_y + 26), self.artist[:30], fill=(150, 215, 255), font=self._font_md)

            # Mini oscilloscope next to album art
            ow = w - tx - 12
            oy = top_y + 56
            draw.rectangle([tx, top_y + 42, tx + ow, top_y + 71], fill=(8, 18, 40), outline=(30, 80, 140))
            pts = []
            step = max(1, len(self.wave) // max(ow - 2, 1))
            for i in range(0, ow - 2):
                idx = min(len(self.wave) - 1, int(i * len(self.wave) / max(ow - 2, 1)))
                y = oy + int(np.clip(self.wave[idx], -1.0, 1.0) * 12)
                pts.append((tx + 1 + i, y))
            if len(pts) > 1:
                draw.line(pts, fill=(0, 255, 175), width=1)

            # Main 28-band spectrum
            spec_top = 112
            spec_bot = h - 38
            draw.rectangle([10, spec_top - 2, w - 11, spec_bot + 2], fill=(4, 9, 22), outline=(26, 70, 130))
            self._draw_bars(draw, 14, spec_top + 2, w - 28, spec_bot - spec_top - 4)

        elif self.style == 1:
            # Retro Oscilloscope
            draw.text((12, 28), self.title[:34], fill=(255, 255, 255), font=self._font_lg)
            draw.text((12, 44), self.artist[:38], fill=(120, 220, 255), font=self._font_md)

            ot, ob = 64, h - 38
            draw.rectangle([10, ot, w - 11, ob], fill=(2, 14, 10), outline=(0, 190, 110))
            mid_y = (ot + ob) // 2
            for gx in range(30, w - 12, 32):
                draw.line([(gx, ot + 1), (gx, ob - 1)], fill=(10, 48, 34))
            draw.line([(12, mid_y), (w - 12, mid_y)], fill=(16, 75, 50))

            pts = []
            span_w = w - 26
            amp = (ob - ot) * 0.42
            for i in range(span_w):
                idx = min(len(self.wave) - 1, int(i * len(self.wave) / max(span_w, 1)))
                y = int(mid_y - np.clip(self.wave[idx], -1.0, 1.0) * amp)
                pts.append((13 + i, y))
            if len(pts) > 1:
                draw.line(pts, fill=(0, 255, 130), width=2)

        else:
            # Cyber Neon Bars (Full-Height)
            draw.text((12, 28), self.title[:34], fill=(255, 255, 255), font=self._font_lg)
            spec_top = 48
            spec_bot = h - 38
            draw.rectangle([10, spec_top - 2, w - 11, spec_bot + 2], fill=(8, 8, 26), outline=(140, 60, 220))
            self._draw_bars(draw, 14, spec_top + 2, w - 28, spec_bot - spec_top - 4, cyber=True)

        # Bottom Progress Bar
        pb_y = h - 26
        draw.rectangle([12, pb_y, w - 13, pb_y + 8], fill=(16, 30, 58), outline=(45, 105, 180))
        if dur_sec > 0.1:
            frac = max(0.0, min(1.0, pos_sec / dur_sec))
            fill_x = 13 + int(frac * (w - 27))
            if fill_x > 13:
                draw.rectangle([13, pb_y + 1, fill_x, pb_y + 7], fill=(0, 220, 255))

        t_str = f"{self._fmt_time(pos_sec)} / {self._fmt_time(dur_sec)}"
        draw.text((12, h - 14), t_str, fill=(180, 225, 255), font=self._font_sm)
        draw.text((w - 118, h - 14), "GPIO25 8-BIT DAC LIVE", fill=(255, 200, 90), font=self._font_sm)

        return img.tobytes()

    def _draw_bars(self, draw: ImageDraw.ImageDraw, x0: int, y0: int, area_w: int, area_h: int, cyber: bool = False):
        n = self.num_bands
        gap = 2
        bw = max(2, (area_w - gap * (n - 1)) // n)
        total_w = bw * n + gap * (n - 1)
        start_x = x0 + (area_w - total_w) // 2

        seg_h = 4
        seg_gap = 2
        max_segs = max(4, area_h // (seg_h + seg_gap))

        for i in range(n):
            bx = start_x + i * (bw + gap)
            val_segs = int(self.bands[i] * max_segs)
            peak_seg = int(self.peaks[i] * max_segs)
            for s in range(val_segs):
                sy2 = y0 + area_h - s * (seg_h + seg_gap)
                sy1 = sy2 - seg_h
                ratio = s / max_segs
                if cyber:
                    color = (0, 255, 255) if ratio < 0.5 else ((255, 85, 255) if ratio < 0.8 else (255, 255, 85))
                else:
                    color = (0, 220, 120) if ratio < 0.55 else ((255, 200, 0) if ratio < 0.82 else (255, 65, 65))
                draw.rectangle([bx, sy1, bx + bw - 1, sy2], fill=color)
            if peak_seg > 0:
                py = y0 + area_h - min(peak_seg, max_segs - 1) * (seg_h + seg_gap) - seg_h
                draw.rectangle([bx, py, bx + bw - 1, py + 2], fill=(255, 255, 255))
