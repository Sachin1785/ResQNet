"""Train ResQNetMatcher from a YAML config (frozen v2 by default; partial unfreeze via config).

    uv run --extra torch python -m ml.matcher.train --config ml/matcher/configs/v2.yaml

Data: a JSONL of records {image_id, image_path, disaster_type, claims[]} (see data.py), e.g. the
DisasterVQA-derived file the notebook builds. The split is fixed by ml/splits/*.csv when present
(reproducibility); otherwise created with seed 42 and exported there.

Early stopping on validation AUPRC (not F1). Writes the checkpoint, val/test logits (.npz for
calibrate.py) and a metrics JSON next to it.
"""
import argparse
import json
import os
import random

import numpy as np
import torch
import yaml
from PIL import Image

from ml.matcher import data as D
from ml.matcher.calibrate import auprc, sigmoid
from ml.matcher.model import ResQNetMatcher


class PairDataset(torch.utils.data.Dataset):
    def __init__(self, pairs):
        self.pairs = pairs

    def __len__(self):
        return len(self.pairs)

    def __getitem__(self, i):
        p = self.pairs[i]
        with Image.open(p["image_path"]) as img:
            return img.convert("RGB"), p["claim"], float(p["label"])


def collate(model):
    def fn(batch):
        imgs, claims, labels = zip(*batch, strict=False)
        enc = model.preprocess(list(imgs), list(claims))
        return enc["pixel_values"], enc["input_ids"], torch.tensor(labels)

    return fn


@torch.no_grad()
def predict(model, loader, device):
    model.eval()
    out, ys = [], []
    for pix, ids, y in loader:
        out.append(model(pix.to(device), ids.to(device)).cpu())
        ys.append(y)
    model.train()
    return torch.cat(out).numpy(), torch.cat(ys).numpy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.config, encoding="utf-8"))
    seed = cfg.get("seed", 42)
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    records = [json.loads(line) for line in open(cfg["data"]["records_jsonl"], encoding="utf-8")]
    split_dir = cfg["data"].get("split_dir", "ml/splits")
    if os.path.exists(os.path.join(split_dir, "train.csv")):
        split = D.load_split_manifests(split_dir)
    else:
        split = D.split_image_ids([r["image_id"] for r in records], seed=seed)
        D.export_split_manifests(split, split_dir)
    pairs = D.apply_split(D.make_claim_pairs(records, seed=seed), split)

    model = ResQNetMatcher(backbone=cfg["model"]["backbone"], hidden=cfg["model"].get("hidden", 512),
                           unfreeze_last_n=cfg["model"].get("unfreeze_last_n", 0)).to(device)
    groups = [{"params": model.head.parameters(), "lr": cfg["optim"]["head_lr"]}]
    if model.backbone_params():
        groups.append({"params": model.backbone_params(), "lr": cfg["optim"]["backbone_lr"]})
    opt = torch.optim.AdamW(groups, weight_decay=cfg["optim"].get("weight_decay", 0.01))
    train_labels = np.array([p["label"] for p in pairs["train"]])
    pos_weight = torch.tensor((train_labels == 0).sum() / max(1, (train_labels == 1).sum()), device=device)
    loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    bs = cfg["train"]["batch_size"]
    def mk(split_name, shuffle):
        return torch.utils.data.DataLoader(
            PairDataset(pairs[split_name]), batch_size=bs, shuffle=shuffle, collate_fn=collate(model), num_workers=0)
    train_dl, val_dl, test_dl = mk("train", True), mk("val", False), mk("test", False)

    best, patience, history = -1.0, 0, []
    out_dir = cfg["output_dir"]
    os.makedirs(out_dir, exist_ok=True)
    for epoch in range(cfg["train"]["epochs"]):
        for pix, ids, y in train_dl:
            opt.zero_grad()
            loss = loss_fn(model(pix.to(device), ids.to(device)), y.to(device))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
        v_logits, v_labels = predict(model, val_dl, device)
        score = auprc(sigmoid(v_logits), v_labels)
        history.append({"epoch": epoch + 1, "val_auprc": score})
        print(history[-1])
        if score > best:
            best, patience = score, 0
            model.save(os.path.join(out_dir, "matcher.pt"), extra={"version": cfg.get("version", "v2"), "config": cfg})
        else:
            patience += 1
            if patience >= cfg["train"].get("early_stop_patience", 3):
                break

    model, _ = ResQNetMatcher.load(os.path.join(out_dir, "matcher.pt"))
    model.to(device)
    for name, dl in (("val", val_dl), ("test", test_dl)):
        lg, lb = predict(model, dl, device)
        np.savez(os.path.join(out_dir, f"{name}_logits.npz"), logits=lg, labels=lb)
    json.dump({"history": history, "best_val_auprc": best}, open(os.path.join(out_dir, "train_metrics.json"), "w"), indent=2)
    print(f"done. next: python -m ml.matcher.calibrate --val {out_dir}/val_logits.npz --test {out_dir}/test_logits.npz")


if __name__ == "__main__":
    main()
