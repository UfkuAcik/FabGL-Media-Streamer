"""
Binary Protocol v2.0 ('FGL2') & Fast Vectorized Media Encoders
===============================================================
Supports:
  - 6-bit lossless RGB222 packing (4 pixels -> 3 bytes, -25% bandwidth)
  - Fast PackBits-style RLE compression
  - Dirty 16x16 macroblock tile delta encoding (automatic best-mode selection)
  - Half-resolution (160x120) 2x2 pixel-doubled encoding for Bluetooth SPP
  - Standard Intel/DVI 4-bit IMA-ADPCM audio codec (4:1 compression)
  - Hardware telemetry & VGA framebuffer capture packets
"""

from dataclasses import dataclass
import struct
from typing import Tuple
import numpy as np

# Magic bytes: 'FGL2' little-endian
PROTOCOL_MAGIC = 0x324C4746
HEADER_FORMAT = "<IBBHHI"  # magic(4), type(1), flags(1), param1(2), param2(2), payload_len(4) = 14 bytes
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)

# Video packet types
PKT_VIDEO_RAW8       = 0x01
PKT_VIDEO_PACK6      = 0x02
PKT_VIDEO_RLE        = 0x03
PKT_VIDEO_DELTA      = 0x04
PKT_VIDEO_HALF_RLE   = 0x05
PKT_VIDEO_HALF_PACK6 = 0x06

# Audio packet types
PKT_AUDIO_PCM8  = 0x10
PKT_AUDIO_ADPCM = 0x11

# Control packet types
PKT_CONTROL = 0x20
PKT_RESET   = 0x21

CTRL_SET_OSD     = 0x01
CTRL_SET_RES     = 0x02
CTRL_SET_MODE    = 0x03
CTRL_SET_VOLUME  = 0x04
CTRL_MOVE_SCREEN = 0x05

# Framebuffer capture
PKT_CAPTURE_REQ  = 0x30
PKT_CAPTURE_RESP = 0x31

# Device -> PC telemetry
PKT_TELEMETRY = 0x40
TELEMETRY_FORMAT = "<fHHHHHhBBIH"  # 24 bytes
TELEMETRY_SIZE = struct.calcsize(TELEMETRY_FORMAT)

MODE_WIFI = 0
MODE_BT   = 1

UDP_DISCOVER_PORT = 5556
TCP_STREAM_PORT   = 5555
UDP_AUDIO_PORT    = 5557

# IMA-ADPCM tables (Intel/DVI standard)
_IMA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
)
_IMA_INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8
)


@dataclass
class TelemetryData:
    real_fps: float = 0.0
    width: int = 320
    height: int = 240
    audio_fill_pct: int = 0
    free_heap_kb: int = 0
    free_psram_kb: int = 0
    wifi_rssi: int = 0
    transport_mode: int = MODE_WIFI
    flags: int = 0
    frames_rendered: int = 0


def pack_header(pkt_type: int, flags: int = 0, param1: int = 0, param2: int = 0, payload_len: int = 0) -> bytes:
    return struct.pack(HEADER_FORMAT, PROTOCOL_MAGIC, pkt_type & 0xFF, flags & 0xFF,
                       param1 & 0xFFFF, param2 & 0xFFFF, payload_len & 0xFFFFFFFF)


def unpack_header(data: bytes) -> Tuple[int, int, int, int, int, int]:
    return struct.unpack(HEADER_FORMAT, data)


def parse_telemetry(payload: bytes) -> TelemetryData:
    if len(payload) < TELEMETRY_SIZE:
        return TelemetryData()
    (fps, w, h, afill, fheap, fpsram, rssi, mode, flags, frames, _res) = struct.unpack(
        TELEMETRY_FORMAT, payload[:TELEMETRY_SIZE]
    )
    return TelemetryData(
        real_fps=fps,
        width=w,
        height=h,
        audio_fill_pct=afill,
        free_heap_kb=fheap,
        free_psram_kb=fpsram,
        wifi_rssi=rssi,
        transport_mode=mode,
        flags=flags,
        frames_rendered=frames,
    )


def pack_control_packet(subcmd: int, param1: int = 0, param2: int = 0) -> bytes:
    return pack_header(PKT_CONTROL, subcmd, param1, param2, 0)


def pack_reset_packet() -> bytes:
    return pack_header(PKT_RESET, 0, 0, 0, 0)


def pack_capture_req() -> bytes:
    return pack_header(PKT_CAPTURE_REQ, 0, 0, 0, 0)


