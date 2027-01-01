"""
Builds a high-resolution (1600x1000) dark-theme annotated hardware overview diagram
for Olimex ESP32-SBC-FabGL Media Streamer v2.0 from the clean PCB card in the
companion Retro-Gamer repository.

Old callout dots and leader stubs are smoothly removed via iterative Laplace
inpainting before drawing crisp FabGL-Media-Streamer-specific callouts.
"""

import os
import sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_IMG = r"D:\01_Dosyalarim\Projeler\Diger\Retro-Gamer\docs\hardware\olimex-fabgl-connections.png"
OUT_IMG = os.path.join(REPO_ROOT, "assets", "olimex_fabgl_hardware.png")

# White card bbox inside the original 1360x870 Retro-Gamer diagram
CARD_X1, CARD_Y1, CARD_X2, CARD_Y2 = 375, 226, 986, 717


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "consola.ttf"]
    )
    for name in candidates:
        path = os.path.join(r"C:\Windows\Fonts", name)
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _load_mono(size: int) -> ImageFont.FreeTypeFont:
    for name in ("consolab.ttf", "consola.ttf", "cour.ttf"):
        path = os.path.join(r"C:\Windows\Fonts", name)
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def laplace_inpaint(arr: np.ndarray, mask: np.ndarray, iterations: int = 80) -> np.ndarray:
    """Smoothly fill masked pixels from surrounding valid boundary pixels."""
    out = arr.astype(np.float32).copy()
    valid = ~mask
    # Initialize masked pixels with local median color of 1-px dilated boundary
    for _ in range(iterations):
        # 4-neighbor average
        pad = np.pad(out, ((1, 1), (1, 1), (0, 0)), mode="edge")
        avg = 0.25 * (pad[:-2, 1:-1] + pad[2:, 1:-1] + pad[1:-1, :-2] + pad[1:-1, 2:])
        out[mask] = avg[mask]
    # Keep unmasked pixels untouched
    out[valid] = arr[valid].astype(np.float32)
    return np.clip(out, 0, 255).astype(np.uint8)


def extract_clean_board() -> Image.Image:
    full = np.array(Image.open(SRC_IMG).convert("RGB"))
    card = full[CARD_Y1:CARD_Y2, CARD_X1:CARD_X2].copy()
    ch, cw = card.shape[:2]

    # Build removal mask for old Retro-Gamer leader stubs & circular pin dots (card-local coords)
    mask = np.zeros((ch, cw), dtype=bool)
    yy, xx = np.ogrid[:ch, :cw]

    def mask_rect(x1, y1, x2, y2):
        # coords given in original 1360x870 image space
        lx1, ly1 = max(0, x1 - CARD_X1), max(0, y1 - CARD_Y1)
        lx2, ly2 = min(cw, x2 - CARD_X1), min(ch, y2 - CARD_Y1)
        mask[ly1:ly2, lx1:lx2] = True

    def mask_circle(cx, cy, r):
        lcx, lcy = cx - CARD_X1, cy - CARD_Y1
        mask[((xx - lcx) ** 2 + (yy - lcy) ** 2) <= r ** 2] = True

    # Mask ONLY the saturated old leader lines & bright dot rings (keeps metallic connectors crisp!)
    r_c, g_c, b_c = card[:, :, 0].astype(int), card[:, :, 1].astype(int), card[:, :, 2].astype(int)
    sat = np.maximum(np.maximum(r_c, g_c), b_c) - np.minimum(np.minimum(r_c, g_c), b_c)
    val = np.maximum(np.maximum(r_c, g_c), b_c)

    def mask_colored_rect(x1, y1, x2, y2, min_sat=55, min_val=100):
        lx1, ly1 = max(0, x1 - CARD_X1), max(0, y1 - CARD_Y1)
        lx2, ly2 = min(cw, x2 - CARD_X1), min(ch, y2 - CARD_Y1)
        sub_mask = (sat[ly1:ly2, lx1:lx2] >= min_sat) & (val[ly1:ly2, lx1:lx2] >= min_val)
        mask[ly1:ly2, lx1:lx2] |= sub_mask

    def mask_rect(x1, y1, x2, y2):
        lx1, ly1 = max(0, x1 - CARD_X1), max(0, y1 - CARD_Y1)
        lx2, ly2 = min(cw, x2 - CARD_X1), min(ch, y2 - CARD_Y1)
        mask[ly1:ly2, lx1:lx2] = True

    def mask_circle(cx, cy, r):
        lcx, lcy = cx - CARD_X1, cy - CARD_Y1
        mask[((xx - lcx) ** 2 + (yy - lcy) ** 2) <= r ** 2] = True

    # White margin strips (exact) + saturated line stubs inside connectors
    # 1. VGA top stub (covered by new cyan line anyway)
    mask_rect(520, 226, 531, 278)
    mask_colored_rect(519, 275, 532, 294, 40, 80)
    # 2. Audio top stub
    mask_rect(653, 226, 664, 292)
    mask_colored_rect(652, 290, 665, 310, 40, 80)
    # 3. PS/2 Keyboard top stub
    mask_rect(745, 226, 756, 292)
    mask_colored_rect(744, 290, 757, 310, 40, 80)
    # 4. PS/2 Mouse top stub + dot (unused)
    mask_rect(873, 226, 882, 286)
    mask_colored_rect(868, 280, 888, 308, 45, 90)
    mask_circle(877, 299, 10)
    # 5. ESP32 left stub
    mask_rect(375, 420, 495, 429)
    mask_colored_rect(492, 415, 514, 434, 45, 90)
    # 6. UEXT bottom stub + dot (unused)
    mask_rect(525, 650, 535, 717)
    mask_circle(530, 666, 11)
    # 7. MicroSD bottom stub + dot (unused)
    mask_rect(795, 622, 807, 717)
    mask_circle(801, 636, 12)
    mask_circle(801, 646, 10)
    # 8. USB-C right stub
    mask_rect(898, 629, 986, 638)
    mask_circle(886, 633, 10)

    # Also cleanly cover white ring pixels around unused mouse dot
    mask_circle(877, 281, 10)

    cleaned = laplace_inpaint(card, mask, iterations=90)

    # Apply rounded white card alpha mask for sleek drop shadow placement
    board_img = Image.fromarray(cleaned).convert("RGBA")
    alpha = Image.new("L", (cw, ch), 0)
    ad = ImageDraw.Draw(alpha)
    ad.rounded_rectangle([0, 0, cw - 1, ch - 1], radius=24, fill=255)
    board_img.putalpha(alpha)
    return board_img


