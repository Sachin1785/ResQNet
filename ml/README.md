# ResQNet ML

```bash
cd ml
uv sync                    # numpy/sklearn: calibration, IRD baseline, classification, tests
uv sync --extra torch      # + torch/transformers/onnx: matcher training and SigLIP runtime
uv run pytest
```

## ResQNetMatcher (`matcher/`): does the photo match the claim?

| Step | Command | Output |
|---|---|---|
| 1. Data | notebook export cell -> `ml/data/disastervqa_claims.jsonl` (`{image_id, image_path, disaster_type, claims[]}`) | not in git |
| 2. Train | `python -m ml.matcher.train --config ml/matcher/configs/v2.yaml` | `checkpoints/v2/matcher.pt`, `val_logits.npz`, `test_logits.npz`; split manifests in `ml/splits/` |
| 3. Calibrate | `python -m ml.matcher.calibrate --val .../val_logits.npz --test .../test_logits.npz --out ml/matcher/thresholds.json` | temperature, `tau_lo`/`tau_hi`, ECE before/after, test metrics at the frozen thresholds with bootstrap CI |
| 4. Error analysis | `python -m ml.matcher.eval --logits test_logits.npz --pairs-jsonl test_pairs.jsonl` | `reports/error_analysis.md` |
| 5. Serve | backend `MATCHER_CKPT_PATH=/path/matcher.pt` (backend env needs the torch extra) | shadow verdicts in `verifications`; `/api/ai/audit` |
| 6. Switch | `VERIFICATION_PRIMARY=matcher` once shadow precision >= Gemini's on >= 200 reviewed reports | matcher decides, Gemini on abstain, then a human |

Data rules (`matcher/data.py`): generic claims ("smoke visible", "damage present", ...) are
dropped; negatives are contradictions (disaster word swapped) and cross-image claims from another
disaster type; the split is 70/15/15 by image, seed 42, asserted disjoint, exported with a checksum.

**Zero-shot baseline, measured here.** `MATCHER_CKPT_PATH=zero-shot:google/siglip-base-patch16-224`
loads SigLIP's own sigmoid image-text logit. On a laptop CPU: load 54 s (first download), scoring one
photo against two claims p50 660 ms / p95 772 ms (R-2.5 target p95 < 1 s met before ONNX/INT8).
The ranking was right on test images (fire photo: fire claim 3.0e-5 vs flood claim 3.0e-9; flood
photo: 1.0e-4 vs 1.1e-7), but raw probabilities are tiny because of SigLIP's large negative bias, so
**the zero-shot runtime is unusable without calibration** on labelled in-domain data. The shipped
`thresholds.json` is an explicit `uncalibrated-default` placeholder.

**Not reproduced here:** the notebook's v2 numbers (test F1 0.715, AUC 0.844, confusion
`[[259,117],[74,240]]`). The notebook, checkpoints and data are not in this repository; move them in
(weights to a private Hugging Face repo or Git LFS) and run steps 2-4 to reproduce.

## Image Recapture Detection (`ird/`): is this a photo of a screen?

* `synth.py` renders a clean photo on an RGB subpixel grid and re-photographs it (rotation/scale,
  keystone, Bayer mosaic, gamma, blur, noise, JPEG): physically motivated moire.
* `features.py` + `baseline.py`: FFT features of the high-pass luminance residual + RBF SVM.
  On synthetic held-out data (split by source photo) the test asserts AUC > 0.9.
* `model.py`: MobileNetV3-Small on native-resolution patches + an FFT-magnitude branch.
* `inference.py`: loaded by the backend via `IRD_CKPT_PATH` (`.joblib` SVM or `.pt` CNN).

**Required before any claim:** capture ~300 of your own photos, re-photograph them off 3-4 screen
types, and run `python -m ml.ird.baseline --eval-real <dir>`. Report the synthetic-to-real gap.
The backend also always runs a model-free check: the same photo (dHash) already submitted for a
different incident more than 2 km away is flagged as recycled.

## Classification and severity (`classify/`)

Zero-shot SigLIP over prompt sets, a logistic-regression linear probe on frozen embeddings, and a
CORAL ordinal severity model (rank-consistent thresholds) over image + text features. Severity is
shown to dispatchers as a suggestion (`incidents.ai_severity_suggestion`), never applied
automatically. Tests use injected encoders; real runs use `siglip_encoders()`.