def pack_rgb222_6bit(frame_u8: np.ndarray) -> bytes:
    """Losslessly pack 4 RGB222 pixels (6 bits each) into 3 bytes (-25% size)."""
    flat = np.ascontiguousarray(frame_u8, dtype=np.uint8).ravel() & 0x3F
    rem = flat.size % 4
    if rem:
        flat = np.pad(flat, (0, 4 - rem), mode="constant")
    q = flat.reshape(-1, 4)
    p0 = q[:, 0]
    p1 = q[:, 1]
    p2 = q[:, 2]
    p3 = q[:, 3]
    out = np.empty((q.shape[0], 3), dtype=np.uint8)
    out[:, 0] = p0 | ((p1 & 0x03) << 6)
    out[:, 1] = ((p1 >> 2) & 0x0F) | ((p2 & 0x0F) << 4)
    out[:, 2] = ((p2 >> 4) & 0x03) | (p3 << 2)
    return out.tobytes()


def encode_rle(data: np.ndarray) -> bytes:
    """
    Fast PackBits-style RLE using NumPy run detection.
    Format:
      ctrl < 128 : literal run of (ctrl + 1) raw bytes follow
      ctrl >= 128: repeat next byte ((ctrl - 128) + 3) times (range 3..130)
    """
    arr = np.ascontiguousarray(data, dtype=np.uint8).ravel()
    n = arr.size
    if n == 0:
        return b""

    # Identify run boundaries in C-speed via NumPy
    if n == 1:
        return bytes((0, int(arr[0])))

    diff = np.flatnonzero(arr[1:] != arr[:-1]) + 1
    # Fast-abort on high-entropy dithered frames: RLE cannot shrink data when
    # over 60% of adjacent pixels change (saves ~17 ms CPU per frame!)
    if diff.size > int(n * 0.60):
        # Valid non-shrinking literal header marker avoided by callers checking size
        raw_b = arr.tobytes()
        chunks = bytearray()
        for pos in range(0, n, 128):
            sz = min(128, n - pos)
            chunks.append(sz - 1)
            chunks.extend(raw_b[pos:pos + sz])
        return bytes(chunks)

    starts = np.empty(diff.size + 1, dtype=np.int32)
    starts[0] = 0
    starts[1:] = diff
    ends = np.empty_like(starts)
    ends[:-1] = diff
    ends[-1] = n
    lengths = ends - starts

    out = bytearray()
    raw_bytes = arr.tobytes()
    lit_start = -1
    lit_end = -1

    def flush_literal():
        nonlocal lit_start, lit_end
        if lit_start < 0:
            return
        pos = lit_start
        while pos < lit_end:
            chunk = min(128, lit_end - pos)
            out.append(chunk - 1)
            out.extend(raw_bytes[pos:pos + chunk])
            pos += chunk
        lit_start = -1
        lit_end = -1

    # Convert to Python lists for fast iteration over run descriptors
    starts_l = starts.tolist()
    lengths_l = lengths.tolist()
    for s, l in zip(starts_l, lengths_l):
        if l >= 3:
            flush_literal()
            val = raw_bytes[s]
            rem = l
            while rem >= 3:
                run = min(130, rem)
                out.append(128 + (run - 3))
                out.append(val)
                rem -= run
            if rem > 0:
                lit_start = s + l - rem
                lit_end = s + l
        else:
            if lit_start < 0:
                lit_start = s
                lit_end = s + l
            else:
                lit_end = s + l
    flush_literal()
    return bytes(out)


def encode_best_full_frame(frame_u8: np.ndarray, width: int, height: int) -> Tuple[bytes, str]:
    """Encode a full frame picking the smallest lossless representation (RLE vs PACK6 vs RAW8)."""
    raw_bytes = np.ascontiguousarray(frame_u8, dtype=np.uint8).tobytes()
    pack6_bytes = pack_rgb222_6bit(frame_u8)
    rle_bytes = encode_rle(frame_u8)

    if len(rle_bytes) < len(pack6_bytes) and len(rle_bytes) < len(raw_bytes):
        return pack_header(PKT_VIDEO_RLE, 0, width, height, len(rle_bytes)) + rle_bytes, "RLE"
    if len(pack6_bytes) < len(raw_bytes):
        return pack_header(PKT_VIDEO_PACK6, 0, width, height, len(pack6_bytes)) + pack6_bytes, "PACK6"
    return pack_header(PKT_VIDEO_RAW8, 0, width, height, len(raw_bytes)) + raw_bytes, "RAW8"


