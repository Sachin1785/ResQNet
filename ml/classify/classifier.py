"""Disaster type classification and severity ranking (plan R-2.8).

Step 1  zero-shot: SigLIP image embedding vs text prompts per class (no training).
Step 2  linear probe: logistic regression on frozen SigLIP image embeddings (labelled set).
Severity: CORAL ordinal head over [image embedding, text features, report_count]; output is a
SUGGESTION shown to the dispatcher with an Accept button, never an automatic override.

The encoder is injected (`embed_image(img) -> np.ndarray`, `embed_text(str) -> np.ndarray`) so the
logic is testable without downloading SigLIP; `siglip_encoders()` builds the real ones.
"""
import numpy as np

CLASSES = ["fire", "flood", "collapse", "accident", "medical", "other"]
PROMPTS = {
    "fire": ["a photo of a building on fire", "a photo of flames and thick smoke"],
    "flood": ["a photo of a flooded street", "a photo of people wading through flood water"],
    "collapse": ["a photo of a collapsed building", "a photo of rubble after a building collapse"],
    "accident": ["a photo of a road accident", "a photo of a crashed car"],
    "medical": ["a photo of an injured person on the ground", "a photo of paramedics treating a patient"],
    "other": ["a photo of a normal street scene", "a photo of an everyday indoor scene"],
}
SEVERITIES = ["low", "medium", "high", "critical"]
SEVERITY_KEYWORDS = {
    "critical": ["trapped", "unconscious", "not breathing", "many injured", "collapsed", "explosion", "spreading fast"],
    "high": ["injured", "bleeding", "fire", "smoke", "flooding", "stuck"],
    "low": ["minor", "small", "no one hurt", "under control"],
}


def _norm(v):
    v = np.asarray(v, dtype=np.float32)
    return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-8)


class ZeroShotClassifier:
    def __init__(self, embed_text, temperature=0.01):
        self.temperature = temperature
        self.class_emb = np.stack([_norm(np.mean([_norm(embed_text(p)) for p in PROMPTS[c]], axis=0)) for c in CLASSES])

    def predict_proba(self, image_emb):
        sims = _norm(image_emb) @ self.class_emb.T / self.temperature
        e = np.exp(sims - sims.max(axis=-1, keepdims=True))
        return e / e.sum(axis=-1, keepdims=True)

    def predict(self, image_emb):
        return CLASSES[int(np.argmax(self.predict_proba(image_emb)))]


class LinearProbe:
    def __init__(self, C=1.0):
        from sklearn.linear_model import LogisticRegression

        self.clf = LogisticRegression(C=C, max_iter=2000, class_weight="balanced")

    def fit(self, X, y):
        self.clf.fit(_norm(X), y)
        return self

    def predict(self, X):
        return self.clf.predict(_norm(X))


def text_severity_features(text, report_count=1, victims=0):
    t = (text or "").lower()
    feats = [float(any(k in t for k in SEVERITY_KEYWORDS[level])) for level in ("critical", "high", "low")]
    return np.array(feats + [np.log1p(report_count), np.log1p(victims)], dtype=np.float32)


def coral_targets(levels, k=len(SEVERITIES)):
    """Ordinal level i -> k-1 binary targets [level > 0, level > 1, ...] (CORAL)."""
    levels = np.asarray(levels)
    return (levels[:, None] > np.arange(k - 1)[None, :]).astype(np.float32)


class CoralSeverity:
    """Rank-consistent ordinal logistic regression: one shared weight vector, k-1 ordered biases."""

    def __init__(self, k=len(SEVERITIES), lr=0.1, epochs=500, l2=1e-3):
        self.k, self.lr, self.epochs, self.l2 = k, lr, epochs, l2

    def fit(self, X, levels):
        X = np.asarray(X, dtype=np.float32)
        T = coral_targets(levels, self.k)
        self.mu, self.sd = X.mean(0), X.std(0) + 1e-6
        Z = (X - self.mu) / self.sd
        self.w = np.zeros(Z.shape[1], np.float32)
        self.b = np.linspace(1, -1, self.k - 1).astype(np.float32)
        for _ in range(self.epochs):
            logits = Z @ self.w[:, None] + self.b[None, :]
            p = 1 / (1 + np.exp(-logits))
            g = p - T
            self.w -= self.lr * ((Z.T @ g.sum(1)) / len(Z) + self.l2 * self.w)
            self.b -= self.lr * g.mean(0)
            self.b = np.sort(self.b)[::-1]  # keep thresholds ordered (rank consistency)
        return self

    def predict_level(self, X):
        Z = (np.asarray(X, dtype=np.float32) - self.mu) / self.sd
        p = 1 / (1 + np.exp(-(Z @ self.w[:, None] + self.b[None, :])))
        return (p > 0.5).sum(1)

    def suggest(self, X):
        return [SEVERITIES[i] for i in self.predict_level(X)]


def macro_f1(y_true, y_pred):
    from sklearn.metrics import f1_score

    return float(f1_score(y_true, y_pred, average="macro"))


def siglip_encoders(backbone="google/siglip-base-patch16-224"):
    import torch
    from transformers import AutoModel, AutoProcessor

    from ml.matcher.model import as_tensor

    model = AutoModel.from_pretrained(backbone).eval()
    proc = AutoProcessor.from_pretrained(backbone)

    @torch.no_grad()
    def embed_image(img):
        return as_tensor(model.get_image_features(**proc(images=[img.convert("RGB")], return_tensors="pt")))[0].numpy()

    @torch.no_grad()
    def embed_text(text):
        tok = proc(text=[text], padding="max_length", return_tensors="pt")
        return as_tensor(model.get_text_features(input_ids=tok["input_ids"]))[0].numpy()

    return embed_image, embed_text
