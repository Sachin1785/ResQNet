"""Synthetic screen recapture (moire) generator for IRD training data.

A photo of a screen = the scene shown on an RGB subpixel grid, re-sampled by a camera sensor
(Bayer CFA) at an arbitrary rotation and scale, then gamma, blur, perspective and JPEG.
The beat between the two grids is what produces moire. Pipeline:

  1. upsample the clean image and multiply by an RGB stripe subpixel mask (screen)
  2. random rotation / scale / perspective warp (camera pose)
  3. Bayer mosaic + naive demosaic (sensor)
  4. gamma + defocus blur + sensor noise
  5. JPEG re-encode (phone camera / messaging app)

Real recaptures are needed for the TEST set only (photos of 3-4 screen types, see ml/README.md);
training uses these synthetic ones. Split by SOURCE photo, never by augmented copy.
"""
import io

import numpy as np
from PIL import Image, ImageFilter


def _screen(img, rng, pitch):
    """Render the image on an RGB stripe subpixel grid with `pitch` px per pixel triplet."""
    w, h = img.size
    big = img.resize((w * pitch, h * pitch), Image.Resampling.NEAREST)
    arr = np.asarray(big, dtype=np.float32) / 255.0
    mask = np.zeros_like(arr)
    sub = max(1, pitch // 3)
    for c in range(3):
        for k in range(sub):
            mask[:, c * sub + k::pitch, c] = 1.0
    mask[::pitch, :, :] *= rng.uniform(0.2, 0.6)  # dark row gap between pixel rows
    lit = arr * mask * rng.uniform(1.6, 2.4)
    return Image.fromarray(np.clip(lit * 255, 0, 255).astype(np.uint8))


def _bayer(arr):
    """RGGB mosaic then 2x2 block demosaic: keeps sensor-grid aliasing."""
    h, w, _ = arr.shape
    h2, w2 = h - h % 2, w - w % 2
    a = arr[:h2, :w2]
    r, g1, g2, b = a[0::2, 0::2, 0], a[0::2, 1::2, 1], a[1::2, 0::2, 1], a[1::2, 1::2, 2]
    out = np.stack([r, (g1 + g2) / 2, b], axis=-1)
    return np.repeat(np.repeat(out, 2, axis=0), 2, axis=1)


def recapture(clean, rng=None, out_size=None):
    rng = rng or np.random.default_rng()
    clean = clean.convert("RGB")
    w, h = clean.size
    pitch = int(rng.integers(3, 7))
    screen = _screen(clean, rng, pitch)
    angle = float(rng.uniform(-8, 8))
    scale = float(rng.uniform(1.0 / pitch * 0.85, 1.0 / pitch * 1.25))
    sw, sh = screen.size
    shot = screen.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False)
    shot = shot.resize((max(8, int(sw * scale)), max(8, int(sh * scale))), Image.Resampling.BILINEAR)
    # perspective: small keystone
    k = rng.uniform(0, 0.06)
    tw, th = shot.size
    coeffs = _perspective_coeffs([(0, 0), (tw, 0), (tw, th), (0, th)],
                                 [(tw * k, 0), (tw * (1 - k), th * k), (tw, th), (0, th * (1 - k))])
    shot = shot.transform(shot.size, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BILINEAR)
    arr = np.asarray(shot, dtype=np.float32) / 255.0
    arr = _bayer(arr)
    arr = np.clip(arr, 0, 1) ** rng.uniform(0.8, 1.25)
    arr = arr + rng.normal(0, rng.uniform(0.005, 0.02), arr.shape)
    out = Image.fromarray(np.clip(arr * 255, 0, 255).astype(np.uint8))
    out = out.filter(ImageFilter.GaussianBlur(rng.uniform(0.0, 0.8)))
    out = out.resize(out_size or (w, h), Image.Resampling.BILINEAR)
    return jpeg(out, int(rng.integers(70, 95)))


def jpeg(img, quality):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def _perspective_coeffs(src, dst):
    m = []
    for (x, y), (u, v) in zip(dst, src, strict=False):
        m.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        m.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    a = np.array(m, dtype=np.float64)
    b = np.array(src, dtype=np.float64).reshape(8)
    return np.linalg.solve(a, b).tolist()


def procedural_scene(rng, size=(256, 256)):
    """Stand-in 'clean photo' for tests and smoke training: smooth gradients, blobs, edges, texture."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w, 3), np.float32)
    for c in range(3):
        img[..., c] = rng.uniform(0.2, 0.8) + 0.3 * np.sin(xx / rng.uniform(20, 80) + rng.uniform(0, 6)) * np.cos(
            yy / rng.uniform(20, 80))
    for _ in range(int(rng.integers(3, 8))):
        cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(10, 60)
        m = (xx - cx) ** 2 + (yy - cy) ** 2 < r**2
        img[m] = rng.uniform(0, 1, 3)
    img += rng.normal(0, 0.03, img.shape)  # camera noise
    out = Image.fromarray(np.clip(img * 255, 0, 255).astype(np.uint8))
    return jpeg(out.filter(ImageFilter.GaussianBlur(0.6)), int(rng.integers(80, 95)))