def encode_delta_or_full(
    curr_u8: np.ndarray,
    prev_u8: np.ndarray | None,
    width: int,
    height: int,
    tile_size: int = 16,
    force_keyframe: bool = False,
) -> Tuple[bytes, str]:
    """
    Encode frame using 16x16 dirty-tile delta compression when smaller than full-frame.
    Returns (packet_bytes, codec_name).
    """
    full_pkt, full_codec = encode_best_full_frame(curr_u8, width, height)
    if (
        force_keyframe
        or prev_u8 is None
        or prev_u8.shape != curr_u8.shape
        or (width % tile_size != 0)
        or (height % tile_size != 0)
    ):
        return full_pkt, full_codec

    tiles_x = width // tile_size
    tiles_y = height // tile_size

    # Fast dirty-tile mask in NumPy
    curr_blocks = curr_u8.reshape(tiles_y, tile_size, tiles_x, tile_size)
    prev_blocks = prev_u8.reshape(tiles_y, tile_size, tiles_x, tile_size)
    dirty_mask = np.any(curr_blocks != prev_blocks, axis=(1, 3))
    dirty_coords = np.argwhere(dirty_mask)
    dirty_count = len(dirty_coords)

    if dirty_count == 0:
        # No change: send zero-tile delta packet (14 bytes total!)
        return pack_header(PKT_VIDEO_DELTA, 0, 0, 0, 0), "DELTA(0)"

    # If >70% tiles dirty, skip delta encoding overhead and send best full frame
    total_tiles = tiles_x * tiles_y
    if dirty_count > int(total_tiles * 0.70):
        return full_pkt, full_codec

    # Pack dirty tiles using raw 256B or RLE per tile (bit 0 of flags = RLE)
    # Try RLE tiles for great desktop/UI/cartoon compression, fallback to raw if smaller
    tile_rle_buf = bytearray()
    tile_raw_buf = bytearray()
    max_raw_budget = len(full_pkt) - HEADER_SIZE

    use_raw_only = dirty_count * (4 + tile_size * tile_size) < max_raw_budget
    for ty, tx in dirty_coords:
        tile_idx = int(ty) * tiles_x + int(tx)
        tile = curr_blocks[ty, :, tx, :]
        t_raw = tile.tobytes()
        t_rle = encode_rle(tile)
        if len(t_rle) < len(t_raw):
            tile_rle_buf.extend(struct.pack("<HH", tile_idx, len(t_rle)))
            tile_rle_buf.extend(t_rle)
        else:
            tile_rle_buf.extend(struct.pack("<HH", tile_idx, len(t_raw) | 0x8000))
            tile_rle_buf.extend(t_raw)
        if use_raw_only:
            tile_raw_buf.extend(struct.pack("<HH", tile_idx, len(t_raw)))
            tile_raw_buf.extend(t_raw)

    if use_raw_only and len(tile_raw_buf) < len(tile_rle_buf):
        delta_payload = bytes(tile_raw_buf)
        delta_flags = 0x00  # Raw 256B tiles
    else:
        delta_payload = bytes(tile_rle_buf)
        delta_flags = 0x01  # Hybrid per-tile RLE (bit15=1 means raw tile)

    if HEADER_SIZE + len(delta_payload) < len(full_pkt):
        pkt = pack_header(PKT_VIDEO_DELTA, delta_flags, dirty_count, tile_size, len(delta_payload)) + delta_payload
        return pkt, f"DELTA({dirty_count})"

    return full_pkt, full_codec


def encode_half_res_frame_direct(half_u8: np.ndarray) -> Tuple[bytes, str]:
    """Encode a natively-dithered half-res (e.g. 160x120) frame with smallest of RLE or PACK6."""
    half = np.ascontiguousarray(half_u8, dtype=np.uint8)
    hw, hh = half.shape[1], half.shape[0]
    rle_bytes = encode_rle(half)
    pack6_bytes = pack_rgb222_6bit(half)
    if len(rle_bytes) < len(pack6_bytes):
        return pack_header(PKT_VIDEO_HALF_RLE, 0, hw, hh, len(rle_bytes)) + rle_bytes, "HALF_RLE"
    return pack_header(PKT_VIDEO_HALF_PACK6, 0, hw, hh, len(pack6_bytes)) + pack6_bytes, "HALF_PACK6"


