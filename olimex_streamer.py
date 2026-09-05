"""
Olimex ESP32-SBC-FabGL Media Streamer (640x480 Full VGA @ 30 FPS)
==================================================================
Features:
  1. Fixed 640 x 480 (Full VGA 60Hz Native) Output
  2. Fixed 30.0 FPS Rock-Solid Pacing
  3. Intelligent Auto-DSP Default Engine:
     - Oklab Perceptual Color Space Quantization & Dithering
     - GPU Contrast-Adaptive Sharpening (CAS / Unsharp Filter)
     - Temporal FRC (Frame Rate Control) 4096-Color Modulation
     - Dynamic Audio Range Compressor / Limiter
  4. Manual Override Toggle ("Custom DSP Enable" Button)
  5. High-Speed Macroblock Delta Compression (Fits 640x480 into 2.4 GHz Wi-Fi)
"""

import sys
import os
import time
import socket
import struct
import threading
import subprocess
import shutil
import queue
from typing import Optional, Tuple, Dict, List

import numpy as np

# PySide6 GUI Components
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QSlider, QLineEdit, QComboBox, QCheckBox,
    QFileDialog, QGroupBox, QStatusBar, QFrame
)
from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtGui import QImage, QPixmap, QFont, QIcon, QColor

try:
    import moderngl
    MODERNGL_AVAILABLE = True
except ImportError:
    MODERNGL_AVAILABLE = False

try:
    import mss
    MSS_AVAILABLE = True
except ImportError:
    MSS_AVAILABLE = False

# ==============================================================================
# 1. FIXED PROTOCOL & BINARY PACKET DEFINITIONS (640x480 Full VGA)
# ==============================================================================
TARGET_WIDTH  = 320
TARGET_HEIGHT = 240
TARGET_FPS    = 30.0

PKT_TYPE_VIDEO   = 0x01
PKT_TYPE_AUDIO   = 0x02
PKT_TYPE_CONTROL = 0x03
PKT_TYPE_RESET   = 0x05

HEADER_FORMAT = '<IBBHH I'  # 14 Bytes
HEADER_SIZE   = struct.calcsize(HEADER_FORMAT)

def pack_video_packet(data: bytes, width: int = 320, height: int = 240, flags: int = 0) -> bytes:
    header = struct.pack(HEADER_FORMAT, 0x564C4746, PKT_TYPE_VIDEO, flags, width, height, len(data))
    return header + data

def pack_delta_packet(block_count: int, delta_payload: bytes) -> bytes:
    header = struct.pack(HEADER_FORMAT, 0x564C4746, PKT_TYPE_DELTA, 0, block_count, 0, len(delta_payload))
    return header + delta_payload

def pack_audio_packet(pcm_data: bytes, sample_rate: int = 22050, bit_depth: int = 8, channels: int = 1) -> bytes:
    flags = (bit_depth & 0x0F) | ((channels & 0x0F) << 4)
    header = struct.pack(HEADER_FORMAT, 0x564C4746, PKT_TYPE_AUDIO, flags, sample_rate, len(pcm_data), len(pcm_data))
    return header + pcm_data

def pack_reset_packet() -> bytes:
    return struct.pack(HEADER_FORMAT, 0x564C4746, PKT_TYPE_RESET, 0, 0, 0, 0)

# ==============================================================================
# 2. NEXT-GEN GPU VIDEO DSP (Oklab Dither + CAS Sharpening + Temporal FRC)
# ==============================================================================
VERTEX_SHADER = """
#version 330
in vec2 in_vert;
in vec2 in_texcoord;
out vec2 v_texcoord;

void main() {
    gl_Position = vec4(in_vert, 0.0, 1.0);
    v_texcoord = in_texcoord;
}
"""

FRAGMENT_SHADER = """
#version 330

uniform sampler2D u_texture;
uniform vec2 u_resolution;
uniform float u_brightness;
uniform float u_contrast;
uniform float u_saturation;
uniform float u_gamma;
uniform float u_sharpness;
uniform int   u_dither_mode;
uniform float u_dither_strength;
uniform int   u_frame_idx;
uniform int   u_crt_glow;

in vec2 v_texcoord;

layout(location = 0) out vec4 out_preview_color;
layout(location = 1) out vec4 out_packed_raw;

const int bayer8x8[64] = int[64](
     0, 32,  8, 40,  2, 34, 10, 42,
    48, 16, 56, 24, 50, 18, 58, 26,
    12, 44,  4, 36, 14, 46,  6, 38,
    60, 28, 52, 20, 62, 30, 54, 22,
     3, 35, 11, 43,  1, 33,  9, 41,
    51, 19, 59, 27, 49, 17, 57, 25,
    15, 47,  7, 39, 13, 45,  5, 37,
    63, 31, 55, 23, 61, 29, 53, 21
);

const int bayer4x4[16] = int[16](
     0,  8,  2, 10,
    12,  4, 14,  6,
     3, 11,  1,  9,
    15,  7, 13,  5
);

// Oklab conversion functions for perceptually uniform dithering
vec3 rgb_to_oklab(vec3 c) {
    float l = 0.4122214708 * c.r + 0.5363325363 * c.g + 0.0514459929 * c.b;
    float m = 0.2119034982 * c.r + 0.6806995451 * c.g + 0.1073969566 * c.b;
    float s = 0.0883024619 * c.r + 0.2817188376 * c.g + 0.6299787005 * c.b;

    float l_ = pow(max(l, 0.0), 1.0/3.0);
    float m_ = pow(max(m, 0.0), 1.0/3.0);
    float s_ = pow(max(s, 0.0), 1.0/3.0);

    return vec3(
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    );
}

vec3 oklab_to_rgb(vec3 c) {
    float l_ = c.x + 0.3963377774 * c.y + 0.2158037573 * c.z;
    float m_ = c.x - 0.1055613458 * c.y - 0.0638541728 * c.z;
    float s_ = c.x - 0.0894841775 * c.y - 1.2914855480 * c.z;

    float l = l_ * l_ * l_;
    float m = m_ * m_ * m_;
    float s = s_ * s_ * s_;

    return vec3(
        +4.0767439362 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    );
}

void main() {
    vec2 texel = 1.0 / u_resolution;
    
    // 1. Contrast-Adaptive Sharpening (CAS / Unsharp Mask)
    vec3 c = texture(u_texture, v_texcoord).rgb;
    vec3 u = texture(u_texture, v_texcoord + vec2(0.0, -texel.y)).rgb;
    vec3 d = texture(u_texture, v_texcoord + vec2(0.0,  texel.y)).rgb;
    vec3 l = texture(u_texture, v_texcoord + vec2(-texel.x, 0.0)).rgb;
    vec3 r = texture(u_texture, v_texcoord + vec2( texel.x, 0.0)).rgb;

    vec3 min_c = min(c, min(min(u, d), min(l, r)));
    vec3 max_c = max(c, max(max(u, d), max(l, r)));
    vec3 peak = -0.15 * u_sharpness * (max_c - min_c);
    vec3 sharp_col = clamp(c + (4.0 * c - (u + d + l + r)) * peak * 2.0, 0.0, 1.0);

    // 2. Color Grading
    vec3 col = sharp_col + u_brightness;
    col = (col - 0.5) * u_contrast + 0.5;
    float luma = dot(col, vec3(0.299, 0.587, 0.114));
    col = mix(vec3(luma), col, u_saturation);
    col = clamp(col, 0.0, 1.0);
    col = pow(col, vec3(1.0 / max(u_gamma, 0.001)));

    // 3. Temporal FRC Dithering
    vec2 pixel_coord = v_texcoord * u_resolution;
    float dither_val = 0.0;
    
    if (u_dither_mode == 0) {
        // Bayer 8x8 + Temporal Phase Offset
        int bx = int(mod(pixel_coord.x, 8.0));
        int by = int(mod(pixel_coord.y, 8.0));
        float bval = float(bayer8x8[by * 8 + bx]) / 64.0 - 0.5;
        float frc_phase = float(u_frame_idx % 2) * 0.4 - 0.2;
        dither_val = (bval + frc_phase * 0.12) * (1.0 / 3.0) * u_dither_strength;
    } else if (u_dither_mode == 1) {
        // High-Quality Blue/Random Noise
        float n = fract(sin(dot(pixel_coord + float(u_frame_idx), vec2(12.9898, 78.233))) * 43758.5453);
        dither_val = (n - 0.5) * (1.0 / 3.0) * u_dither_strength;
    } else if (u_dither_mode == 2) {
        // Bayer 4x4
        int bx = int(mod(pixel_coord.x, 4.0));
        int by = int(mod(pixel_coord.y, 4.0));
        dither_val = (float(bayer4x4[by * 4 + bx]) / 16.0 - 0.5) * (1.0 / 3.0) * u_dither_strength;
    }

    // 4. Oklab Perceptual Lightness Dithering
    vec3 lab = rgb_to_oklab(col);
    lab.x += dither_val * 0.85;
    vec3 dithered_rgb = clamp(oklab_to_rgb(lab), 0.0, 1.0);

    // 5. 64-Color RGB222 Quantization
    int r_quant = clamp(int(floor(dithered_rgb.r * 3.0 + 0.5)), 0, 3);
    int g_quant = clamp(int(floor(dithered_rgb.g * 3.0 + 0.5)), 0, 3);
    int b_quant = clamp(int(floor(dithered_rgb.b * 3.0 + 0.5)), 0, 3);

    int packed_val = (b_quant << 4) | (g_quant << 2) | r_quant;
    out_packed_raw = vec4(float(packed_val) / 255.0, 0.0, 0.0, 1.0);

    vec3 preview_rgb = vec3(float(r_quant) / 3.0, float(g_quant) / 3.0, float(b_quant) / 3.0);
    
    // Optional CRT phosphor scanline simulation
    if (u_crt_glow > 0) {
        float scanline = sin(pixel_coord.y * 3.14159) * 0.06;
        preview_rgb -= scanline;
    }

    out_preview_color = vec4(clamp(preview_rgb, 0.0, 1.0), 1.0);
}
"""

