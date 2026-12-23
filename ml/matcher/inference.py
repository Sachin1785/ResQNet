"""Runtime used by the backend (backend/ai/matcher.py).

    MATCHER_CKPT_PATH=/path/to/matcher_v2.pt                  trained ResQNetMatcher checkpoint
    MATCHER_CKPT_PATH=zero-shot:google/siglip-base-patch16-224  SigLIP's own sigmoid logit (baseline)

Text embeddings of template claims are cached (they repeat for every report of a type).
"""
import os
import time

import torch
from PIL import Image

from ml.matcher.model import ResQNetMatcher, as_tensor


class MatcherRuntime:
    def __init__(self, model, temperature=1.0, version="unknown"):
        self.model = model.eval()
        self.temperature = float(temperature)
        self.version = version
        self._text_cache = {}  # claim -> text features (template claims repeat for every report)
        torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))

    @classmethod
    def load(cls, ckpt, temperature=1.0):
        if ckpt.startswith("zero-shot:"):
            name = ckpt.split(":", 1)[1]
            return cls(ResQNetMatcher(backbone=name, zero_shot=True), temperature, version=f"zero-shot/{name}")
        model, extra = ResQNetMatcher.load(ckpt)
        return cls(model, temperature, version=extra.get("version", os.path.basename(ckpt)))

    def _text(self, claim):
        if claim not in self._text_cache:
            if len(self._text_cache) >= 512:
                self._text_cache.pop(next(iter(self._text_cache)))
            tok = self.model.processor(text=[claim], padding="max_length", truncation=True, return_tensors="pt")
            with torch.no_grad():
                self._text_cache[claim] = as_tensor(self.model.siglip.get_text_features(input_ids=tok["input_ids"]))
        return self._text_cache[claim]

    @torch.no_grad()
    def score(self, image_path, claims):
        with Image.open(image_path) as img:
            pixel = self.model.processor(images=[img.convert("RGB")], return_tensors="pt")["pixel_values"]
        img_f = torch.nn.functional.normalize(as_tensor(self.model.siglip.get_image_features(pixel_values=pixel)), dim=-1)
        probs = []
        for c in claims:
            txt_f = torch.nn.functional.normalize(self._text(c), dim=-1)
            cos = (img_f * txt_f).sum(-1, keepdim=True)
            if self.model.zero_shot:
                logit = cos * self.model.siglip.logit_scale.exp() + self.model.siglip.logit_bias
            else:
                feats = torch.cat([img_f, txt_f, img_f * txt_f, (img_f - txt_f).abs(), cos], dim=-1)
                logit = self.model.head(feats)
            probs.append(float(torch.sigmoid(logit / self.temperature).item()))
        return probs

    def benchmark(self, image_path, claims, n=20):
        """p50/p95 latency in ms for one image + claims (R-2.5 'p95 < 1 s on the demo machine')."""
        self.score(image_path, claims)  # warm-up
        times = []
        for _ in range(n):
            t0 = time.perf_counter()
            self.score(image_path, claims)
            times.append((time.perf_counter() - t0) * 1000)
        times.sort()
        return {"p50_ms": round(times[len(times) // 2], 1), "p95_ms": round(times[int(len(times) * 0.95) - 1], 1), "n": n}


def export_onnx(ckpt, out_path, quantize=True):
    """Export the image+text towers and head to ONNX, optionally with dynamic INT8 quantisation."""
    rt = MatcherRuntime.load(ckpt)
    m = rt.model
    dummy = m.processor(text=["a photo of a fire"], images=[Image.new("RGB", (224, 224))], padding="max_length",
                        return_tensors="pt")
    torch.onnx.export(m, (dummy["pixel_values"], dummy["input_ids"]), out_path,
                      input_names=["pixel_values", "input_ids"], output_names=["logit"],
                      dynamic_axes={"pixel_values": {0: "batch"}, "input_ids": {0: "batch"}, "logit": {0: "batch"}},
                      opset_version=17)
    if quantize:
        from onnxruntime.quantization import QuantType, quantize_dynamic

        q = out_path.replace(".onnx", ".int8.onnx")
        quantize_dynamic(out_path, q, weight_type=QuantType.QInt8)
        return q
    return out_path
