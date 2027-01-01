"""
Real-Hardware Benchmark & Authentic VGA Framebuffer Capture Suite
=================================================================
Streams Big Buck Bunny 4K, Audio Visualizer, and Live Desktop directly to the
attached Olimex ESP32-SBC-FabGL board, records real ESP32 telemetry, and
captures authentic live VGA framebuffer screenshots directly from the ESP32.
"""

import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from desktop.audio_dsp import AudioDspEngine, AudioVisualizer
from desktop.media_sources import FFmpegMediaSource, ScreenCaptureSource
from desktop.protocol import (
    MODE_BT,
    MODE_WIFI,
    decode_rgb222_to_rgb24,
    encode_delta_or_full,
    encode_half_res_delta,
    pack_audio_adpcm_packet,
    pack_audio_pcm8_packet,
)
from desktop.transport import SerialDeviceHelper, StreamTransport, list_bt_targets, list_serial_ports
from desktop.video_dsp import GPUDspEngine

BBB_PATH = r"D:\01_Dosyalarim\Medya_ve_Retro\Videolar\Big Buck Bunny 60fps 4K - Official Blender Foundation Short Film (2160p_60fps_AV1-128kbit_AAC).mp4"
OUT_DIR = os.path.join(REPO_ROOT, "assets", "screenshots")


def save_vga_png(raw_rgb222: bytes, w: int, h: int, path: str, scale: int = 2) -> np.ndarray:
    rgb = decode_rgb222_to_rgb24(raw_rgb222, w, h)
    img = Image.fromarray(rgb)
    if scale > 1:
        img = img.resize((w * scale, h * scale), Image.Resampling.NEAREST)
    img.save(path)
    return rgb


def find_esp_port() -> Optional[str]:
    for p in list_serial_ports():
        if p["is_esp_usb"]:
            return p["device"]
    return None


def make_comparison_grid(panels: List[Tuple[str, np.ndarray]], out_path: str):
    """Build a crisp labeled 2-column or 3-column comparison grid from real VGA captures."""
    if not panels:
        return
    try:
        font = ImageFont.truetype("consola.ttf", 16)
    except Exception:
        font = ImageFont.load_default()

    tw, th = 640, 480
    hdr_h = 34
    pad = 12
    cols = 2 if len(panels) <= 4 else 3
    rows = (len(panels) + cols - 1) // cols

    cw = cols * tw + (cols + 1) * pad
    ch = rows * (th + hdr_h) + (rows + 1) * pad
    canvas = Image.new("RGB", (cw, ch), (10, 15, 29))
    draw = ImageDraw.Draw(canvas)

    for idx, (label, arr) in enumerate(panels):
        r = idx // cols
        c = idx % cols
        x = pad + c * (tw + pad)
        y = pad + r * (th + hdr_h + pad)
        draw.rectangle([x, y, x + tw, y + hdr_h], fill=(16, 32, 66), outline=(56, 189, 248))
        draw.text((x + 12, y + 8), label, fill=(240, 249, 255), font=font)
        pimg = Image.fromarray(arr).resize((tw, th), Image.Resampling.NEAREST)
        canvas.paste(pimg, (x, y + hdr_h))
        draw.rectangle([x, y + hdr_h, x + tw, y + hdr_h + th], outline=(30, 58, 109))

    canvas.save(out_path)


