"""
Next-Gen GPU Video DSP Engine (ModernGL GLSL + Vectorized NumPy Fallback)
==========================================================================
Upgrades over v1:
  1. True sRGB <-> Linear RGB conversions around Oklab perceptual space
  2. Fixed AMD FidelityFX-style Contrast-Adaptive Sharpening (CAS) with
     anti-ringing neighborhood clamping (fixes v1 inverted-sign blur bug)
  3. 6 Selectable Dither Modes:
       0: Oklab Bayer 8x8 + Temporal FRC (smooth 4096-perceived colors)
       1: Oklab IGN Blue Noise (Jimenez 2014, organic/filmic, zero crosshatch)
       2: Oklab Bayer 8x8 Spatial (static pattern -> max delta compression!)
       3: Bayer 4x4 Retro VGA (classic DOS/arcade texture)
       4: No Dither (Nearest RGB222 baseline / crisp UI & pixel art)
       5: Floyd-Steinberg Error Diffusion (maximum photographic still quality)
  4. Dynamic resolution resizing (320x240, 400x300, etc.) with leak-free cleanup
"""

from typing import Tuple
import numpy as np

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

// Accurate sRGB <-> Linear transfer functions
vec3 srgb_to_linear(vec3 c) {
    c = clamp(c, 0.0, 1.0);
    return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(vec3(0.04045), c));
}

vec3 linear_to_srgb(vec3 c) {
    c = clamp(c, 0.0, 1.0);
    return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(vec3(0.0031308), c));
}

// Bjorn Ottosson's Oklab (requires LINEAR sRGB input!)
vec3 linear_to_oklab(vec3 c) {
    float l = 0.4122214708 * c.r + 0.5363325363 * c.g + 0.0514459929 * c.b;
    float m = 0.2119034982 * c.r + 0.6806995451 * c.g + 0.1073969566 * c.b;
    float s = 0.0883024619 * c.r + 0.2817188376 * c.g + 0.6299787005 * c.b;

    float l_ = pow(max(l, 0.0), 1.0 / 3.0);
    float m_ = pow(max(m, 0.0), 1.0 / 3.0);
    float s_ = pow(max(s, 0.0), 1.0 / 3.0);

    return vec3(
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    );
}