def draw_rounded_card(draw: ImageDraw.ImageDraw, box, accent, bg=(12, 20, 36, 238)):
    x1, y1, x2, y2 = box
    draw.rounded_rectangle(box, radius=12, fill=bg, outline=accent, width=2)
    # Subtle top accent bar
    draw.rounded_rectangle([x1 + 12, y1 + 1, x2 - 12, y1 + 4], radius=2, fill=accent)


def draw_pin_dot(draw: ImageDraw.ImageDraw, x: int, y: int, color):
    draw.ellipse([x - 10, y - 10, x + 10, y + 10], fill=(8, 12, 22, 255))
    draw.ellipse([x - 8, y - 8, x + 8, y + 8], fill=(248, 250, 252, 255))
    draw.ellipse([x - 5, y - 5, x + 5, y + 5], fill=color)


def main():
    os.makedirs(os.path.dirname(OUT_IMG), exist_ok=True)
    W, H = 1600, 1000

    # Rich dark-cyber gradient canvas
    bg = np.zeros((H, W, 3), dtype=np.uint8)
    yy = np.linspace(0.0, 1.0, H)[:, None]
    xx = np.linspace(0.0, 1.0, W)[None, :]
    glow = np.exp(-(((xx - 0.50) / 0.38) ** 2 + ((yy - 0.52) / 0.36) ** 2))
    bg[:, :, 0] = np.clip(7 + 16 * glow, 0, 255)
    bg[:, :, 1] = np.clip(12 + 28 * glow, 0, 255)
    bg[:, :, 2] = np.clip(26 + 52 * glow, 0, 255)
    canvas = Image.fromarray(bg).convert("RGBA")

    # Subtle engineering dot grid
    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for gx in range(32, W, 32):
        for gy in range(32, H, 32):
            gd.point((gx, gy), fill=(56, 189, 248, 24))
    canvas = Image.alpha_composite(canvas, grid)

    draw = ImageDraw.Draw(canvas, "RGBA")

    # Fonts
    f_title = _load_font(38, bold=True)
    f_sub = _load_font(19, bold=False)
    f_badge = _load_mono(14)
    f_card_title = _load_font(19, bold=True)
    f_card_body = _load_font(15, bold=False)
    f_card_mono = _load_mono(14)

    # Header block
    title_txt = "Olimex ESP32-SBC-FabGL — Media Streamer v2.0 Hardware"
    tw = draw.textbbox((0, 0), title_txt, font=f_title)[2]
    draw.text(((W - tw) // 2, 26), title_txt, fill=(241, 245, 249, 255), font=f_title)

    sub_txt = "Dual-Core 240 MHz ESP32-WROVER-E  ·  4 MB Flash  ·  8 MB PSRAM  ·  2.4 GHz Wi-Fi ONLY + Bluetooth Classic SPP"
    sw = draw.textbbox((0, 0), sub_txt, font=f_sub)[2]
    draw.text(((W - sw) // 2, 76), sub_txt, fill=(56, 189, 248, 255), font=f_sub)

    # Divider line
    draw.line([(90, 114), (W - 90, 114)], fill=(30, 58, 108, 220), width=2)

    # Place cleaned & scaled PCB card in center
    board = extract_clean_board()
    bw, bh = int(board.width * 1.07), int(board.height * 1.07)
    board_scaled = board.resize((bw, bh), Image.Resampling.LANCZOS)
    bx = (W - bw) // 2
    by = 290

    # Soft cyan-blue outer drop shadow under the board card
    shadow = Image.new("RGBA", (bw + 48, bh + 48), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([24, 24, bw + 24, bh + 24], radius=26, fill=(0, 0, 0, 165))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    canvas.alpha_composite(shadow, (bx - 24, by - 18))
    canvas.alpha_composite(board_scaled, (bx, by))

    draw = ImageDraw.Draw(canvas, "RGBA")

    def board_pt(orig_x: int, orig_y: int):
        sx = (orig_x - CARD_X1) * (bw / (CARD_X2 - CARD_X1))
        sy = (orig_y - CARD_Y1) * (bh / (CARD_Y2 - CARD_Y1))
        return (int(bx + sx), int(by + sy))

    # Color accents
    c_cyan = (56, 189, 248, 255)
    c_green = (52, 211, 153, 255)
    c_amber = (251, 191, 36, 255)
    c_rose = (251, 113, 133, 255)
    c_purple = (167, 139, 250, 255)
    c_sky = (96, 165, 250, 255)

    # Top row cards (3 crisp feature cards aligned above the board)
    cards = [
        {
            "box": (46, 138, 520, 242),
            "color": c_cyan,
            "title": "VGA Output (DB15 Resistor DAC)",
            "line1": "320×240@60Hz · 64-Color RGB222 · TV-Safe VESA",
            "line2": "R:21,22  G:18,19  B:4,5  HS:23  VS:15",
            "anchor": (283, 242),
            "pin": board_pt(525, 286),
            "route": "top_elbow",
        },
        {
            "box": (556, 138, 1044, 242),
            "color": c_green,
            "title": "3.5 mm Audio Out & Onboard Buzzer",
            "line1": "GPIO 25 8-bit DAC · 40 MHz Timer 3 · IMA-ADPCM",
            "line2": "Clean Headphone Out  +  Toggleable Buzzer Boost",
            "anchor": (800, 242),
            "pin": board_pt(658, 300),
            "route": "top_elbow",
        },
        {
            "box": (1080, 138, 1554, 242),
            "color": c_amber,
            "title": "PS/2 Keyboard (Direct On-Board UI)",
            "line1": "On-screen Wi-Fi setup & wireless mode switching",
            "line2": "[F2] Wi-Fi Setup   ·   [F3] Wi-Fi ↔ Bluetooth",
            "anchor": (1317, 242),
            "pin": board_pt(750, 300),
            "route": "top_elbow",
        },
        # Left side hero card: Wireless (Wi-Fi 2.4 GHz ONLY + Bluetooth Classic SPP)
        {
            "box": (42, 368, 432, 560),
            "color": c_rose,
            "title": "ESP32-WROVER-E Dual Wireless",
            "line1": "• Wi-Fi 2.4 GHz ONLY (802.11 b/g/n HT40)",
            "line2": "  TCP:5555 Video | UDP:5557 Audio | :5556",
            "line3": "• Bluetooth Classic SPP (FabGL-Streamer)",
            "line4": "  1.04 Mbps Zero-Drop · No Router Needed",
            "warn": "IMPORTANT: 5 GHz Wi-Fi is NOT supported",
            "anchor": (432, 464),
            "pin": board_pt(505, 424),
            "route": "left_elbow",
        },
        # Right side card: USB-C
        {
            "box": (1168, 415, 1558, 560),
            "color": c_purple,
            "title": "USB-C (Power, Flash & Control)",
            "line1": "5V Power + CH340X USB-UART (115200 / 921600)",
            "line2": "• 1-Click esptool Prebuilt Flash (~21s)",
            "line3": "• WiFi Cfg · Mode Select · USB SNAP",
            "anchor": (1168, 505),
            "pin": board_pt(886, 633),
            "route": "right_elbow",
        },
        # Bottom center-wide card: Memory & DMA architecture
        {
            "box": (180, 860, 1420, 956),
            "color": c_sky,
            "title": "Real-Time Memory & Dual-Core DMA Architecture",
            "line1": "4 MB Flash (50.7% used, unified Wi-Fi + BT)  ·  8 MB QSPI PSRAM (120 KB backbuffer, 160 KB RX, 128 KB BT ring)",
            "line2": "Internal SRAM: 32 KB Audio Ring (Wi-Fi) · 4 KB Audio Ring (BT) · Zero-IRAM StreamVGAController (Core 0 Net / Core 1 Audio+VGA)",
            "anchor": (800, 860),
            "pin": board_pt(505, 495),
            "route": "bottom_elbow",
        },
    ]

    # Draw connector lines FIRST (underneath cards & dots)
    for c in cards:
        col = c["color"]
        ax, ay = c["anchor"]
        px, py = c["pin"]
        route = c["route"]
        if route == "top_elbow":
            mid_y = ay + 24
            draw.line([(ax, ay), (ax, mid_y), (px, mid_y), (px, py)], fill=col, width=3, joint="curve")
        elif route == "left_elbow":
            mid_x = bx - 22
            draw.line([(ax, ay), (mid_x, ay), (mid_x, py), (px, py)], fill=col, width=3, joint="curve")
        elif route == "right_elbow":
            mid_x = bx + bw + 22
            draw.line([(ax, ay), (mid_x, ay), (mid_x, py), (px, py)], fill=col, width=3, joint="curve")
        elif route == "bottom_elbow":
            mid_x = bx - 36
            draw.line([(ax, ay), (ax, by + bh + 20), (mid_x, by + bh + 20), (mid_x, py), (px, py)], fill=col, width=3, joint="curve")

    # Draw cards and text
    for c in cards:
        x1, y1, x2, y2 = c["box"]
        draw_rounded_card(draw, c["box"], c["color"])
        draw.text((x1 + 18, y1 + 14), c["title"], fill=c["color"], font=f_card_title)
        draw.text((x1 + 18, y1 + 44), c["line1"], fill=(226, 232, 240, 255), font=f_card_body)
        if "line3" in c:
            draw.text((x1 + 18, y1 + 69), c["line2"], fill=(148, 163, 184, 255), font=f_card_mono)
            draw.text((x1 + 18, y1 + 96), c["line3"], fill=(226, 232, 240, 255), font=f_card_body)
            if "line4" in c:
                draw.text((x1 + 18, y1 + 121), c["line4"], fill=(148, 163, 184, 255), font=f_card_mono)
            if "warn" in c:
                draw.rounded_rectangle([x1 + 16, y1 + 150, x2 - 16, y1 + 178], radius=6, fill=(120, 26, 38, 220), outline=(251, 113, 133, 200), width=1)
                draw.text((x1 + 26, y1 + 156), c["warn"], fill=(254, 205, 211, 255), font=f_badge)
        else:
            draw.text((x1 + 18, y1 + 70), c["line2"], fill=(167, 243, 208, 255) if c["color"] == c_green else (186, 230, 253, 255), font=f_card_mono)

    # Draw component anchor dots on top
    for c in cards:
        px, py = c["pin"]
        draw_pin_dot(draw, px, py, c["color"])

    # Footer badge
    foot = "FabGL-Media-Streamer v2.0  ·  github.com/UfkuAcik/FabGL-Media-Streamer  ·  Hardware Rev B (compatible with Rev A)"
    fw = draw.textbbox((0, 0), foot, font=f_badge)[2]
    draw.text(((W - fw) // 2, 972), foot, fill=(100, 116, 139, 255), font=f_badge)

    canvas.convert("RGB").save(OUT_IMG, quality=95, optimize=True)
    print(f"Saved {OUT_IMG} ({W}x{H})")


if __name__ == "__main__":
    main()
