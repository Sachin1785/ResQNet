"""ResQNetMatcher: SigLIP image/text towers + a small consistency head.

    p(match | image, claim) = sigmoid(head([e_img, e_txt, e_img * e_txt, |e_img - e_txt|, cos]) / T)

* Frozen backbone by default (the v2 result in the notebook); `unfreeze_last_n` enables the
  partial-unfreezing experiment (R-2.4) with a separate, smaller backbone learning rate.
* `zero_shot=True` skips the head and uses SigLIP's own sigmoid image-text logit
  (logit_scale * cos + logit_bias). It needs no ResQNet checkpoint and is the in-repo baseline.
"""
import torch
import torch.nn.functional as F
from torch import nn

DEFAULT_BACKBONE = "google/siglip-base-patch16-224"


def as_tensor(out):
    """transformers >= 5 returns a ModelOutput from get_*_features; older versions a tensor."""
    import torch

    if isinstance(out, torch.Tensor):
        return out
    for name in ("image_embeds", "text_embeds", "pooler_output"):
        v = getattr(out, name, None)
        if v is not None:
            return v
    raise TypeError(f"unexpected feature output {type(out).__name__}")


class ResQNetMatcher(nn.Module):
    def __init__(self, backbone=DEFAULT_BACKBONE, hidden=512, dropout=0.2, unfreeze_last_n=0, zero_shot=False,
                 local_files_only=False):
        super().__init__()
        from transformers import AutoModel, AutoProcessor

        self.backbone_name = backbone
        self.siglip = AutoModel.from_pretrained(backbone, local_files_only=local_files_only)
        self.processor = AutoProcessor.from_pretrained(backbone, local_files_only=local_files_only)
        self.zero_shot = zero_shot
        dim = self.siglip.config.text_config.hidden_size
        self.head = nn.Sequential(
            nn.Linear(4 * dim + 1, hidden), nn.GELU(), nn.Dropout(dropout),
            nn.Linear(hidden, hidden // 2), nn.GELU(), nn.Dropout(dropout),
            nn.Linear(hidden // 2, 1),
        )
        self.freeze_backbone(unfreeze_last_n)

    def freeze_backbone(self, unfreeze_last_n=0):
        for p in self.siglip.parameters():
            p.requires_grad = False
        if unfreeze_last_n > 0:
            for tower in (self.siglip.vision_model.encoder.layers, self.siglip.text_model.encoder.layers):
                for layer in list(tower)[-unfreeze_last_n:]:
                    for p in layer.parameters():
                        p.requires_grad = True

    def backbone_params(self):
        return [p for p in self.siglip.parameters() if p.requires_grad]

    def encode(self, pixel_values, input_ids, attention_mask=None):
        img = as_tensor(self.siglip.get_image_features(pixel_values=pixel_values))
        txt = as_tensor(self.siglip.get_text_features(input_ids=input_ids, attention_mask=attention_mask))
        return img, txt

    def forward(self, pixel_values, input_ids, attention_mask=None):
        img, txt = self.encode(pixel_values, input_ids, attention_mask)
        img_n, txt_n = F.normalize(img, dim=-1), F.normalize(txt, dim=-1)
        cos = (img_n * txt_n).sum(-1, keepdim=True)
        if self.zero_shot:
            return (cos * self.siglip.logit_scale.exp() + self.siglip.logit_bias).squeeze(-1)
        feats = torch.cat([img_n, txt_n, img_n * txt_n, (img_n - txt_n).abs(), cos], dim=-1)
        return self.head(feats).squeeze(-1)

    def preprocess(self, images, claims):
        # SigLIP was trained with max_length padding; keep it for parity.
        return self.processor(text=claims, images=images, padding="max_length", truncation=True, return_tensors="pt")

    def save(self, path, extra=None):
        torch.save({"backbone": self.backbone_name, "head": self.head.state_dict(),
                    "unfrozen": {k: v for k, v in self.siglip.state_dict().items()
                                 if any(k.startswith(n) for n, p in self.siglip.named_parameters() if p.requires_grad)},
                    "extra": extra or {}}, path)

    @classmethod
    def load(cls, path, map_location="cpu", local_files_only=False):
        ckpt = torch.load(path, map_location=map_location, weights_only=False)
        model = cls(backbone=ckpt["backbone"], local_files_only=local_files_only)
        model.head.load_state_dict(ckpt["head"])
        if ckpt.get("unfrozen"):
            model.siglip.load_state_dict(ckpt["unfrozen"], strict=False)
        model.eval()
        return model, ckpt.get("extra", {})
