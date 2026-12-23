"""IRD runtime loaded by backend/ai/ird.py when IRD_CKPT_PATH is set.

Supports the SVM baseline (.joblib, numpy/sklearn only) and the CNN (.pt, needs torch).
score(path) -> probability the photo is a recapture of a screen.
"""
import os

from PIL import Image


class IRDRuntime:
    def __init__(self, kind, model):
        self.kind = kind
        self.model = model

    @classmethod
    def load(cls, path):
        if path.endswith(".joblib"):
            import joblib

            bundle = joblib.load(path)
            return cls("svm-fft", bundle["model"])
        import torch

        from ml.ird.model import IRDNet

        ckpt = torch.load(path, map_location="cpu", weights_only=False)
        net = IRDNet(pretrained=False)
        net.load_state_dict(ckpt["state_dict"])
        net.eval()
        return cls("cnn-fft", net)

    def score(self, image_path):
        with Image.open(image_path) as img:
            img = img.convert("RGB")
            if self.kind == "svm-fft":
                from ml.ird.features import spectrum_features

                return float(self.model.predict_proba([spectrum_features(img)])[0, 1])
            from ml.ird.model import predict

            return predict(self.model, img)

    @property
    def version(self):
        return f"{self.kind}@{os.getpid()}"