def encode_half_res_frame(curr_u8: np.ndarray, width: int, height: int) -> Tuple[bytes, str]:
    """Downsample 2x2 to half resolution (e.g. 160x120) and send smallest of RLE or PACK6 (for Bluetooth)."""
    half = np.ascontiguousarray(curr_u8[::2, ::2], dtype=np.uint8)
    return encode_half_res_frame_direct(half)


def encode_half_res_delta(
    curr_u8: np.ndarray,
    prev_half_u8: np.ndarray | None,
    width: int,
    height: int,
    force_keyframe: bool = False,
    already_half: bool = False,
) -> Tuple[bytes, str, np.ndarray]:
    """Half-res (160x120) with smart dirty-frame skip / RLE / PACK6 for maximum BT smoothness."""
    half = np.ascontiguousarray(curr_u8 if already_half else curr_u8[::2, ::2], dtype=np.uint8)
    if not force_keyframe and prev_half_u8 is not None and prev_half_u8.shape == half.shape:
        if np.array_equal(half, prev_half_u8):
            return pack_header(PKT_VIDEO_DELTA, 0, 0, 0, 0), "BT_SKIP", half
    pkt, codec = encode_half_res_frame_direct(half)
    return pkt, codec, half


def encode_ima_adpcm(pcm_i16: np.ndarray) -> Tuple[bytes, int]:
    """
    Encode mono signed 16-bit PCM array into standard Intel/DVI 4-bit IMA-ADPCM.
    Returns (payload_bytes, sample_count).
    Payload format: [int16_le predictor, uint8 index, uint8 reserved] + packed nibbles (low nibble first).
    """
    samples = np.ascontiguousarray(pcm_i16, dtype=np.int16).ravel()
    n = samples.size
    if n == 0:
        return b"", 0

    predictor = int(samples[0])
    index = 0
    step_table = _IMA_STEP_TABLE
    index_table = _IMA_INDEX_TABLE

    out = bytearray(4 + ((n - 1 + 1) // 2))
    struct.pack_into("<hBB", out, 0, predictor, index, 0)

    out_idx = 4
    low_nibble = True
    byte_acc = 0

    # Fast Python loop over local references (735 samples takes ~0.2ms)
    s_list = samples.tolist()
    for i in range(1, n):
        sample = s_list[i]
        step = step_table[index]
        diff = sample - predictor
        if diff < 0:
            code = 8
            diff = -diff
        else:
            code = 0

        vpdiff = step >> 3
        if diff >= step:
            code |= 4
            diff -= step
            vpdiff += step
        step_h = step >> 1
        if diff >= step_h:
            code |= 2
            diff -= step_h
            vpdiff += step_h
        step_q = step >> 2
        if diff >= step_q:
            code |= 1
            vpdiff += step_q

        if code & 8:
            predictor -= vpdiff
        else:
            predictor += vpdiff

        if predictor > 32767:
            predictor = 32767
        elif predictor < -32768:
            predictor = -32768

        index += index_table[code]
        if index < 0:
            index = 0
        elif index > 88:
            index = 88

        if low_nibble:
            byte_acc = code & 0x0F
            low_nibble = False
        else:
            out[out_idx] = byte_acc | ((code & 0x0F) << 4)
            out_idx += 1
            low_nibble = True

    if not low_nibble:
        out[out_idx] = byte_acc

    return bytes(out), n


def pack_audio_pcm8_packet(pcm_u8: bytes, sample_rate: int) -> bytes:
    return pack_header(PKT_AUDIO_PCM8, 0, sample_rate, 0, len(pcm_u8)) + pcm_u8


def pack_audio_adpcm_packet(pcm_i16: np.ndarray, sample_rate: int) -> bytes:
    payload, count = encode_ima_adpcm(pcm_i16)
    return pack_header(PKT_AUDIO_ADPCM, 0, sample_rate, count, len(payload)) + payload


def decode_rgb222_to_rgb24(rgb222_bytes: bytes, width: int, height: int) -> np.ndarray:
    """Convert raw ESP32 RGB222 framebuffer bytes (packed 00BBGGRR) to RGB24 uint8 image."""
    arr = np.frombuffer(rgb222_bytes, dtype=np.uint8, count=width * height).reshape((height, width))
    r = (arr & 0x03) * 85
    g = ((arr >> 2) & 0x03) * 85
    b = ((arr >> 4) & 0x03) * 85
    return np.stack((r, g, b), axis=-1).astype(np.uint8)
