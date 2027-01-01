"""
Media Sources: FFmpeg Video/Audio Decoder & Live Desktop Capture + WASAPI Audio
===============================================================================
Features:
  - FFmpegProbe: duration, resolution, fps, codecs, ID3 tags & album art
  - Aspect ratio handling: 'fit' (letterbox), 'crop' (center 4:3), 'stretch'
  - High-quality lanczos / area downscaling from 4K to 320x240 / 400x300
  - Float32 mono audio stream for exact A/V sync & zero-restart DSP/EQ/Volume
  - Live Desktop screen capture (multi-monitor mss) + WASAPI loopback audio
"""

import json
import queue
import shutil
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple
import numpy as np

try:
    import mss
    MSS_AVAILABLE = True
except ImportError:
    MSS_AVAILABLE = False

# NOTE: Never import `soundcard` at module import time!
# On Windows, importing soundcard calls CoInitializeEx(COINIT_MULTITHREADED) on the
# calling (Qt main) thread, which deadlocks native STA QFileDialog (IFileOpenDialog).
# Import it strictly lazily inside the background audio loopback worker thread.


class FFmpegProbe:
    @staticmethod
    def get_media_info(file_path: str) -> Dict:
        ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
        cmd = [
            ffprobe_bin,
            "-v", "error",
            "-show_entries",
            "format=duration,format_name,bit_rate:format_tags=title,artist,album:"
            "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels,disposition",
            "-of", "json",
            file_path,
        ]
        info = {
            "file_path": file_path,
            "duration": 0.0,
            "width": 0,
            "height": 0,
            "fps": 30.0,
            "has_video": False,
            "has_audio": False,
            "video_codec": "",
            "audio_codec": "",
            "sample_rate": 44100,
            "title": "",
            "artist": "",
            "album": "",
            "has_cover": False,
            "format_name": "",
        }
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=6.0)
            data = json.loads(res.stdout or "{}")
            fmt = data.get("format", {})
            info["duration"] = float(fmt.get("duration", 0.0) or 0.0)
            info["format_name"] = fmt.get("format_name", "")
            tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
            info["title"] = tags.get("title", "")
            info["artist"] = tags.get("artist", "")
            info["album"] = tags.get("album", "")

            for s in data.get("streams", []):
                ctype = s.get("codec_type")
                disp = s.get("disposition") or {}
                if ctype == "video":
                    if disp.get("attached_pic"):
                        info["has_cover"] = True
                    elif not info["has_video"]:
                        info["has_video"] = True
                        info["width"] = int(s.get("width", 320) or 320)
                        info["height"] = int(s.get("height", 240) or 240)
                        info["video_codec"] = s.get("codec_name", "")
                        r_fps = s.get("r_frame_rate", "30/1")
                        if "/" in r_fps:
                            num, den = r_fps.split("/")
                            info["fps"] = float(num) / max(float(den), 1.0)
                        else:
                            info["fps"] = float(r_fps or 30.0)
                elif ctype == "audio" and not info["has_audio"]:
                    info["has_audio"] = True
                    info["audio_codec"] = s.get("codec_name", "")
                    info["sample_rate"] = int(s.get("sample_rate", 44100) or 44100)
        except Exception:
            pass
        return info

    @staticmethod
    def extract_cover_art(file_path: str) -> Optional[bytes]:
        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        cmd = [
            ffmpeg_bin, "-v", "error", "-i", file_path,
            "-an", "-map", "0:v:0", "-frames:v", "1",
            "-vf", "scale=96:96:force_original_aspect_ratio=decrease",
            "-f", "image2pipe", "-vcodec", "png", "-",
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4.0)
            if res.returncode == 0 and res.stdout:
                return res.stdout
        except Exception:
            pass
        return None


def build_scale_filter(target_w: int, target_h: int, aspect_mode: str = "fit") -> str:
    """Build crisp FFmpeg scaling filter respecting aspect ratio."""
    flags = "lanczos+accurate_rnd"
    if aspect_mode == "crop":
        return (
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags={flags},"
            f"crop={target_w}:{target_h}"
        )
    if aspect_mode == "stretch":
        return f"scale={target_w}:{target_h}:flags={flags}"
    # Default: 'fit' (letterbox with black bars)
    return (
        f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease:flags={flags},"
        f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:black"
    )


