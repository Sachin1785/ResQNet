# Model card: ResQNetMatcher

## Purpose
Estimate whether a citizen's photo is consistent with the claim in their report (type + description),
so automated dispatch can trust it. Output is a calibrated probability mapped to `match`, `mismatch`
or `abstain` with versioned thresholds. `abstain` goes to Gemini, then to a human dispatcher.

**Not for:** deciding a report is fraudulent on its own, identifying people, or any use without a
human review path.

## Architecture
SigLIP base (patch16, 224) image and text towers, frozen in v2; head over
`[e_img, e_txt, e_img*e_txt, |e_img-e_txt|, cos]`. Optional partial unfreezing of the last 1-2 blocks
(R-2.4 experiment). Zero-shot mode uses SigLIP's own sigmoid logit.

## Data
DisasterVQA-derived claims (positives) plus contradiction and cross-image negatives, generic claims
removed, split 70/15/15 by image (seed 42). Split manifests: `ml/splits/` (once exported).
**Licence: unconfirmed (Q-4). Treat as non-commercial until confirmed.**
In-domain evaluation set (200-500 ResQNet-style citizen claims vs real disaster images): to be built.

## Metrics
| Version | Data | Metric | Value | Source |
|---|---|---|---|---|
| v2 (notebook) | DisasterVQA test | F1 / AUC | 0.715 / 0.844 | notebook, not reproduced in this repo |
| v2 (notebook) | DisasterVQA test | precision / recall at 0.5 | 0.672 / 0.764 | notebook |
| zero-shot SigLIP | 2 synthetic images | ranking only | correct, raw p ~1e-4 | `ml/README.md` |

Report test metrics only at thresholds frozen on validation (`thresholds.json`), with bootstrap CIs
and over 3 seeds.

## Known failure modes / risks
* Over-predicts "match" at the default 0.5 threshold (117 false positives vs 74 false negatives on the
  notebook's test set): calibrate to the precision target before use.
* Domain shift: DisasterVQA questions are not phrased like citizen reports.
* A genuine photo of a different real event matches a generic claim; the recycled-image check and
  corroboration rules exist for that.
* Adversarial edits and AI-generated images are not specifically handled; recapture detection only
  covers photos of screens.

## Licences
SigLIP weights: Apache-2.0 (verify on the model card at download). Training data: see above.