def run_video_preset(
    tr: StreamTransport,
    media: FFmpegMediaSource,
    name: str,
    start_sec: float,
    duration_sec: float,
    w: int,
    h: int,
    fps: float,
    dither_mode: int,
    audio_rate: int,
    use_adpcm: bool,
    sharpness: float = 1.15,
    contrast: float = 1.06,
    saturation: float = 1.12,
    half_res: bool = False,
    capture_path: Optional[str] = None,
    osd: bool = True,
) -> Tuple[Dict, Optional[np.ndarray]]:
    print(f"\n=== Preset: {name} ({w}x{h} @ {fps:.0f}fps, dither={dither_mode}, audio={audio_rate}Hz {'ADPCM' if use_adpcm else 'PCM8'}) ===")
    tr.set_resolution(w, h)
    time.sleep(0.25)
    tr.set_osd(osd)

    dw, dh = (w // 2, h // 2) if half_res else (w, h)
    gpu = GPUDspEngine(dw, dh)
    gpu.set_dsp_params(dither_mode=dither_mode, sharpness=sharpness, contrast=contrast, saturation=saturation)
    adsp = AudioDspEngine(audio_rate)
    media.start_pipeline(
        start_time=start_sec, target_fps=fps, audio_sample_rate=audio_rate,
        scale_w=dw, scale_h=dh, aspect_mode="crop", audio_only=False,
    )

    frame_bytes = dw * dh * 3
    spf = audio_rate / fps
    acc = 0.0
    dt = 1.0 / fps
    t0 = time.perf_counter()
    next_t = t0
    deadline = t0 + duration_sec

    prev_u8 = None
    prev_half = None
    fidx = 0
    total_tx_bytes = 0
    total_raw_bytes = 0
    esp_fps_samples = []
    afill_samples = []
    codecs = {}
    cap_rgb = None
    cap_src_rgb = None
    cap_done = False

    while time.perf_counter() < deadline:
        raw_rgb = media.read_video_frame(frame_bytes)
        if raw_rgb is None:
            break
        acc += spf
        ns = int(acc)
        acc -= ns
        f32, _ = media.read_audio_samples(ns, wait_ms=5.0)
        pcm_u8, pcm_i16, _ = adsp.process_float32(f32)
        apkt = pack_audio_adpcm_packet(pcm_i16, audio_rate) if use_adpcm else pack_audio_pcm8_packet(pcm_u8, audio_rate)

        packed_u8, _prev = gpu.process_frame(raw_rgb, dw, dh)
        is_key = (fidx % 45 == 0)
        if half_res:
            vpkt, codec, prev_half = encode_half_res_delta(packed_u8, prev_half, w, h, force_keyframe=is_key, already_half=True)
        else:
            vpkt, codec = encode_delta_or_full(packed_u8, prev_u8, w, h, tile_size=16, force_keyframe=is_key)
            prev_u8 = packed_u8
        key_c = codec.split("(")[0]
        codecs[key_c] = codecs.get(key_c, 0) + 1

        ok = tr.send_media_frame(vpkt, apkt, raw_video_bytes=w * h, codec_name=codec)
        if not ok:
            print("  ERROR: transport send failed!")
            break
        total_tx_bytes += len(vpkt) + len(apkt)
        total_raw_bytes += w * h
        fidx += 1

        if tr.telemetry.real_fps > 0 and fidx > 15:
            esp_fps_samples.append(tr.telemetry.real_fps)
            afill_samples.append(tr.telemetry.audio_fill_pct)

        # Capture live framebuffer ~65% into the run (stable scene + settled FPS OSD)
        if capture_path and not cap_done and time.perf_counter() >= t0 + duration_sec * 0.65:
            cap = tr.capture_framebuffer(timeout=4.0)
            if cap is not None:
                cw, ch, craw = cap
                cap_rgb = save_vga_png(craw, cw, ch, capture_path, scale=2)
                cap_src_rgb = np.frombuffer(raw_rgb, dtype=np.uint8).reshape((dh, dw, 3)).copy()
                print(f"  Captured LIVE VGA framebuffer: {cw}x{ch} -> {os.path.basename(capture_path)}")
            cap_done = True

        next_t += dt
        sl = next_t - time.perf_counter()
        if sl > 0:
            time.sleep(sl)
        else:
            next_t = time.perf_counter()

    elapsed = max(0.01, time.perf_counter() - t0)
    media.close()
    gpu.release()

    result = {
        "name": name,
        "resolution": f"{w//2}x{h//2}->{w}x{h}" if half_res else f"{w}x{h}",
        "target_fps": fps,
        "tx_fps": round(fidx / elapsed, 2),
        "esp32_fps": round(float(np.mean(esp_fps_samples)), 2) if esp_fps_samples else round(tr.telemetry.real_fps, 2),
        "bitrate_kbps": round((total_tx_bytes * 8.0 / 1024.0) / elapsed, 1),
        "compression_ratio": round(total_raw_bytes / max(total_tx_bytes, 1), 2),
        "audio_mode": f"{audio_rate}Hz {'ADPCM' if use_adpcm else 'NS-PCM8'}",
        "audio_fill_pct": round(float(np.mean(afill_samples)), 1) if afill_samples else tr.telemetry.audio_fill_pct,
        "free_heap_kb": tr.telemetry.free_heap_kb,
        "free_psram_kb": tr.telemetry.free_psram_kb,
        "wifi_rssi_dbm": tr.telemetry.wifi_rssi,
        "codecs": codecs,
        "frames": fidx,
    }
    print("  Result:", json.dumps(result))
    return result, cap_rgb, cap_src_rgb


def run_audio_viz_test(tr: StreamTransport, media: FFmpegMediaSource, duration_sec: float = 8.0) -> Dict:
    print("\n=== Preset: Audio Visualizer (44.1 kHz NS-PCM8) ===")
    w, h, fps, sr = 320, 240, 20.0, 44100
    tr.set_resolution(w, h)
    time.sleep(0.2)
    tr.set_osd(True)

    gpu = GPUDspEngine(w, h)
    gpu.set_dsp_params(dither_mode=2, sharpness=0.6, contrast=1.08, saturation=1.20)
    adsp = AudioDspEngine(sr)
    viz = AudioVisualizer(w, h)
    viz.set_metadata("Big Buck Bunny", "Blender Foundation OST", "44.1k NS-PCM8")
    viz.style = 0

    media.start_pipeline(start_time=245.0, target_fps=fps, audio_sample_rate=sr, audio_only=True)
    spf = sr / fps
    acc = 0.0
    dt = 1.0 / fps
    t0 = time.perf_counter()
    next_t = t0
    prev_u8 = None
    fidx = 0
    total_bytes = 0
    total_raw = 0
    cap_done = False

    while time.perf_counter() < t0 + duration_sec:
        acc += spf
        ns = int(acc)
        acc -= ns
        f32, _ = media.read_audio_samples(ns, wait_ms=10.0)
        pcm_u8, _i16, pf32 = adsp.process_float32(f32)
        apkt = pack_audio_pcm8_packet(pcm_u8, sr)
        raw_rgb = viz.render(pf32, sr, 60.0 + (time.perf_counter() - t0), 634.6)
        packed_u8, _ = gpu.process_frame(raw_rgb, w, h)
        vpkt, codec = encode_delta_or_full(packed_u8, prev_u8, w, h, force_keyframe=(fidx % 40 == 0))
        prev_u8 = packed_u8
        if not tr.send_media_frame(vpkt, apkt, raw_video_bytes=w * h, codec_name=codec):
            break
        total_bytes += len(vpkt) + len(apkt)
        total_raw += w * h
        fidx += 1

        if not cap_done and time.perf_counter() >= t0 + duration_sec * 0.65:
            cap = tr.capture_framebuffer(timeout=4.0)
            if cap:
                save_vga_png(cap[2], cap[0], cap[1], os.path.join(OUT_DIR, "vga_audio_visualizer.png"), scale=2)
                print("  Captured vga_audio_visualizer.png")
            cap_done = True

        next_t += dt
        sl = next_t - time.perf_counter()
        if sl > 0:
            time.sleep(sl)
        else:
            next_t = time.perf_counter()

    elapsed = max(0.01, time.perf_counter() - t0)
    media.close()
    gpu.release()
    res = {
        "name": "Audio Visualizer (Wi-Fi)",
        "resolution": "320x240",
        "target_fps": fps,
        "tx_fps": round(fidx / elapsed, 2),
        "esp32_fps": round(tr.telemetry.real_fps, 2),
        "bitrate_kbps": round((total_bytes * 8.0 / 1024.0) / elapsed, 1),
        "compression_ratio": round(total_raw / max(total_bytes, 1), 2),
        "audio_mode": "44100Hz NS-PCM8",
        "audio_fill_pct": tr.telemetry.audio_fill_pct,
        "free_heap_kb": tr.telemetry.free_heap_kb,
        "free_psram_kb": tr.telemetry.free_psram_kb,
    }
    print("  Result:", json.dumps(res))
    return res


def run_desktop_test(tr: StreamTransport, duration_sec: float = 6.0) -> Dict:
    print("\n=== Preset: Live Desktop Capture (320x240, Static Bayer + Delta Tiles) ===")
    w, h, fps = 320, 240, 30.0
    tr.set_resolution(w, h)
    time.sleep(0.2)
    sc = ScreenCaptureSource()
    gpu = GPUDspEngine(w, h)
    gpu.set_dsp_params(dither_mode=2, sharpness=1.1, contrast=1.02, saturation=1.05)

    t0 = time.perf_counter()
    next_t = t0
    dt = 1.0 / fps
    prev_u8 = None
    fidx = 0
    total_bytes = 0
    total_raw = 0
    while time.perf_counter() < t0 + duration_sec:
        raw_rgb, cw, ch = sc.capture_frame(w, h, "fit")
        if raw_rgb:
            packed_u8, _ = gpu.process_frame(raw_rgb, cw, ch)
            vpkt, codec = encode_delta_or_full(packed_u8, prev_u8, w, h, force_keyframe=(fidx % 45 == 0))
            prev_u8 = packed_u8
            if not tr.send_media_frame(vpkt, None, raw_video_bytes=w * h, codec_name=codec):
                break
            total_bytes += len(vpkt)
            total_raw += w * h
            fidx += 1
        next_t += dt
        sl = next_t - time.perf_counter()
        if sl > 0:
            time.sleep(sl)
        else:
            next_t = time.perf_counter()

    elapsed = max(0.01, time.perf_counter() - t0)
    sc.close()
    gpu.release()
    res = {
        "name": "Live Desktop (Wi-Fi Delta)",
        "resolution": "320x240",
        "target_fps": fps,
        "tx_fps": round(fidx / elapsed, 2),
        "esp32_fps": round(tr.telemetry.real_fps, 2),
        "bitrate_kbps": round((total_bytes * 8.0 / 1024.0) / elapsed, 1),
        "compression_ratio": round(total_raw / max(total_bytes, 1), 2),
        "audio_mode": "WASAPI Loopback Ready",
        "free_heap_kb": tr.telemetry.free_heap_kb,
        "free_psram_kb": tr.telemetry.free_psram_kb,
    }
    print("  Result:", json.dumps(res))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="")
    ap.add_argument("--scene-sec", type=float, default=146.0)
    ap.add_argument("--bt", action="store_true")
    args = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    port = find_esp_port()
    ip = args.ip
    if not ip and port and not args.bt:
        info = SerialDeviceHelper(port).get_info()
        print("USB INFO:", info)
        if info:
            ip = info.get("ip", "")

    if args.bt:
        targets = [t for t in list_bt_targets() if t.get("is_fabgl")]
        print("BT Targets:", targets)
        if not targets:
            print("NO PAIRED FABGL BT DEVICE FOUND")
            sys.exit(2)
        tr = StreamTransport()
        ok, msg = tr.connect_bluetooth_rfcomm(targets[0]["target"])
        print(msg)
        if not ok:
            sys.exit(3)
        media = FFmpegMediaSource()
        media.open_media(BBB_PATH)
        res, _, _ = run_video_preset(
            tr, media, "Bluetooth SPP (160x120 2x + ADPCM)",
            args.scene_sec, 10.0, 320, 240, 15.0,
            dither_mode=2, audio_rate=16000, use_adpcm=True, half_res=True,
            capture_path=os.path.join(OUT_DIR, "vga_bbb_bluetooth.png"),
        )
        tr.send_reset()
        tr.disconnect()
        with open(os.path.join(REPO_ROOT, "tools", "_tmp_bt_bench.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
        return

    if not ip:
        print("ERROR: Could not determine ESP32 IP address.")
        sys.exit(1)

    tr = StreamTransport()
    assert tr.connect_wifi(ip, 5555), f"Failed to connect to {ip}:5555"
    print(f"Connected to ESP32 over Wi-Fi at {ip}:5555")

    # 1. Standby Dashboard screenshot
    tr.send_reset()
    time.sleep(0.5)
    cap_sb = tr.capture_framebuffer(timeout=4.0)
    if cap_sb:
        save_vga_png(cap_sb[2], cap_sb[0], cap_sb[1], os.path.join(OUT_DIR, "vga_standby.png"), scale=2)
        print("Captured vga_standby.png")

    media = FFmpegMediaSource()
    media.open_media(BBB_PATH)

    # Save exact original frame for comparison grid
    media.start_pipeline(start_time=args.scene_sec + 5.0, target_fps=1.0, scale_w=320, scale_h=240, aspect_mode="crop")
    orig_bytes = media.read_video_frame(320 * 240 * 3)
    media.close()
    orig_np = np.frombuffer(orig_bytes, dtype=np.uint8).reshape((240, 320, 3)).copy() if orig_bytes else None

    results = []
    comp_panels: List[Tuple[str, np.ndarray]] = []
    matched_orig: Optional[np.ndarray] = None

    # 2. No-Dither Baseline
    r, c, _src = run_video_preset(
        tr, media, "Wi-Fi Baseline (No Dither)",
        args.scene_sec, 7.0, 320, 240, 30.0,
        dither_mode=4, audio_rate=32000, use_adpcm=False, sharpness=0.0, contrast=1.0, saturation=1.0,
        capture_path=os.path.join(OUT_DIR, "vga_bbb_wifi_nodither.png"),
    )
    results.append(r)

    # 3. Oklab Bayer 8x8 + Temporal FRC + CAS (Recommended Default)
    r, c_bayer, src_bayer = run_video_preset(
        tr, media, "Wi-Fi Oklab Bayer 8x8 + FRC + CAS",
        args.scene_sec, 9.0, 320, 240, 30.0,
        dither_mode=0, audio_rate=32000, use_adpcm=False,
        capture_path=os.path.join(OUT_DIR, "vga_bbb_wifi_bayer8_frc.png"),
    )
    results.append(r)
    matched_orig = src_bayer if src_bayer is not None else orig_np

    if matched_orig is not None:
        comp_panels.append(("Original 4K Source (Exact Matched Frame)", matched_orig))
    if c is not None:
        comp_panels.append(("Nearest RGB222 (No Dither Baseline)", c))
    if c_bayer is not None:
        comp_panels.append(("Oklab Bayer 8x8 + FRC + CAS (Wi-Fi)", c_bayer))

    # 4. Oklab IGN Blue Noise + CAS
    r, c, _src = run_video_preset(
        tr, media, "Wi-Fi Oklab IGN Blue Noise + CAS",
        args.scene_sec, 8.0, 320, 240, 30.0,
        dither_mode=1, audio_rate=32000, use_adpcm=False,
        capture_path=os.path.join(OUT_DIR, "vga_bbb_wifi_bluenoise.png"),
    )
    results.append(r)
    if c is not None:
        comp_panels.append(("Oklab IGN Blue Noise + CAS (Wi-Fi)", c))

    # 5. Floyd-Steinberg Error Diffusion (Quality showcase)
    r, c, _src = run_video_preset(
        tr, media, "Wi-Fi Floyd-Steinberg Error Diffusion",
        args.scene_sec, 7.0, 320, 240, 15.0,
        dither_mode=5, audio_rate=32000, use_adpcm=False,
        capture_path=os.path.join(OUT_DIR, "vga_bbb_wifi_floyd_steinberg.png"),
    )
    results.append(r)
    if c is not None:
        comp_panels.append(("Floyd-Steinberg Error Diffusion (Wi-Fi)", c))

    # 6. Static Bayer 8x8 Turbo (60 FPS target to measure true max sustained Wi-Fi FPS)
    r, c, _src = run_video_preset(
        tr, media, "Wi-Fi Static Bayer 8x8 Turbo (60 FPS target)",
        args.scene_sec, 8.0, 320, 240, 60.0,
        dither_mode=2, audio_rate=32000, use_adpcm=False,
        capture_path=os.path.join(OUT_DIR, "vga_bbb_wifi_turbo.png"),
    )
    results.append(r)

    # 7. Audio Visualizer mode
    results.append(run_audio_viz_test(tr, media, duration_sec=7.0))

    # 8. Live Desktop capture mode
    results.append(run_desktop_test(tr, duration_sec=6.0))

    # Comparison grid
    if comp_panels:
        make_comparison_grid(comp_panels, os.path.join(OUT_DIR, "vga_bbb_comparison.png"))
        print("Saved vga_bbb_comparison.png")

    tr.send_reset()
    tr.disconnect()

    out_json = os.path.join(REPO_ROOT, "tools", "_tmp_wifi_bench.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"\nDONE! Saved benchmark report to {out_json}")


if __name__ == "__main__":
    main()
