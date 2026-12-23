"""Handcrafted frequency features for the IRD baseline (FFT of high-pass residual).

Moire shows up as sharp, isolated peaks in the mid/high-frequency band of the spectrum of the
luminance residual. Features (per full-resolution centre crop, NOT a downscaled image, because
resizing destroys the moire):

  * energy ratios in 6 radial frequency bands
  * peakiness: max / median magnitude in mid and high bands
  * number of strong isolated peaks
  * spectral flatness of the high band
  * colour-channel residual correlation (demosaic artefacts)
"""
import itertools

import numpy as np
from PIL import Image

CROP = 256
N_BANDS = 6


def _luma(img):
    a = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2], a


def center_crop(arr, size=CROP):
    h, w = arr.shape[:2]
    s = min(size, h, w)
    y, x = (h - s) // 2, (w - s) // 2
    return arr[y:y + s, x:x + s]


def highpass(x):
    """Residual after a 3x3 box blur."""
    p = np.pad(x, 1, mode="reflect")
    blur = sum(p[i:i + x.shape[0], j:j + x.shape[1]] for i in range(3) for j in range(3)) / 9.0
    return x - blur


def spectrum_features(img):
    if isinstance(img, str):
        img = Image.open(img)
    y, rgb = _luma(img)
    y = center_crop(y)
    r = highpass(y)
    win = np.outer(np.hanning(r.shape[0]), np.hanning(r.shape[1]))
    mag = np.abs(np.fft.fftshift(np.fft.fft2(r * win)))
    h, w = mag.shape
    yy, xx = np.mgrid[0:h, 0:w]
    rad = np.sqrt((yy - h / 2) ** 2 + (xx - w / 2) ** 2) / (min(h, w) / 2)
    total = mag.sum() + 1e-8
    feats = []
    edges = np.linspace(0.05, 1.0, N_BANDS + 1)
    for lo, hi in itertools.pairwise(edges):
        feats.append(mag[(rad >= lo) & (rad < hi)].sum() / total)
    for lo, hi in ((0.2, 0.6), (0.6, 1.0)):
        band = mag[(rad >= lo) & (rad < hi)]
        feats.append(np.log1p(band.max() / (np.median(band) + 1e-8)))
    mid = mag[(rad >= 0.15) & (rad < 1.0)]
    thresh = np.median(mid) * 12
    feats.append(np.log1p(np.sum(mid > thresh)))
    high = mag[(rad >= 0.6) & (rad < 1.0)] + 1e-8
    feats.append(np.exp(np.mean(np.log(high))) / np.mean(high))
    rgb_c = center_crop(rgb)
    res = [highpass(rgb_c[..., c]).ravel() for c in range(3)]
    feats.append(float(np.corrcoef(res[0], res[2])[0, 1]) if np.std(res[0]) > 0 and np.std(res[2]) > 0 else 0.0)
    return np.array(feats, dtype=np.float32)


FEATURE_NAMES = [f"band{i}" for i in range(N_BANDS)] + ["peak_mid", "peak_high", "n_peaks", "flatness_high", "rb_corr"]