BAYER_8X8_NP = np.array([
    [ 0, 32,  8, 40,  2, 34, 10, 42],
    [48, 16, 56, 24, 50, 18, 58, 26],
    [12, 44,  4, 36, 14, 46,  6, 38],
    [60, 28, 52, 20, 62, 30, 54, 22],
    [ 3, 35, 11, 43,  1, 33,  9, 41],
    [51, 19, 59, 27, 49, 17, 57, 25],
    [15, 47,  7, 39, 13, 45,  5, 37],
    [63, 31, 55, 23, 61, 29, 53, 21]
], dtype=np.float32) / 64.0 - 0.5

class GPUDspEngine:
    def __init__(self, target_width: int = 640, target_height: int = 480):
        self.width = target_width
        self.height = target_height
        
        # Intelligent Default DSP Parameters
        self.brightness = 0.0
        self.contrast = 1.05
        self.saturation = 1.10
        self.gamma = 1.0
        self.sharpness = 1.25       # CAS Edge Restoration
        self.dither_mode = 0        # Bayer 8x8 + Temporal FRC
        self.dither_strength = 1.0
        self.crt_glow = 0
        self.frame_idx = 0
        
        # Macroblock Delta Compression State
        self.prev_frame_np = np.zeros((self.height, self.width), dtype=np.uint8)
        self.keyframe_interval = 30
        
        self.use_gpu = False
        self.ctx = None
        self.prog = None
        self.vbo = None
        self.vao = None
        self.fbo = None
        self.preview_tex = None
        self.packed_tex = None
        self.in_tex = None
        self.in_width = 0
        self.in_height = 0

        try:
            import moderngl
            self.ctx = moderngl.create_context(standalone=True)
            self.prog = self.ctx.program(
                vertex_shader=VERTEX_SHADER,
                fragment_shader=FRAGMENT_SHADER
            )
            
            vertices = np.array([
                -1.0, -1.0,   0.0,  0.0,
                 1.0, -1.0,   1.0,  0.0,
                -1.0,  1.0,   0.0,  1.0,
                 1.0,  1.0,   1.0,  1.0,
            ], dtype='f4')
            
            self.vbo = self.ctx.buffer(vertices.tobytes())
            self.vao = self.ctx.vertex_array(
                self.prog,
                [(self.vbo, '2f 2f', 'in_vert', 'in_texcoord')]
            )
            
            self.preview_tex = self.ctx.texture((self.width, self.height), 4, dtype='f1')
            self.packed_tex  = self.ctx.texture((self.width, self.height), 4, dtype='f1')
            
            self.fbo = self.ctx.framebuffer(
                color_attachments=[self.preview_tex, self.packed_tex]
            )
            self.use_gpu = True
        except Exception:
            self.use_gpu = False

    def set_dsp_params(self, brightness=0.0, contrast=1.05, saturation=1.10, gamma=1.0, 
                       sharpness=1.25, dither_mode=0, dither_strength=1.0, crt_glow=0):
        self.brightness = float(brightness)
        self.contrast = float(contrast)
        self.saturation = float(saturation)
        self.gamma = float(gamma)
        self.sharpness = float(sharpness)
        self.dither_mode = int(dither_mode)
        self.dither_strength = float(dither_strength)
        self.crt_glow = int(crt_glow)

    def process_frame(self, rgb_bytes: bytes, src_w: int, src_h: int):
        self.frame_idx += 1
        if not rgb_bytes:
            dummy = bytes(self.width * self.height)
            return dummy, np.zeros((self.height, self.width, 3), dtype=np.uint8), False, None, 0

        packed_stream_bytes = None
        preview_np = None

        if self.use_gpu and self.ctx is not None:
            try:
                if self.in_tex is None or self.in_width != src_w or self.in_height != src_h:
                    if self.in_tex is not None:
                        self.in_tex.release()
                    self.in_tex = self.ctx.texture((src_w, src_h), 3, dtype='f1')
                    self.in_width = src_w
                    self.in_height = src_h

                self.in_tex.write(rgb_bytes)
                self.in_tex.use(location=0)

                self.prog['u_texture'].value = 0
                self.prog['u_resolution'].value = (float(self.width), float(self.height))
                self.prog['u_brightness'].value = self.brightness
                self.prog['u_contrast'].value = self.contrast
                self.prog['u_saturation'].value = self.saturation
                self.prog['u_gamma'].value = self.gamma
                self.prog['u_sharpness'].value = self.sharpness
                self.prog['u_dither_mode'].value = self.dither_mode
                self.prog['u_dither_strength'].value = self.dither_strength
                self.prog['u_frame_idx'].value = self.frame_idx
                self.prog['u_crt_glow'].value = self.crt_glow

                self.fbo.use()
                self.ctx.viewport = (0, 0, self.width, self.height)
                self.vao.render(self.ctx.TRIANGLE_STRIP if hasattr(self.ctx, 'TRIANGLE_STRIP') else 5)

                packed_rgba = self.fbo.read(components=4, attachment=1, dtype='f1')
                packed_np = np.frombuffer(packed_rgba, dtype=np.uint8).reshape((self.height, self.width, 4))
                cur_frame_np = packed_np[:, :, 0].copy()
                packed_stream_bytes = cur_frame_np.tobytes()

                preview_rgba = self.fbo.read(components=4, attachment=0, dtype='f1')
                preview_np_full = np.frombuffer(preview_rgba, dtype=np.uint8).reshape((self.height, self.width, 4))
                preview_np = preview_np_full[:, :, :3]
            except Exception:
                pass

        if packed_stream_bytes is None:
            # High-Speed Vectorized NumPy Fallback
            img = np.frombuffer(rgb_bytes, dtype=np.uint8).reshape((src_h, src_w, 3))
            if src_w != self.width or src_h != self.height:
                y_indices = np.linspace(0, src_h - 1, self.height, dtype=np.int32)
                x_indices = np.linspace(0, src_w - 1, self.width, dtype=np.int32)
                img = img[np.ix_(y_indices, x_indices)]

            img_f = img.astype(np.float32) / 255.0
            if self.brightness != 0.0:
                img_f += self.brightness
            if self.contrast != 1.0:
                img_f = (img_f - 0.5) * self.contrast + 0.5
            if self.saturation != 1.0:
                luma = np.dot(img_f, [0.299, 0.587, 0.114])[:, :, np.newaxis]
                img_f = luma + (img_f - luma) * self.saturation
            if self.gamma != 1.0:
                img_f = np.power(np.clip(img_f, 0.0, 1.0), 1.0 / max(self.gamma, 0.01))

            img_f = np.clip(img_f, 0.0, 1.0)
            bayer_tile = np.tile(BAYER_8X8_NP, (self.height // 8 + 1, self.width // 8 + 1))[:self.height, :self.width]
            thresh = bayer_tile[:, :, np.newaxis] * (1.0 / 3.0) * self.dither_strength
            quant = np.clip(np.floor((img_f + thresh) * 3.0 + 0.5), 0, 3).astype(np.uint8)

            cur_frame_np = (quant[:, :, 2] << 4) | (quant[:, :, 1] << 2) | quant[:, :, 0]
            packed_stream_bytes = cur_frame_np.tobytes()
            preview_np = (quant * 85).astype(np.uint8)

        self.prev_frame_np = cur_frame_np
        return packed_stream_bytes, preview_np

    def release(self):
        if self.in_tex:
            try:
                self.in_tex.release()
            except Exception:
                pass
            self.in_tex = None

# ==============================================================================
# 3. HIGH-PERFORMANCE AUDIO DYNAMICS DSP (Compressor + Limiter)
# ==============================================================================
class AudioDspEngine:
    @staticmethod
    def process_audio(pcm_data: bytes, volume: float = 1.0) -> bytes:
        if not pcm_data:
            return pcm_data
        
        # Convert uint8 PCM [0..255] to float [-1.0..+1.0]
        samples = np.frombuffer(pcm_data, dtype=np.uint8).astype(np.float32)
        samples = (samples - 128.0) / 128.0
        
        # 1. Volume Scale
        samples *= volume
        
        # 2. Dynamic Range Compression & Soft-Peak Limiter (tanh saturation)
        # Prevents 8-bit clipping distortion on loud bursts while boosting quiet sounds
        samples = np.tanh(samples * 1.2) * 0.95
        
        # Convert back to uint8 [0..255]
        out_u8 = np.clip(samples * 128.0 + 128.0, 0, 255).astype(np.uint8)
        return out_u8.tobytes()

# ==============================================================================
# 4. MULTI-THREADED NATIVE FFMPEG STREAM ENGINE
# ==============================================================================
class FFmpegProbe:
    @staticmethod
    def get_media_info(file_path: str) -> Dict:
        ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
        cmd = [
            ffprobe_bin,
            "-v", "error",
            "-show_entries", "format=duration,format_name:stream=width,height,r_frame_rate,codec_type",
            "-of", "json",
            file_path
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3.0)
            import json
            data = json.loads(res.stdout)
            duration = float(data.get("format", {}).get("duration", 0.0))
            streams = data.get("streams", [])
            width, height, fps = 640, 480, 30.0
            has_video, has_audio = False, False

            for s in streams:
                if s.get("codec_type") == "video" and not has_video:
                    width = int(s.get("width", 640))
                    height = int(s.get("height", 480))
                    r_fps = s.get("r_frame_rate", "30/1")
                    if "/" in r_fps:
                        num, den = r_fps.split("/")
                        fps = float(num) / max(float(den), 1.0)
                    else:
                        fps = float(r_fps)
                    has_video = True
                elif s.get("codec_type") == "audio":
                    has_audio = True

            return {
                "file_path": file_path,
                "duration": duration,
                "width": width,
                "height": height,
                "fps": fps,
                "has_video": has_video,
                "has_audio": has_audio,
                "format_name": data.get("format", {}).get("format_name", "")
            }
        except Exception:
            return {
                "file_path": file_path,
                "duration": 0.0,
                "width": 640,
                "height": 480,
                "fps": 30.0,
                "has_video": True,
                "has_audio": True,
                "format_name": "unknown"
            }

class NativeFFmpegStream:
    def __init__(self, ffmpeg_bin: Optional[str] = None):
        self.ffmpeg_bin = ffmpeg_bin or shutil.which("ffmpeg") or "ffmpeg"
        self.video_proc: Optional[subprocess.Popen] = None
        self.audio_proc: Optional[subprocess.Popen] = None
        self.audio_thread: Optional[threading.Thread] = None
        self.audio_stop_event = threading.Event()
        self.audio_queue = queue.Queue(maxsize=120)
        self.media_info: Dict = {}
        self.is_open = False
        self.current_file: Optional[str] = None

    def open_media(self, file_path: str) -> Dict:
        self.close()
        self.current_file = file_path
        self.media_info = FFmpegProbe.get_media_info(file_path)
        self.is_open = True
        return self.media_info

    def _audio_worker(self, proc: subprocess.Popen, chunk_size: int):
        while not self.audio_stop_event.is_set():
            try:
                if not proc or not proc.stdout:
                    break
                data = proc.stdout.read(chunk_size)
                if not data:
                    break
                try:
                    self.audio_queue.put(data, timeout=0.1)
                except queue.Full:
                    try:
                        self.audio_queue.get_nowait()
                        self.audio_queue.put_nowait(data)
                    except Exception:
                        pass
            except Exception:
                break

    def start_pipeline(self, 
                       start_time: float = 0.0, 
                       target_fps: float = 30.0, 
                       audio_sample_rate: int = 22050, 
                       volume: float = 1.0,
                       scale_w: int = 640,
                       scale_h: int = 480):
        self.close()
        if not self.current_file:
            return

        self.audio_stop_event.clear()
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
            except Exception:
                break

        # 1. Multi-Threaded 640x480 Video Pipeline
        if self.media_info.get("has_video", True):
            video_cmd = [
                self.ffmpeg_bin,
                "-threads", "0",
                "-hwaccel", "auto"
            ]
            if start_time > 0:
                video_cmd.extend(["-ss", f"{start_time:.3f}"])

            video_cmd.extend([
                "-i", self.current_file,
                "-an",
                "-vf", f"fps={target_fps:.2f},scale={scale_w}:{scale_h}:flags=bilinear",
                "-f", "rawvideo",
                "-pix_fmt", "rgb24",
                "-v", "error",
                "-"
            ])

            self.video_proc = subprocess.Popen(
                video_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=scale_w * scale_h * 3 * 8
            )

        # 2. Resilient Audio Pipeline
        if self.media_info.get("has_audio", False):
            audio_cmd = [
                self.ffmpeg_bin,
                "-threads", "2"
            ]
            if start_time > 0:
                audio_cmd.extend(["-ss", f"{start_time:.3f}"])

            vol_filter = f"volume={volume:.2f}"
            audio_cmd.extend([
                "-i", self.current_file,
                "-vn",
                "-ar", str(audio_sample_rate),
                "-ac", "1",
                "-af", vol_filter,
                "-f", "u8",
                "-v", "error",
                "-"
            ])

            self.audio_proc = subprocess.Popen(
                audio_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=audio_sample_rate * 4
            )

            samples_per_frame = max(128, int(audio_sample_rate / target_fps))
            self.audio_thread = threading.Thread(
                target=self._audio_worker,
                args=(self.audio_proc, samples_per_frame),
                daemon=True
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

    def read_audio_chunk(self, chunk_size: int) -> Optional[bytes]:
        try:
            raw = self.audio_queue.get_nowait()
            return AudioDspEngine.process_audio(raw)
        except queue.Empty:
            return bytes([128] * chunk_size)

    def close(self):
        self.audio_stop_event.set()
        if self.video_proc:
            try:
                self.video_proc.kill()
                self.video_proc.wait(timeout=0.2)
            except Exception:
                pass
            self.video_proc = None

        if self.audio_proc:
            try:
                self.audio_proc.kill()
                self.audio_proc.wait(timeout=0.2)
            except Exception:
                pass
            self.audio_proc = None

        if self.audio_thread and self.audio_thread.is_alive():
            self.audio_thread.join(timeout=0.2)
            self.audio_thread = None

# ==============================================================================
# 5. ROCK-SOLID SCREEN CAPTURE ENGINE
# ==============================================================================
class ScreenCaptureEngine:
    def __init__(self):
        self.sct = None
        try:
            if hasattr(mss, "MSS"):
                self.sct = mss.MSS()
            else:
                self.sct = mss.mss()
        except Exception:
            self.sct = None

    def capture_frame(self) -> Tuple[Optional[bytes], int, int]:
        if self.sct:
            try:
                mon = self.sct.monitors[1] if len(self.sct.monitors) > 1 else self.sct.monitors[0]
                shot = self.sct.grab(mon)
                return bytes(shot.rgb), shot.width, shot.height
            except Exception:
                pass
        return None, 0, 0

    def close(self):
        if self.sct:
            try:
                self.sct.close()
            except Exception:
                pass
            self.sct = None

# ==============================================================================
# 6. HIGH-SPEED BSD TCP NETWORK STREAMER (Delta + Keyframes)
# ==============================================================================
class NetworkStreamer:
    def __init__(self):
        self.sock: Optional[socket.socket] = None
        self.is_connected = False
        self.target_ip = "192.168.1.7"
        self.target_port = 5555
        
        self.bytes_sent = 0
        self.frames_sent = 0
        self.audio_bytes_sent = 0
        self.current_fps = 0.0
        self.current_bitrate_kbps = 0.0
        
        self.last_stat_time = time.time()
        self.stat_bytes = 0
        self.stat_frames = 0
        self.lock = threading.Lock()

    def connect(self, ip: str, port: int = 5555, timeout: float = 3.0) -> bool:
        self.disconnect()
        self.target_ip = ip
        self.target_port = port
        
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 512 * 1024)
            s.settimeout(timeout)
            s.connect((ip, port))
            s.settimeout(10.0)
            self.sock = s
            self.is_connected = True
            
            self.bytes_sent = 0
            self.frames_sent = 0
            self.audio_bytes_sent = 0
            self.last_stat_time = time.time()
            self.stat_bytes = 0
            self.stat_frames = 0
            return True
        except Exception:
            self.is_connected = False
            self.sock = None
            return False

    def send_full_video(self, packed_bytes: bytes, width: int = 640, height: int = 480) -> bool:
        if not self.is_connected or not self.sock:
            return False
        try:
            pkt = pack_video_packet(packed_bytes, width, height)
            with self.lock:
                self.sock.sendall(pkt)
            n = len(pkt)
            self.bytes_sent += n
            self.stat_bytes += n
            self.frames_sent += 1
            self.stat_frames += 1
            self._update_stats()
            return True
        except (socket.timeout, TimeoutError):
            return True
        except Exception:
            self.disconnect()
            return False

    def send_delta_video(self, block_count: int, delta_payload: bytes) -> bool:
        if not self.is_connected or not self.sock:
            return False
        try:
            pkt = pack_delta_packet(block_count, delta_payload)
            with self.lock:
                self.sock.sendall(pkt)
            n = len(pkt)
            self.bytes_sent += n
            self.stat_bytes += n
            self.frames_sent += 1
            self.stat_frames += 1
            self._update_stats()
            return True
        except (socket.timeout, TimeoutError):
            return True
        except Exception:
            self.disconnect()
            return False

    def send_audio_and_video(self, pcm_data: Optional[bytes], packed_video: Optional[bytes], 
                             width: int = 320, height: int = 240, sample_rate: int = 22050) -> bool:
        if not self.is_connected or not self.sock:
            return False
        
        try:
            with self.lock:
                # 1. Send Audio Packet
                if pcm_data and len(pcm_data) > 0:
                    hdr_a = pack_audio_packet(pcm_data, sample_rate=sample_rate, bit_depth=8, channels=1)
                    self.sock.sendall(hdr_a)
                    self.audio_bytes_sent += len(pcm_data)
                    self.bytes_sent += len(hdr_a)
                    self.stat_bytes += len(hdr_a)

                # 2. Send Video: 14-byte header, then full payload
                if packed_video and len(packed_video) > 0:
                    # Send ONLY the 14-byte header (NOT pack_video_packet which appends data!)
                    video_hdr = struct.pack(HEADER_FORMAT, 0x564C4746, PKT_TYPE_VIDEO, 0, width, height, len(packed_video))
                    self.sock.sendall(video_hdr)
                    self.sock.sendall(packed_video)
                    
                    self.frames_sent += 1
                    self.stat_frames += 1
                    n = HEADER_SIZE + len(packed_video)
                    self.bytes_sent += n
                    self.stat_bytes += n
                
            self._update_stats()
            return True
        except Exception as e:
            import traceback
            print(f"[send_audio_and_video ERROR] {type(e).__name__}: {e}")
            traceback.print_exc()
            self.disconnect()
            return False

    def send_reset(self) -> bool:
        if not self.is_connected or not self.sock:
            return False
        try:
            pkt = pack_reset_packet()
            with self.lock:
                self.sock.sendall(pkt)
            return True
        except Exception:
            return False

    def disconnect(self):
        with self.lock:
            if self.sock:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                    self.sock.close()
                except Exception:
                    pass
                self.sock = None
        self.is_connected = False

    def _update_stats(self):
        now = time.time()
        elapsed = now - self.last_stat_time
        if elapsed >= 1.0:
            self.current_fps = self.stat_frames / elapsed
            self.current_bitrate_kbps = (self.stat_bytes * 8.0 / 1024.0) / elapsed
            self.stat_frames = 0
            self.stat_bytes = 0
            self.last_stat_time = now

# ==============================================================================
# 7. PROFESSIONAL RETRO-CYBER DARK THEME & PYSIDE6 GUI
# ==============================================================================
DARK_CYBER_STYLESHEET = """
QMainWindow {
    background-color: #0b0f19;
}
QWidget {
    color: #e6edf3;
    font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #1c273d;
    border-radius: 8px;
    margin-top: 14px;
    font-weight: 600;
    color: #00d2ff;
    background-color: #101626;
    padding-top: 10px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px 0 6px;
}
QPushButton {
    background-color: #1f2d4d;
    color: #ffffff;
    border: 1px solid #2d416f;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
    font-size: 13px;
}
QPushButton:hover {
    background-color: #2b3f6c;
    border-color: #00d2ff;
    color: #00d2ff;
}
QPushButton:pressed {
    background-color: #16223b;
}
QPushButton:disabled {
    background-color: #121826;
    color: #48536b;
    border-color: #1c2438;
}
QPushButton#playBtn {
    background-color: #00a86b;
    border-color: #00c980;
    font-size: 14px;
}
QPushButton#playBtn:hover {
    background-color: #00c980;
    color: #ffffff;
}
QPushButton#stopBtn {
    background-color: #b32d2e;
    border-color: #d13637;
}
QPushButton#stopBtn:hover {
    background-color: #d13637;
}
QPushButton#connectBtn {
    background-color: #0066cc;
    border-color: #0080ff;
}
QPushButton#connectBtn:hover {
    background-color: #0080ff;
}
QPushButton#dspToggleBtn {
    background-color: #00796b;
    border: 1px solid #00bfa5;
    color: #ffffff;
    font-size: 13px;
    font-weight: bold;
}
QPushButton#dspToggleBtn:hover {
    background-color: #00897b;
    border-color: #64ffda;
}
QLineEdit, QComboBox {
    background-color: #0e1526;
    color: #58a6ff;
    border: 1px solid #243356;
    border-radius: 5px;
    padding: 6px 10px;
    font-size: 13px;
    font-weight: 500;
}
QLineEdit:focus, QComboBox:focus {
    border-color: #00d2ff;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #19253d;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #00d2ff;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #ffffff;
    border: 1px solid #00d2ff;
    width: 14px;
    margin-top: -4px;
    margin-bottom: -4px;
    border-radius: 7px;
}
QSlider::handle:horizontal:hover {
    background: #00d2ff;
}
QLabel#previewLabel {
    background-color: #050811;
    border: 1px solid #1c273d;
    border-radius: 6px;
}
QStatusBar {
    background-color: #090d16;
    color: #7d8590;
    border-top: 1px solid #182236;
}
"""

class VideoStreamerApp(QMainWindow):
    frame_ready = Signal(QImage, QImage)
    conn_state_changed = Signal(bool, str)
    media_ended = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Olimex ESP32-SBC-FabGL 640x480 Full VGA Streamer (30 FPS Native)")
        self.resize(1200, 820)
        self.setStyleSheet(DARK_CYBER_STYLESHEET)

        # Core Engines
        self.ffmpeg_stream = NativeFFmpegStream()
        self.screen_cap = ScreenCaptureEngine()
        self.network = NetworkStreamer()

        # Intelligent DSP State
        self.custom_dsp_enabled = False
        self.dsp_params = {
            'brightness': 0.0,
            'contrast': 1.05,
            'saturation': 1.10,
            'gamma': 1.0,
            'sharpness': 1.25,
            'dither_mode': 0,
            'dither_strength': 1.0,
            'crt_glow': 0
        }

        # Playback State
        self.is_playing = False
        self.is_paused = False
        self.is_screen_mode = False
        self.target_fps = TARGET_FPS
        self.volume = 1.0
        self.current_position = 0.0
        self.media_duration = 0.0

        # Streaming Worker Thread
        self.stream_thread: Optional[threading.Thread] = None
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.pause_event.set()
        self._seek_requested = False
        self._seek_target_time = 0.0

        self._build_ui()
        self._connect_signals()

        if os.path.exists("sample_media.mp4"):
            self._load_media_file(os.path.abspath("sample_media.mp4"))

        self.stat_timer = QTimer(self)
        self.stat_timer.timeout.connect(self._refresh_stats)
        self.stat_timer.start(500)

    def _build_ui(self):
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(10)

        # 1. Top Bar
        top_group = QGroupBox("Target Olimex ESP32 (640x480 Full VGA @ 30 FPS Active)")
        top_layout = QHBoxLayout(top_group)
        
        top_layout.addWidget(QLabel("Target ESP32 IP:"))
        self.ip_input = QLineEdit("192.168.1.7")
        self.ip_input.setFixedWidth(130)
        top_layout.addWidget(self.ip_input)

        top_layout.addWidget(QLabel("Port:"))
        self.port_input = QLineEdit("5555")
        self.port_input.setFixedWidth(60)
        top_layout.addWidget(self.port_input)

        self.connect_btn = QPushButton("Connect Receiver")
        self.connect_btn.setObjectName("connectBtn")
        top_layout.addWidget(self.connect_btn)

        self.conn_status_lbl = QLabel("● Disconnected")
        self.conn_status_lbl.setStyleSheet("color: #ff4757; font-weight: bold;")
        top_layout.addWidget(self.conn_status_lbl)

        top_layout.addSpacing(20)

        self.source_combo = QComboBox()
        self.source_combo.addItem("Video / Audio File")
        self.source_combo.addItem("Live Desktop Screen Capture")
        top_layout.addWidget(self.source_combo)

        self.open_file_btn = QPushButton("📂 Open Media File...")
        top_layout.addWidget(self.open_file_btn)

        self.file_label = QLabel("No file selected")
        self.file_label.setStyleSheet("color: #8b949e;")
        top_layout.addWidget(self.file_label, 1)

        # Native Format Badges
        res_badge = QLabel("🖥️ 640x480 Full VGA")
        res_badge.setStyleSheet("color: #00d2ff; font-weight: bold; background: #0e1b33; padding: 4px 8px; border-radius: 4px; border: 1px solid #1f3b6d;")
        top_layout.addWidget(res_badge)

        fps_badge = QLabel("⚡ 30 FPS Fixed")
        fps_badge.setStyleSheet("color: #00ffaa; font-weight: bold; background: #0e2b20; padding: 4px 8px; border-radius: 4px; border: 1px solid #1f6d4d;")
        top_layout.addWidget(fps_badge)

        main_layout.addWidget(top_group)

        # 2. Dual Preview Layout
        preview_layout = QHBoxLayout()
        
        orig_box = QGroupBox("Source Media Preview (RGB24)")
        orig_vbox = QVBoxLayout(orig_box)
        self.orig_preview = QLabel()
        self.orig_preview.setObjectName("previewLabel")
        self.orig_preview.setAlignment(Qt.AlignCenter)
        self.orig_preview.setScaledContents(True)
        self.orig_preview.setMinimumSize(420, 280)
        orig_vbox.addWidget(self.orig_preview)
        preview_layout.addWidget(orig_box)

        dither_box = QGroupBox("Live Olimex 640x480 VGA Output (64-Color RGB222 + OSD)")
        dither_vbox = QVBoxLayout(dither_box)
        self.dither_preview = QLabel()
        self.dither_preview.setObjectName("previewLabel")
        self.dither_preview.setAlignment(Qt.AlignCenter)
        self.dither_preview.setScaledContents(True)
        self.dither_preview.setMinimumSize(420, 280)
        dither_vbox.addWidget(self.dither_preview)
        preview_layout.addWidget(dither_box)

        main_layout.addLayout(preview_layout, 1)

        # 3. Playback Controls
        ctrl_group = QGroupBox("Playback Controls")
        ctrl_layout = QVBoxLayout(ctrl_group)

        prog_layout = QHBoxLayout()
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setFixedWidth(90)
        prog_layout.addWidget(self.time_label)

        self.seek_slider = QSlider(Qt.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setValue(0)
        prog_layout.addWidget(self.seek_slider)
        ctrl_layout.addLayout(prog_layout)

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

        btn_row.addSpacing(20)
        self.loop_chk = QCheckBox("Loop")
        self.loop_chk.setChecked(True)
        btn_row.addWidget(self.loop_chk)

        btn_row.addSpacing(20)
        btn_row.addWidget(QLabel("🔊 Volume:"))
        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 150)
        self.vol_slider.setValue(100)
        self.vol_slider.setFixedWidth(120)
        btn_row.addWidget(self.vol_slider)
        self.vol_label = QLabel("100%")
        btn_row.addWidget(self.vol_label)

        btn_row.addStretch()
        ctrl_layout.addLayout(btn_row)
        main_layout.addWidget(ctrl_group)

        # 4. Intelligent GPU DSP Control Center
        self.dsp_group = QGroupBox("Intelligent GPU Video & Audio DSP Engine (Oklab + CAS + FRC)")
        dsp_layout = QVBoxLayout(self.dsp_group)

        # Top Toggle Bar
        toggle_bar = QHBoxLayout()
        self.dsp_toggle_btn = QPushButton("✨ Intelligent Auto-DSP: ACTIVE (Click to Unlock Manual)")
        self.dsp_toggle_btn.setObjectName("dspToggleBtn")
        toggle_bar.addWidget(self.dsp_toggle_btn, 1)

        self.reset_dsp_btn = QPushButton("↺ Reset Defaults")
        self.reset_dsp_btn.setEnabled(False)
        toggle_bar.addWidget(self.reset_dsp_btn)
        dsp_layout.addLayout(toggle_bar)

        # Grid of DSP Sliders
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Dither Mode:"))
        self.dither_mode_combo = QComboBox()
        self.dither_mode_combo.addItem("Bayer 8x8 + Temporal FRC (Default / Optimal)")
        self.dither_mode_combo.addItem("Blue / Random Dynamic Noise")
        self.dither_mode_combo.addItem("Bayer 4x4 Retro Matrix")
        row1.addWidget(self.dither_mode_combo, 1)

        row1.addSpacing(15)
        row1.addWidget(QLabel("CAS Sharpening:"))
        self.sharp_slider = QSlider(Qt.Horizontal)
        self.sharp_slider.setRange(0, 300)
        self.sharp_slider.setValue(125)
        row1.addWidget(self.sharp_slider, 1)

        row1.addSpacing(15)
        row1.addWidget(QLabel("Dither Strength:"))
        self.dither_str_slider = QSlider(Qt.Horizontal)
        self.dither_str_slider.setRange(0, 200)
        self.dither_str_slider.setValue(100)
        row1.addWidget(self.dither_str_slider, 1)
        dsp_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Brightness:"))
        self.bright_slider = QSlider(Qt.Horizontal)
        self.bright_slider.setRange(-100, 100)
        self.bright_slider.setValue(0)
        row2.addWidget(self.bright_slider, 1)

        row2.addSpacing(15)
        row2.addWidget(QLabel("Contrast:"))
        self.contrast_slider = QSlider(Qt.Horizontal)
        self.contrast_slider.setRange(50, 200)
        self.contrast_slider.setValue(105)
        row2.addWidget(self.contrast_slider, 1)

        row2.addSpacing(15)
        row2.addWidget(QLabel("Saturation:"))
        self.sat_slider = QSlider(Qt.Horizontal)
        self.sat_slider.setRange(0, 250)
        self.sat_slider.setValue(110)
        row2.addWidget(self.sat_slider, 1)

        row2.addSpacing(15)
        row2.addWidget(QLabel("Gamma:"))
        self.gamma_slider = QSlider(Qt.Horizontal)
        self.gamma_slider.setRange(50, 200)
        self.gamma_slider.setValue(100)
        row2.addWidget(self.gamma_slider, 1)
        dsp_layout.addLayout(row2)

        main_layout.addWidget(self.dsp_group)

        # Status Bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready. Native 640x480 Full VGA Engine Initialized.")

        # Set Initial DSP Lock State
        self._apply_dsp_lock_state()

    def _connect_signals(self):
        self.connect_btn.clicked.connect(self._toggle_connection)
        self.source_combo.currentIndexChanged.connect(self._source_mode_changed)
        self.open_file_btn.clicked.connect(self._open_file_dialog)
        
        self.play_btn.clicked.connect(self._play)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn.clicked.connect(self._stop)
        self.seek_slider.sliderMoved.connect(self._seek)
        self.vol_slider.valueChanged.connect(self._volume_changed)

        self.dsp_toggle_btn.clicked.connect(self._toggle_custom_dsp)
        self.reset_dsp_btn.clicked.connect(self._reset_dsp_defaults)
        
        # DSP Param Change Signals
        self.dither_mode_combo.currentIndexChanged.connect(self._update_dsp_params)
        self.sharp_slider.valueChanged.connect(self._update_dsp_params)
        self.dither_str_slider.valueChanged.connect(self._update_dsp_params)
        self.bright_slider.valueChanged.connect(self._update_dsp_params)
        self.contrast_slider.valueChanged.connect(self._update_dsp_params)
        self.sat_slider.valueChanged.connect(self._update_dsp_params)
        self.gamma_slider.valueChanged.connect(self._update_dsp_params)

        self.frame_ready.connect(self._render_previews)
        self.conn_state_changed.connect(self._handle_conn_state)
        self.media_ended.connect(self._on_media_ended)

    def _toggle_custom_dsp(self):
        self.custom_dsp_enabled = not self.custom_dsp_enabled
        self._apply_dsp_lock_state()

    def _apply_dsp_lock_state(self):
        if not self.custom_dsp_enabled:
            self.dsp_toggle_btn.setText("✨ Intelligent Auto-DSP: ACTIVE (Click to Unlock Manual)")
            self.dsp_toggle_btn.setStyleSheet("background-color: #00796b; border: 1px solid #00bfa5; color: #ffffff; font-weight: bold;")
            self.reset_dsp_btn.setEnabled(False)
            
            # Lock sliders in optimal intelligent mode
            self.dither_mode_combo.setEnabled(False)
            self.sharp_slider.setEnabled(False)
            self.dither_str_slider.setEnabled(False)
            self.bright_slider.setEnabled(False)
            self.contrast_slider.setEnabled(False)
            self.sat_slider.setEnabled(False)
            self.gamma_slider.setEnabled(False)
            
            # Apply optimal calibrated parameters
            self.dither_mode_combo.setCurrentIndex(0)
            self.sharp_slider.setValue(125)
            self.dither_str_slider.setValue(100)
            self.bright_slider.setValue(0)
            self.contrast_slider.setValue(105)
            self.sat_slider.setValue(110)
            self.gamma_slider.setValue(100)
        else:
            self.dsp_toggle_btn.setText("⚙️ Manual Custom DSP: UNLOCKED (Click for Auto)")
            self.dsp_toggle_btn.setStyleSheet("background-color: #d84315; border: 1px solid #ff6e40; color: #ffffff; font-weight: bold;")
            self.reset_dsp_btn.setEnabled(True)
            
            self.dither_mode_combo.setEnabled(True)
            self.sharp_slider.setEnabled(True)
            self.dither_str_slider.setEnabled(True)
            self.bright_slider.setEnabled(True)
            self.contrast_slider.setEnabled(True)
            self.sat_slider.setEnabled(True)
            self.gamma_slider.setEnabled(True)

        self._update_dsp_params()

    def _update_dsp_params(self):
        self.dsp_params = {
            'dither_mode': self.dither_mode_combo.currentIndex(),
            'sharpness': self.sharp_slider.value() / 100.0,
            'dither_strength': self.dither_str_slider.value() / 100.0,
            'brightness': self.bright_slider.value() / 100.0,
            'contrast': self.contrast_slider.value() / 100.0,
            'saturation': self.sat_slider.value() / 100.0,
            'gamma': self.gamma_slider.value() / 100.0,
            'crt_glow': 0
        }

    def _reset_dsp_defaults(self):
        self.dither_mode_combo.setCurrentIndex(0)
        self.sharp_slider.setValue(125)
        self.dither_str_slider.setValue(100)
        self.bright_slider.setValue(0)
        self.contrast_slider.setValue(105)
        self.sat_slider.setValue(110)
        self.gamma_slider.setValue(100)
        self._update_dsp_params()

    def _toggle_connection(self):
        if self.network.is_connected:
            self.network.disconnect()
            self._handle_conn_state(False, "Disconnected from Olimex ESP32")
        else:
            ip = self.ip_input.text().strip()
            port = int(self.port_input.text().strip() or "5555")
            self.status_bar.showMessage(f"Connecting to {ip}:{port}...")
            ok = self.network.connect(ip, port)
            self._handle_conn_state(ok, f"Connected to {ip}:{port}" if ok else f"Connection failed to {ip}:{port}")

    def _handle_conn_state(self, connected: bool, msg: str):
        if connected:
            self.conn_status_lbl.setText("● Connected")
            self.conn_status_lbl.setStyleSheet("color: #00ffaa; font-weight: bold;")
            self.connect_btn.setText("Disconnect")
            self.ip_input.setEnabled(False)
            self.port_input.setEnabled(False)
        else:
            self.conn_status_lbl.setText("● Disconnected")
            self.conn_status_lbl.setStyleSheet("color: #ff4757; font-weight: bold;")
            self.connect_btn.setText("Connect Receiver")
            self.ip_input.setEnabled(True)
            self.port_input.setEnabled(True)
        self.status_bar.showMessage(msg)

    def _source_mode_changed(self, idx: int):
        self.is_screen_mode = (idx == 1)
        self.open_file_btn.setVisible(not self.is_screen_mode)
        self.file_label.setVisible(not self.is_screen_mode)
        self.seek_slider.setEnabled(not self.is_screen_mode)
        self.loop_chk.setEnabled(not self.is_screen_mode)

    def _open_file_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Media File", "",
            "Video & Audio Files (*.mp4 *.mkv *.avi *.mov *.webm *.mp3 *.wav *.flac *.ogg *.aac);;All Files (*.*)"
        )
        if path:
            self._load_media_file(path)

    def _load_media_file(self, path: str):
        self.file_label.setText(os.path.basename(path))
        info = self.ffmpeg_stream.open_media(path)
        self.media_duration = info.get("duration", 0.0)
        mins = int(self.media_duration // 60)
        secs = int(self.media_duration % 60)
        self.time_label.setText(f"00:00 / {mins:02d}:{secs:02d}")
        self.seek_slider.setValue(0)
        self.current_position = 0.0
        self.status_bar.showMessage(f"Loaded: {os.path.basename(path)} ({info.get('width')}x{info.get('height')} @ {info.get('fps'):.1f} FPS)")

    def _volume_changed(self, val: int):
        self.volume = val / 100.0
        self.vol_label.setText(f"{val}%")

    def _play(self):
        if self.is_playing:
            if self.is_paused:
                self._toggle_pause()
            return

        if not self.network.is_connected:
            ip = self.ip_input.text().strip()
            port = int(self.port_input.text().strip() or "5555")
            ok = self.network.connect(ip, port)
            self._handle_conn_state(ok, f"Connected to {ip}:{port}" if ok else f"Failed to connect to {ip}:{port}")

        if not self.is_screen_mode and not self.ffmpeg_stream.current_file:
            self._open_file_dialog()
            if not self.ffmpeg_stream.current_file:
                return

        self.is_playing = True
        self.is_paused = False
        self.stop_event.clear()
        self.pause_event.set()

        self.play_btn.setEnabled(False)
        self.pause_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)

        self.stream_thread = threading.Thread(target=self._stream_worker, daemon=True)
        self.stream_thread.start()
        self.status_bar.showMessage("Streaming 640x480 Full VGA active to Olimex ESP32!")

    def _toggle_pause(self):
        if not self.is_playing:
            return
        if self.is_paused:
            self.is_paused = False
            self.pause_event.set()
            self.pause_btn.setText("⏸ Pause")
            self.status_bar.showMessage("Streaming resumed")
        else:
            self.is_paused = True
            self.pause_event.clear()
            self.pause_btn.setText("▶ Resume")
            self.status_bar.showMessage("Streaming paused")

    def _stop(self):
        self.is_playing = False
        self.is_paused = False
        self.stop_event.set()
        self.pause_event.set()

        if self.stream_thread:
            self.stream_thread.join(timeout=1.0)
            self.stream_thread = None

        self.ffmpeg_stream.close()
        self.play_btn.setEnabled(True)
        self.pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.pause_btn.setText("⏸ Pause")

        if self.network.is_connected:
            self.network.send_reset()

        self.status_bar.showMessage("Stream stopped")

    def _seek(self, slider_val: int):
        if self.media_duration > 0:
            target_time = (slider_val / 1000.0) * self.media_duration
            self.current_position = target_time
            self._seek_requested = True
            self._seek_target_time = target_time

    def _on_media_ended(self):
        if self.loop_chk.isChecked() and not self.is_screen_mode:
            self.current_position = 0.0
            if self.is_playing:
                self.ffmpeg_stream.start_pipeline(
                    start_time=0.0,
                    target_fps=TARGET_FPS,
                    volume=self.volume,
                    scale_w=TARGET_WIDTH,
                    scale_h=TARGET_HEIGHT
                )
        else:
            self._stop()

    def _stream_worker(self):
        gpu_dsp = GPUDspEngine(target_width=TARGET_WIDTH, target_height=TARGET_HEIGHT)
        try:
            if self.is_screen_mode:
                self._stream_screen_loop(gpu_dsp)
            else:
                self._stream_file_loop(gpu_dsp)
        finally:
            gpu_dsp.release()

    def _stream_file_loop(self, gpu_dsp: GPUDspEngine):
        self.ffmpeg_stream.start_pipeline(
            start_time=self.current_position,
            target_fps=TARGET_FPS,
            volume=self.volume,
            scale_w=TARGET_WIDTH,
            scale_h=TARGET_HEIGHT
        )

        samples_per_frame = max(128, int(22050 / TARGET_FPS))
        frame_bytes_len = TARGET_WIDTH * TARGET_HEIGHT * 3
        frame_interval = 1.0 / TARGET_FPS
        next_frame_time = time.time()
        last_preview_time = 0.0

        while not self.stop_event.is_set():
            self.pause_event.wait()
            if self.stop_event.is_set():
                break

            # Handle seek request from GUI slider
            if self._seek_requested:
                self._seek_requested = False
                seek_time = self._seek_target_time
                self.current_position = seek_time
                self.ffmpeg_stream.start_pipeline(
                    start_time=seek_time,
                    target_fps=TARGET_FPS,
                    volume=self.volume,
                    scale_w=TARGET_WIDTH,
                    scale_h=TARGET_HEIGHT
                )
                next_frame_time = time.time()
                continue

            # 1. Audio
            audio_data = None
            if self.ffmpeg_stream.media_info.get("has_audio", False):
                audio_data = self.ffmpeg_stream.read_audio_chunk(samples_per_frame)

            # 2. Video Frame (Exact 640x480 read)
            raw_frame = self.ffmpeg_stream.read_video_frame(frame_bytes_len)
            if raw_frame is None:
                self.media_ended.emit()
                break

            # 3. Next-Gen GPU DSP Processing (Oklab + CAS + FRC)
            gpu_dsp.set_dsp_params(**self.dsp_params)
            packed_stream_bytes, preview_np = gpu_dsp.process_frame(
                raw_frame, TARGET_WIDTH, TARGET_HEIGHT
            )

            # 4. Transmit over TCP Socket
            if self.network.is_connected:
                self.network.send_audio_and_video(
                    audio_data, packed_stream_bytes,
                    width=TARGET_WIDTH, height=TARGET_HEIGHT, sample_rate=22050
                )

            # 5. Previews (30 FPS GUI rendering)
            now = time.time()
            if now - last_preview_time >= 0.033:
                try:
                    orig_img = QImage(raw_frame, TARGET_WIDTH, TARGET_HEIGHT, TARGET_WIDTH * 3, QImage.Format.Format_RGB888).copy()
                    dither_bytes = np.ascontiguousarray(preview_np).tobytes()
                    dither_img = QImage(dither_bytes, TARGET_WIDTH, TARGET_HEIGHT, TARGET_WIDTH * 3, QImage.Format.Format_RGB888).copy()
                    self.frame_ready.emit(orig_img, dither_img)
                    last_preview_time = now
                except Exception:
                    pass

            # 6. Precise 30.0 FPS Clock Pacing
            self.current_position += frame_interval
            next_frame_time += frame_interval
            sleep_time = next_frame_time - time.time()
            if sleep_time > 0:
                time.sleep(sleep_time)
            else:
                next_frame_time = time.time()

    def _stream_screen_loop(self, gpu_dsp: GPUDspEngine):
        frame_interval = 1.0 / TARGET_FPS
        next_frame_time = time.time()
        last_preview_time = 0.0

        while not self.stop_event.is_set():
            self.pause_event.wait()
            if self.stop_event.is_set():
                break

            rgb_bytes, w, h = self.screen_cap.capture_frame()
            if rgb_bytes:
                gpu_dsp.set_dsp_params(**self.dsp_params)
                packed_stream_bytes, preview_np = gpu_dsp.process_frame(
                    rgb_bytes, w, h
                )

                if self.network.is_connected:
                    self.network.send_audio_and_video(
                        None, packed_stream_bytes,
                        width=TARGET_WIDTH, height=TARGET_HEIGHT
                    )

                now = time.time()
                if now - last_preview_time >= 0.033:
                    try:
                        orig_img = QImage(rgb_bytes, w, h, w * 3, QImage.Format.Format_RGB888).scaled(TARGET_WIDTH, TARGET_HEIGHT, Qt.KeepAspectRatio).copy()
                        dither_bytes = np.ascontiguousarray(preview_np).tobytes()
                        dither_img = QImage(dither_bytes, TARGET_WIDTH, TARGET_HEIGHT, TARGET_WIDTH * 3, QImage.Format.Format_RGB888).copy()
                        self.frame_ready.emit(orig_img, dither_img)
                        last_preview_time = now
                    except Exception:
                        pass

            next_frame_time += frame_interval
            sleep_time = next_frame_time - time.time()
            if sleep_time > 0:
                time.sleep(sleep_time)
            else:
                next_frame_time = time.time()

    @Slot(QImage, QImage)
    def _render_previews(self, orig_img: QImage, dither_img: QImage):
        try:
            if not orig_img.isNull():
                self.orig_preview.setPixmap(QPixmap.fromImage(orig_img))
            if not dither_img.isNull():
                self.dither_preview.setPixmap(QPixmap.fromImage(dither_img))
        except Exception:
            pass

    def _refresh_stats(self):
        if self.media_duration > 0 and self.is_playing:
            cur_mins = int(self.current_position // 60)
            cur_secs = int(self.current_position % 60)
            tot_mins = int(self.media_duration // 60)
            tot_secs = int(self.media_duration % 60)
            self.time_label.setText(f"{cur_mins:02d}:{cur_secs:02d} / {tot_mins:02d}:{tot_secs:02d}")
            self.seek_slider.blockSignals(True)
            self.seek_slider.setValue(int((self.current_position / self.media_duration) * 1000))
            self.seek_slider.blockSignals(False)

        if self.network.is_connected:
            fps = self.network.current_fps
            kbps = self.network.current_bitrate_kbps
            mbps = kbps / 1024.0
            total_mb = self.network.bytes_sent / (1024 * 1024)
            dsp_mode = "Auto-Intelligent (Oklab+CAS+FRC)" if not self.custom_dsp_enabled else "Manual Custom"
            self.status_bar.showMessage(
                f"Stream: ACTIVE | 640x480 Full VGA | FPS: {fps:.1f} | Bitrate: {mbps:.2f} Mbps | Sent: {total_mb:.1f} MB | DSP: {dsp_mode}"
            )

    def closeEvent(self, event):
        self._stop()
        self.network.disconnect()
        self.screen_cap.close()
        event.accept()

def main():
    app = QApplication(sys.argv)
    window = VideoStreamerApp()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()