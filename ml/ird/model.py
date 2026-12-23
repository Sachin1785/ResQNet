"""IRD main model: MobileNetV3-Small on full-resolution patches + an FFT-magnitude branch.

Moire is destroyed by downscaling, so the network sees random 224x224 *crops* at native
resolution (several per image at test time, averaged), never a resized whole image.

    uv run --extra torch python -m ml.ird.model --clean-dir data/ird/clean --epochs 10 --out ml/ird/checkpoints/cnn.pt
"""
import argparse
import os

import numpy as np
import torch
from PIL import Image
from torch import nn

from ml.ird.synth import recapture

PATCH = 224


def fft_mag(x):
    """x: [B, 3, H, W] in [0,1] -> log |FFT| of the luminance high-pass, [B, 1, H, W]."""
    y = 0.299 * x[:, 0] + 0.587 * x[:, 1] + 0.114 * x[:, 2]
    y = y - torch.nn.functional.avg_pool2d(y.unsqueeze(1), 3, 1, 1).squeeze(1)
    mag = torch.fft.fftshift(torch.fft.fft2(y).abs(), dim=(-2, -1))
    return torch.log1p(mag).unsqueeze(1)


class IRDNet(nn.Module):
    def __init__(self, pretrained=True):
        super().__init__()
        from torchvision.models import MobileNet_V3_Small_Weights, mobilenet_v3_small

        backbone = mobilenet_v3_small(weights=MobileNet_V3_Small_Weights.DEFAULT if pretrained else None)
        self.rgb = backbone.features
        self.fft = nn.Sequential(
            nn.Conv2d(1, 16, 5, stride=2, padding=2), nn.ReLU(), nn.MaxPool2d(2),
            nn.Conv2d(16, 32, 3, stride=2, padding=1), nn.ReLU(), nn.AdaptiveAvgPool2d(1),
        )
        self.head = nn.Sequential(nn.Linear(576 + 32, 128), nn.ReLU(), nn.Dropout(0.2), nn.Linear(128, 1))

    def forward(self, x):
        a = torch.nn.functional.adaptive_avg_pool2d(self.rgb(x), 1).flatten(1)
        b = self.fft(fft_mag(x)).flatten(1)
        return self.head(torch.cat([a, b], dim=1)).squeeze(-1)


def random_patch(img, rng):
    w, h = img.size
    if w < PATCH or h < PATCH:
        img = img.resize((max(w, PATCH), max(h, PATCH)), Image.Resampling.BILINEAR)
        w, h = img.size
    x, y = int(rng.integers(0, w - PATCH + 1)), int(rng.integers(0, h - PATCH + 1))
    return img.crop((x, y, x + PATCH, y + PATCH))


def to_tensor(img):
    return torch.from_numpy(np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0).permute(2, 0, 1)


@torch.no_grad()
def predict(model, img, n_patches=5, seed=0):
    rng = np.random.default_rng(seed)
    batch = torch.stack([to_tensor(random_patch(img, rng)) for _ in range(n_patches)])
    return float(torch.sigmoid(model(batch)).mean())


def main():
    import glob

    ap = argparse.ArgumentParser()
    ap.add_argument("--clean-dir", required=True)
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--out", default="ml/ird/checkpoints/cnn.pt")
    a = ap.parse_args()
    rng = np.random.default_rng(42)
    paths = sorted(glob.glob(os.path.join(a.clean_dir, "*")))
    imgs = [Image.open(p).convert("RGB") for p in paths]
    model = IRDNet()
    opt = torch.optim.AdamW(model.parameters(), lr=3e-4)
    loss_fn = nn.BCEWithLogitsLoss()
    for epoch in range(a.epochs):
        rng.shuffle(imgs)
        for i in range(0, len(imgs), 16):
            chunk = imgs[i:i + 16]
            xs = [to_tensor(random_patch(im, rng)) for im in chunk] + [to_tensor(random_patch(recapture(im, rng), rng)) for im in chunk]
            ys = torch.tensor([0.0] * len(chunk) + [1.0] * len(chunk))
            opt.zero_grad()
            loss = loss_fn(model(torch.stack(xs)), ys)
            loss.backward()
            opt.step()
        print(f"epoch {epoch + 1} loss {float(loss):.4f}")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    torch.save({"state_dict": model.state_dict(), "kind": "cnn-fft"}, a.out)


if __name__ == "__main__":
    main()