vec3 oklab_to_linear(vec3 c) {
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

// Interleaved Gradient Noise (Jimenez 2014) - high-frequency blue-like dither
float ign(vec2 p) {
    vec3 magic = vec3(0.06711056, 0.00583715, 52.9829189);
    return fract(magic.z * fract(dot(p, magic.xy)));
}

void main() {
    vec2 texel = 1.0 / u_resolution;

    // 1. AMD FidelityFX-style Contrast-Adaptive Sharpening (CAS)
    //    Positive high-pass with local min/max anti-ringing clamp.
    vec3 c = texture(u_texture, v_texcoord).rgb;
    vec3 u = texture(u_texture, v_texcoord + vec2(0.0, -texel.y)).rgb;
    vec3 d = texture(u_texture, v_texcoord + vec2(0.0,  texel.y)).rgb;
    vec3 l = texture(u_texture, v_texcoord + vec2(-texel.x, 0.0)).rgb;
    vec3 r = texture(u_texture, v_texcoord + vec2( texel.x, 0.0)).rgb;

    vec3 mn = min(c, min(min(u, d), min(l, r)));
    vec3 mx = max(c, max(max(u, d), max(l, r)));
    vec3 amp = clamp(min(mn, 1.0 - mx) / max(mx, vec3(0.001)), 0.0, 1.0);
    amp = sqrt(amp);
    float peak = mix(-0.125, -0.22, clamp(u_sharpness * 0.5, 0.0, 1.0));
    vec3 w = amp * peak * clamp(u_sharpness, 0.0, 2.5);
    vec3 sharp_col = (c + (u + d + l + r) * w) / (1.0 + 4.0 * w);
    sharp_col = clamp(sharp_col, mn, mx);

    // 2. Color Grading (in sRGB for intuitive slider response)
    vec3 col = sharp_col + u_brightness;
    col = (col - 0.5) * u_contrast + 0.5;
    float luma = dot(col, vec3(0.2126, 0.7152, 0.0722));
    col = mix(vec3(luma), col, u_saturation);
    col = clamp(col, 0.0, 1.0);
    col = pow(col, vec3(1.0 / max(u_gamma, 0.01)));

    // 3. Perceptual Oklab Dithering in Linear Light
    vec2 px = floor(v_texcoord * u_resolution);
    float strength = u_dither_strength;
    vec3 dithered_srgb = col;

    if (u_dither_mode == 0) {
        // Oklab Bayer 8x8 + Temporal FRC (alternating phase across frames)
        int bx = int(mod(px.x, 8.0));
        int by = int(mod(px.y, 8.0));
        float bval = (float(bayer8x8[by * 8 + bx]) + 0.5) / 64.0 - 0.5;
        float t_offset = (float(u_frame_idx & 1) - 0.5) * 0.18;
        vec3 lin = srgb_to_linear(col);
        vec3 lab = linear_to_oklab(lin);
        float amp_l = 0.24 * strength;
        float amp_ab = 0.06 * strength;
        float d1 = bval + t_offset;
        float d2 = ((float(bayer8x8[((by + 3) & 7) * 8 + ((bx + 5) & 7)]) + 0.5) / 64.0 - 0.5);
        lab.x += d1 * amp_l;
        lab.y += d2 * amp_ab;
        lab.z -= d2 * amp_ab;
        dithered_srgb = linear_to_srgb(oklab_to_linear(lab));
    } else if (u_dither_mode == 1) {
        // Oklab Interleaved Gradient Noise (Blue-noise-like, zero Bayer grid!)
        float frame_shift = float(u_frame_idx % 64) * 5.588238;
        float n1 = ign(px + frame_shift) - 0.5;
        float n2 = ign(px + vec2(47.0, 17.0) + frame_shift) - 0.5;
        vec3 lin = srgb_to_linear(col);
        vec3 lab = linear_to_oklab(lin);
        lab.x += n1 * (0.26 * strength);
        lab.y += n2 * (0.06 * strength);
        lab.z -= n2 * (0.06 * strength);
        dithered_srgb = linear_to_srgb(oklab_to_linear(lab));
    } else if (u_dither_mode == 2) {
        // Static Oklab Bayer 8x8 (optimal for Delta-Tile compression!)
        int bx = int(mod(px.x, 8.0));
        int by = int(mod(px.y, 8.0));
        float bval = (float(bayer8x8[by * 8 + bx]) + 0.5) / 64.0 - 0.5;
        float bval2 = (float(bayer8x8[((by + 4) & 7) * 8 + ((bx + 4) & 7)]) + 0.5) / 64.0 - 0.5;
        vec3 lin = srgb_to_linear(col);
        vec3 lab = linear_to_oklab(lin);
        lab.x += bval * (0.25 * strength);
        lab.y += bval2 * (0.055 * strength);
        lab.z -= bval2 * (0.055 * strength);
        dithered_srgb = linear_to_srgb(oklab_to_linear(lab));
    } else if (u_dither_mode == 3) {
        // Bayer 4x4 Retro VGA
        int bx = int(mod(px.x, 4.0));
        int by = int(mod(px.y, 4.0));
        float bval = (float(bayer4x4[by * 4 + bx]) + 0.5) / 16.0 - 0.5;
        dithered_srgb = clamp(col + bval * (1.0 / 3.0) * strength, 0.0, 1.0);
    } else {
        // Mode 4: No Dither (Nearest RGB222 baseline)
        dithered_srgb = col;
    }

    // 4. Quantize to hardware 64-color RGB222: levels {0, 85, 170, 255}
    vec3 q_f = clamp(floor(dithered_srgb * 3.0 + 0.5), 0.0, 3.0);
    int r_q = int(q_f.r);
    int g_q = int(q_f.g);
    int b_q = int(q_f.b);

    // Hardware byte layout: 00BBGGRR
    int packed_val = (b_q << 4) | (g_q << 2) | r_q;
    out_packed_raw = vec4(float(packed_val) / 255.0, 0.0, 0.0, 1.0);

    vec3 preview_rgb = q_f / 3.0;
    if (u_crt_glow > 0) {
        float scan = (mod(px.y, 2.0) < 1.0) ? 0.90 : 1.0;
        preview_rgb *= scan;
    }
    out_preview_color = vec4(clamp(preview_rgb, 0.0, 1.0), 1.0);
}
"""

BAYER_8X8_NP = (np.array([
    [ 0, 32,  8, 40,  2, 34, 10, 42],
    [48, 16, 56, 24, 50, 18, 58, 26],
    [12, 44,  4, 36, 14, 46,  6, 38],
    [60, 28, 52, 20, 62, 30, 54, 22],
    [ 3, 35, 11, 43,  1, 33,  9, 41],
    [51, 19, 59, 27, 49, 17, 57, 25],
    [15, 47,  7, 39, 13, 45,  5, 37],
    [63, 31, 55, 23, 61, 29, 53, 21],
], dtype=np.float32) + 0.5) / 64.0 - 0.5

DITHER_MODES = [
    ("Oklab Bayer 8×8 + Temporal FRC (Best Motion)", 0),
    ("Oklab IGN Blue Noise (Filmic / Organic)", 1),
    ("Oklab Bayer 8×8 Static (Best Compression)", 2),
    ("Bayer 4×4 Retro VGA (Classic DOS)", 3),
    ("No Dither (Nearest RGB222 Baseline)", 4),
    ("Floyd-Steinberg Error Diffusion (Best Stills)", 5),
]


def _floyd_steinberg_rgb222(img_f: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Serpentine Floyd-Steinberg error diffusion to RGB222 (0..3)."""
    h, w, _ = img_f.shape
    buf = np.clip(img_f, 0.0, 1.0).copy()
    quant = np.empty((h, w, 3), dtype=np.uint8)
    for y in range(h):
        row = buf[y]
        left_to_right = (y & 1) == 0
        xs = range(w) if left_to_right else range(w - 1, -1, -1)
        dx = 1 if left_to_right else -1
        for x in xs:
            old = row[x]
            # Clamp before quantizing
            r0 = 0.0 if old[0] < 0.0 else (1.0 if old[0] > 1.0 else old[0])
            g0 = 0.0 if old[1] < 0.0 else (1.0 if old[1] > 1.0 else old[1])
            b0 = 0.0 if old[2] < 0.0 else (1.0 if old[2] > 1.0 else old[2])
            rq = int(r0 * 3.0 + 0.5)
            gq = int(g0 * 3.0 + 0.5)
            bq = int(b0 * 3.0 + 0.5)
            quant[y, x, 0] = rq
            quant[y, x, 1] = gq
            quant[y, x, 2] = bq
            er = (r0 - rq / 3.0) * 0.90  # Slight damping prevents runaway ringing
            eg = (g0 - gq / 3.0) * 0.90
            eb = (b0 - bq / 3.0) * 0.90
            nx = x + dx
            if 0 <= nx < w:
                row[nx, 0] += er * 0.4375
                row[nx, 1] += eg * 0.4375
                row[nx, 2] += eb * 0.4375
            if y + 1 < h:
                nrow = buf[y + 1]
                px = x - dx
                if 0 <= px < w:
                    nrow[px, 0] += er * 0.1875
                    nrow[px, 1] += eg * 0.1875
                    nrow[px, 2] += eb * 0.1875
                nrow[x, 0] += er * 0.3125
                nrow[x, 1] += eg * 0.3125
                nrow[x, 2] += eb * 0.3125
                if 0 <= nx < w:
                    nrow[nx, 0] += er * 0.0625
                    nrow[nx, 1] += eg * 0.0625
                    nrow[nx, 2] += eb * 0.0625

    packed = ((quant[:, :, 2] << 4) | (quant[:, :, 1] << 2) | quant[:, :, 0]).astype(np.uint8)
    preview = (quant * 85).astype(np.uint8)
    return packed, preview


class GPUDspEngine:
    def __init__(self, target_width: int = 320, target_height: int = 240):
        self.width = target_width
        self.height = target_height

        # Optimal default DSP parameters
        self.brightness = 0.0
        self.contrast = 1.06
        self.saturation = 1.12
        self.gamma = 1.0
        self.sharpness = 1.15
        self.dither_mode = 0
        self.dither_strength = 1.0
        self.crt_glow = 0
        self.frame_idx = 0

        self.use_gpu = False
        self.gpu_name = "NumPy CPU Fallback"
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

        self._init_gl()

    def _init_gl(self):
        try:
            import moderngl
            self.ctx = moderngl.create_context(standalone=True)
            self.gpu_name = self.ctx.info.get("GL_RENDERER", "OpenGL GPU")
            self.prog = self.ctx.program(
                vertex_shader=VERTEX_SHADER,
                fragment_shader=FRAGMENT_SHADER,
            )
            vertices = np.array([
                -1.0, -1.0, 0.0, 0.0,
                 1.0, -1.0, 1.0, 0.0,
                -1.0,  1.0, 0.0, 1.0,
                 1.0,  1.0, 1.0, 1.0,
            ], dtype="f4")
            self.vbo = self.ctx.buffer(vertices.tobytes())
            self.vao = self.ctx.vertex_array(
                self.prog,
                [(self.vbo, "2f 2f", "in_vert", "in_texcoord")],
            )
            self._alloc_targets(self.width, self.height)
            self.use_gpu = True
        except Exception:
            self.use_gpu = False

    def _alloc_targets(self, width: int, height: int):
        for obj in (self.fbo, self.preview_tex, self.packed_tex):
            if obj is not None:
                try:
                    obj.release()
                except Exception:
                    pass
        self.preview_tex = self.ctx.texture((width, height), 4, dtype="f1")
        self.packed_tex = self.ctx.texture((width, height), 4, dtype="f1")
        self.preview_tex.filter = (self.ctx.NEAREST, self.ctx.NEAREST)
        self.packed_tex.filter = (self.ctx.NEAREST, self.ctx.NEAREST)
        self.fbo = self.ctx.framebuffer(color_attachments=[self.preview_tex, self.packed_tex])

    def resize(self, width: int, height: int):
        if width == self.width and height == self.height:
            return
        self.width = int(width)
        self.height = int(height)
        if self.use_gpu and self.ctx is not None:
            self._alloc_targets(self.width, self.height)

    def set_dsp_params(
        self,
        brightness: float = 0.0,
        contrast: float = 1.06,
        saturation: float = 1.12,
        gamma: float = 1.0,
        sharpness: float = 1.15,
        dither_mode: int = 0,
        dither_strength: float = 1.0,
        crt_glow: int = 0,
    ):
        self.brightness = float(brightness)
        self.contrast = float(contrast)
        self.saturation = float(saturation)
        self.gamma = float(gamma)
        self.sharpness = float(sharpness)
        self.dither_mode = int(dither_mode)
        self.dither_strength = float(dither_strength)
        self.crt_glow = int(crt_glow)

    def process_frame(self, rgb_bytes: bytes, src_w: int, src_h: int) -> Tuple[np.ndarray, np.ndarray]:
        """
        Process an RGB24 frame into:
          - packed_u8: (height, width) uint8 array with RGB222 packed as 00BBGGRR
          - preview_rgb: (height, width, 3) uint8 preview image
        """
        self.frame_idx += 1
        if not rgb_bytes:
            return (
                np.zeros((self.height, self.width), dtype=np.uint8),
                np.zeros((self.height, self.width, 3), dtype=np.uint8),
            )

        # Mode 5: CPU Floyd-Steinberg error diffusion
        if self.dither_mode == 5:
            img = np.frombuffer(rgb_bytes, dtype=np.uint8).reshape((src_h, src_w, 3))
            if src_w != self.width or src_h != self.height:
                yi = np.linspace(0, src_h - 1, self.height, dtype=np.int32)
                xi = np.linspace(0, src_w - 1, self.width, dtype=np.int32)
                img = img[np.ix_(yi, xi)]
            img_f = img.astype(np.float32) / 255.0
            img_f = self._grade_numpy(img_f)
            return _floyd_steinberg_rgb222(img_f)

        # GPU path (modes 0..4)
        if self.use_gpu and self.ctx is not None:
            try:
                if self.in_tex is None or self.in_width != src_w or self.in_height != src_h:
                    if self.in_tex is not None:
                        self.in_tex.release()
                    self.in_tex = self.ctx.texture((src_w, src_h), 3, dtype="f1")
                    self.in_tex.filter = (self.ctx.LINEAR, self.ctx.LINEAR)
                    self.in_width = src_w
                    self.in_height = src_h

                self.in_tex.write(rgb_bytes)
                self.in_tex.use(location=0)

                self.prog["u_texture"].value = 0
                self.prog["u_resolution"].value = (float(self.width), float(self.height))
                self.prog["u_brightness"].value = self.brightness
                self.prog["u_contrast"].value = self.contrast
                self.prog["u_saturation"].value = self.saturation
                self.prog["u_gamma"].value = self.gamma
                self.prog["u_sharpness"].value = self.sharpness
                self.prog["u_dither_mode"].value = self.dither_mode
                self.prog["u_dither_strength"].value = self.dither_strength
                self.prog["u_frame_idx"].value = self.frame_idx
                self.prog["u_crt_glow"].value = self.crt_glow

                self.fbo.use()
                self.ctx.viewport = (0, 0, self.width, self.height)
                self.vao.render(self.ctx.TRIANGLE_STRIP)

                packed_rgba = self.fbo.read(components=4, attachment=1, dtype="f1")
                packed_u8 = np.frombuffer(packed_rgba, dtype=np.uint8).reshape(
                    (self.height, self.width, 4)
                )[:, :, 0].copy()

                preview_rgba = self.fbo.read(components=4, attachment=0, dtype="f1")
                preview_rgb = np.frombuffer(preview_rgba, dtype=np.uint8).reshape(
                    (self.height, self.width, 4)
                )[:, :, :3].copy()
                return packed_u8, preview_rgb
            except Exception:
                pass

        # Vectorized NumPy fallback
        img = np.frombuffer(rgb_bytes, dtype=np.uint8).reshape((src_h, src_w, 3))
        if src_w != self.width or src_h != self.height:
            yi = np.linspace(0, src_h - 1, self.height, dtype=np.int32)
            xi = np.linspace(0, src_w - 1, self.width, dtype=np.int32)
            img = img[np.ix_(yi, xi)]

        img_f = self._grade_numpy(img.astype(np.float32) / 255.0)
        if self.dither_mode == 4:
            quant = np.clip(np.floor(img_f * 3.0 + 0.5), 0, 3).astype(np.uint8)
        else:
            bayer_tile = np.tile(
                BAYER_8X8_NP, (self.height // 8 + 1, self.width // 8 + 1)
            )[:self.height, :self.width]
            thresh = bayer_tile[:, :, np.newaxis] * (1.0 / 3.0) * self.dither_strength
            quant = np.clip(np.floor((img_f + thresh) * 3.0 + 0.5), 0, 3).astype(np.uint8)

        packed_u8 = ((quant[:, :, 2] << 4) | (quant[:, :, 1] << 2) | quant[:, :, 0]).astype(np.uint8)
        preview_rgb = (quant * 85).astype(np.uint8)
        return packed_u8, preview_rgb

    def _grade_numpy(self, img_f: np.ndarray) -> np.ndarray:
        if self.brightness != 0.0:
            img_f = img_f + self.brightness
        if self.contrast != 1.0:
            img_f = (img_f - 0.5) * self.contrast + 0.5
        if self.saturation != 1.0:
            luma = np.dot(img_f, [0.2126, 0.7152, 0.0722])[:, :, np.newaxis]
            img_f = luma + (img_f - luma) * self.saturation
        img_f = np.clip(img_f, 0.0, 1.0)
        if self.gamma != 1.0:
            img_f = np.power(img_f, 1.0 / max(self.gamma, 0.01))
        return img_f

    def release(self):
        for obj in (self.in_tex, self.fbo, self.preview_tex, self.packed_tex, self.vao, self.vbo, self.prog, self.ctx):
            if obj is not None:
                try:
                    obj.release()
                except Exception:
                    pass
        self.in_tex = self.fbo = self.preview_tex = self.packed_tex = None
        self.vao = self.vbo = self.prog = self.ctx = None
        self.use_gpu = False