class FFmpegMediaSource:
    def __init__(self, ffmpeg_bin: Optional[str] = None):
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg") or "ffmpeg"
        self.video_proc: Optional[subprocess.Popen] = None
        self.audio_proc: Optional[subprocess.Popen] = None
        self.audio_thread: Optional[threading.Thread] = None
        self.audio_stop_event = threading.Event()
        self.audio_buf = bytearray()
        self.audio_lock = threading.Lock()
        self.media_info: Dict = {}
        self.cover_art: Optional[bytes] = None
        self.current_file: Optional[str] = None
        self.audio_sample_rate = 32000

    def open_media(self, file_path: str) -> Dict:
        self.close()
        self.current_file = file_path
        self.media_info = FFmpegProbe.get_media_info(file_path)
        self.cover_art = None
        if self.media_info.get("has_cover"):
            self.cover_art = FFmpegProbe.extract_cover_art(file_path)
        return self.media_info

    def _audio_reader(self, proc: subprocess.Popen, max_buf_bytes: int):
        chunk_bytes = 4096
        while not self.audio_stop_event.is_set():
            try:
                if not proc.stdout:
                    break
                # Backpressure so we don't allocate unbounded RAM when paused
                while not self.audio_stop_event.is_set():
                    with self.audio_lock:
                        cur_len = len(self.audio_buf)
                    if cur_len < max_buf_bytes:
                        break
                    time.sleep(0.01)
                if self.audio_stop_event.is_set():
                    break
                data = proc.stdout.read(chunk_bytes)
                if not data:
                    break
                with self.audio_lock:
                    self.audio_buf.extend(data)
            except Exception:
                break

    def start_pipeline(
        self,
        start_time: float = 0.0,
        target_fps: float = 30.0,
        audio_sample_rate: int = 32000,
        scale_w: int = 320,
        scale_h: int = 240,
        aspect_mode: str = "fit",
        audio_only: bool = False,
    ):
        self.close()
        if not self.current_file:
            return
        self.audio_sample_rate = int(audio_sample_rate)
        self.audio_stop_event.clear()
        with self.audio_lock:
            self.audio_buf.clear()

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        # Video decoder pipe
        if not audio_only and self.media_info.get("has_video", False):
            v_cmd = [self.ffmpeg_bin, "-threads", "0"]
            if start_time > 0.05:
                v_cmd.extend(["-ss", f"{start_time:.3f}"])
            vf = f"fps={target_fps:.2f},{build_scale_filter(scale_w, scale_h, aspect_mode)}"
            v_cmd.extend([
                "-i", self.current_file,
                "-an", "-sn", "-dn",
                "-vf", vf,
                "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-v", "error", "-",
            ])
            self.video_proc = subprocess.Popen(
                v_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=scale_w * scale_h * 3 * 4,
                creationflags=creationflags,
            )

        # Float32 mono audio decoder pipe
        if self.media_info.get("has_audio", False):
            a_cmd = [self.ffmpeg_bin, "-threads", "2"]
            if start_time > 0.05:
                a_cmd.extend(["-ss", f"{start_time:.3f}"])
            a_cmd.extend([
                "-i", self.current_file,
                "-vn", "-sn", "-dn",
                "-ar", str(self.audio_sample_rate),
                "-ac", "1",
                "-f", "f32le",
                "-v", "error", "-",
            ])
            self.audio_proc = subprocess.Popen(
                a_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=self.audio_sample_rate * 4 * 2,
                creationflags=creationflags,
            )
            max_buf = self.audio_sample_rate * 4 * 2  # Max 2 seconds queued
            self.audio_thread = threading.Thread(
                target=self._audio_reader,
                args=(self.audio_proc, max_buf),
                daemon=True,
            )
            self.audio_thread.start()

    def read_video_frame(self, frame_size: int) -> Optional[bytes]:
        if not self.video_proc or not self.video_proc.stdout:
            return None
        try:
            buf = bytearray()
            while len(buf) < frame_size:
                chunk = self.video_proc.stdout.read(frame_size - len(buf))
                if not chunk:
                    return None
                buf.extend(chunk)
            return bytes(buf)
        except Exception:
            return None

    def read_audio_samples(self, num_samples: int, wait_ms: float = 0.0, strict: bool = False) -> Tuple[Optional[np.ndarray], bool]:
        """Read exact number of float32 mono samples. Returns (array_or_None, eof)."""
        need_bytes = num_samples * 4
        deadline = time.time() + (wait_ms / 1000.0)
        while True:
            with self.audio_lock:
                avail = len(self.audio_buf)
                if avail >= need_bytes:
                    raw = bytes(self.audio_buf[:need_bytes])
                    del self.audio_buf[:need_bytes]
                    return np.frombuffer(raw, dtype=np.float32).copy(), False
            alive = self.audio_thread is not None and self.audio_thread.is_alive()
            if not alive:
                # Drain remaining samples cleanly
                with self.audio_lock:
                    if len(self.audio_buf) >= 4:
                        aligned = (len(self.audio_buf) // 4) * 4
                        raw = bytes(self.audio_buf[:aligned])
                        self.audio_buf.clear()
                        arr = np.frombuffer(raw, dtype=np.float32)
                        out = np.zeros(num_samples, dtype=np.float32)
                        out[:min(num_samples, arr.size)] = arr[:num_samples]
                        return out, False
                return np.zeros(num_samples, dtype=np.float32), True
            if time.time() >= deadline:
                if strict:
                    # Do NOT zero-pad partial audio chunks while decoder is still alive!
                    return None, False
                # Return partial or silence without blocking video
                with self.audio_lock:
                    aligned = (len(self.audio_buf) // 4) * 4
                    if aligned > 0:
                        raw = bytes(self.audio_buf[:aligned])
                        del self.audio_buf[:aligned]
                        arr = np.frombuffer(raw, dtype=np.float32)
                        out = np.zeros(num_samples, dtype=np.float32)
                        out[:min(num_samples, arr.size)] = arr[:num_samples]
                        return out, False
                return np.zeros(num_samples, dtype=np.float32), False
            time.sleep(0.002)

    def close(self):
        self.audio_stop_event.set()
        for proc in (self.video_proc, self.audio_proc):
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=0.3)
                except Exception:
                    pass
        self.video_proc = None
        self.audio_proc = None
        if self.audio_thread and self.audio_thread.is_alive():
            self.audio_thread.join(timeout=0.3)
        self.audio_thread = None
        with self.audio_lock:
            self.audio_buf.clear()


class ScreenCaptureSource:
    """Multi-monitor live desktop capture with optional WASAPI loopback system audio."""

    def __init__(self):
        self.monitor_idx = 1
        self.audio_enabled = False
        self.sample_rate = 22050
        self.last_rms = 0.0
        self._audio_thread: Optional[threading.Thread] = None
        self._audio_stop = threading.Event()
        self._audio_buf = np.zeros(0, dtype=np.float32)
        self._audio_lock = threading.Lock()
        self._sct = None

    @staticmethod
    def list_monitors() -> List[Dict]:
        if not MSS_AVAILABLE:
            return [{"index": 0, "label": "Primary Monitor (mss unavailable)"}]
        try:
            with mss.mss() as sct:
                out = []
                for idx, m in enumerate(sct.monitors):
                    if idx == 0:
                        label = f"All Monitors ({m['width']}×{m['height']})"
                    else:
                        label = f"Display {idx} ({m['width']}×{m['height']})"
                    out.append({"index": idx, "label": label, "width": m["width"], "height": m["height"]})
                return out
        except Exception:
            return [{"index": 1, "label": "Display 1"}]

    def start_audio(self, sample_rate: int = 22050) -> bool:
        self.stop_audio()
        self.sample_rate = int(sample_rate)
        self._audio_stop.clear()
        with self._audio_lock:
            self._audio_buf = np.zeros(0, dtype=np.float32)
        self._audio_thread = threading.Thread(target=self._loopback_worker, daemon=True)
        self._audio_thread.start()
        self.audio_enabled = True
        return True

    def _loopback_worker(self):
        """Captures native 48 kHz stereo WASAPI loopback on a dedicated MTA thread."""
        try:
            import soundcard as sc
            speaker = sc.default_speaker()
            mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            cap_sr = 48000
            block_48k = 960  # 20 ms chunks for low-jitter continuous audio
            with mic.recorder(samplerate=cap_sr, channels=2, blocksize=block_48k) as rec:
                while not self._audio_stop.is_set():
                    data = rec.record(numframes=block_48k)
                    if data is None or data.size == 0:
                        continue
                    if data.ndim == 2 and data.shape[1] >= 2:
                        mono_48k = (data[:, 0] + data[:, 1]) * 0.5
                    elif data.ndim == 2:
                        mono_48k = data[:, 0]
                    else:
                        mono_48k = data
                    mono_48k = np.ascontiguousarray(mono_48k, dtype=np.float32)
                    if self.sample_rate != cap_sr:
                        out_len = max(1, int(round(mono_48k.size * self.sample_rate / cap_sr)))
                        x_old = np.linspace(0.0, 1.0, mono_48k.size, endpoint=False)
                        x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
                        mono = np.interp(x_new, x_old, mono_48k).astype(np.float32)
                    else:
                        mono = mono_48k
                    self.last_rms = float(np.sqrt(np.mean(mono * mono)))
                    with self._audio_lock:
                        # Keep at most ~0.8s buffered so latency stays super tight without drops
                        max_keep = int(self.sample_rate * 0.8)
                        if self._audio_buf.size > max_keep:
                            self._audio_buf = self._audio_buf[-(max_keep // 2):]
                        self._audio_buf = np.concatenate((self._audio_buf, mono))
        except Exception as e:
            print(f"[WASAPI Loopback] {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            self.audio_enabled = False

    def read_audio_samples(self, num_samples: int, strict: bool = False) -> Optional[np.ndarray]:
        with self._audio_lock:
            if self._audio_buf.size >= num_samples:
                out = self._audio_buf[:num_samples].copy()
                self._audio_buf = self._audio_buf[num_samples:]
                return out
            if strict:
                # Never punch a silence hole into an active syllable!
                return None
            if self._audio_buf.size > 0:
                out = np.zeros(num_samples, dtype=np.float32)
                out[:self._audio_buf.size] = self._audio_buf
                self._audio_buf = np.zeros(0, dtype=np.float32)
                return out
        return np.zeros(num_samples, dtype=np.float32)

    def stop_audio(self):
        self._audio_stop.set()
        if self._audio_thread and self._audio_thread.is_alive():
            self._audio_thread.join(timeout=0.6)
        self._audio_thread = None
        self.audio_enabled = False
        self.last_rms = 0.0

    def capture_with_sct(
        self,
        sct,
        target_w: int = 320,
        target_h: int = 240,
        aspect_mode: str = "fit",
    ) -> Tuple[Optional[bytes], int, int]:
        try:
            mons = sct.monitors
            idx = self.monitor_idx if 0 <= self.monitor_idx < len(mons) else (1 if len(mons) > 1 else 0)
            shot = sct.grab(mons[idx])
            from PIL import Image
            img = Image.frombytes("RGB", (shot.width, shot.height), shot.bgra, "raw", "BGRX")
            if shot.width != target_w or shot.height != target_h:
                if aspect_mode == "stretch":
                    img = img.resize((target_w, target_h), Image.Resampling.BILINEAR)
                elif aspect_mode == "crop":
                    src_ar = shot.width / max(shot.height, 1)
                    dst_ar = target_w / max(target_h, 1)
                    if src_ar > dst_ar:
                        new_w = int(shot.height * dst_ar)
                        left = (shot.width - new_w) // 2
                        img = img.crop((left, 0, left + new_w, shot.height))
                    else:
                        new_h = int(shot.width / dst_ar)
                        top = (shot.height - new_h) // 2
                        img = img.crop((0, top, shot.width, top + new_h))
                    img = img.resize((target_w, target_h), Image.Resampling.BILINEAR)
                else:
                    img.thumbnail((target_w, target_h), Image.Resampling.BILINEAR)
                    canvas = Image.new("RGB", (target_w, target_h), (0, 0, 0))
                    canvas.paste(img, ((target_w - img.width) // 2, (target_h - img.height) // 2))
                    img = canvas
            return img.tobytes(), target_w, target_h
        except Exception as e:
            print(f"[ScreenCapture] {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            return None, 0, 0

    def capture_frame(
        self,
        target_w: int = 320,
        target_h: int = 240,
        aspect_mode: str = "fit",
    ) -> Tuple[Optional[bytes], int, int]:
        if not MSS_AVAILABLE:
            return None, 0, 0
        if self._sct is None:
            self._sct = mss.mss()
        return self.capture_with_sct(self._sct, target_w, target_h, aspect_mode)

    def close(self):
        self.stop_audio()
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None
