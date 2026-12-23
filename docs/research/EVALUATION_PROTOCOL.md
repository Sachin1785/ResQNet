# Research evaluation protocol (plan R-4.1 to R-4.4)

## Recommended primary contribution (R-4.3)

**Trust-aware crisis ingestion**: claim-image consistency (calibrated, with abstention), recapture
and recycled-image detection, and multi-source corroboration combined into a trust state that gates
automated dispatch. It has the most original work (matcher, IRD, trust policy), it is measurable,
and the system already logs everything needed (`verifications`, `report_events`, dispatcher
overrides, `/api/ai/audit`). The SOS Mesh gossip results are a strong secondary contribution; the
learned dispatch scorer is not (it fails its own gate, see `resqnet-module2/docs/NEURAL_SCORER.md`).

## Evaluation matrix (R-4.1)

| Component | Data | Metrics | Tooling in repo | Status |
|---|---|---|---|---|
| Matcher | frozen DisasterVQA splits + in-domain set (200-500 pairs) | AUPRC, precision at fixed recall, ECE, abstain rate, bootstrap 95% CI, 3 seeds | `ml/matcher/{train,calibrate,eval}.py` | needs the notebook data/checkpoint + in-domain set |
| IRD | real recapture test set (own photos x 3-4 screens) | AUC, TPR at 1% FPR, synthetic-to-real gap | `ml/ird/{synth,baseline,model}.py` | synthetic only so far |
| Trust policy | shadow-mode logs + simulated attacks (recycled photos, mismatched claims, report floods) | fraud-dispatched rate, true-incident delay (time to dispatchable) | `services/trust.py`, `verifications`, `report_events` | needs collected logs |
| Dispatch | seeded synthetic scenarios | mean/p90 distance, unfilled slots, district Gini, paired Wilcoxon | `resqnet-module2/scripts/benchmark_allocation.py` | **done**: `docs/BENCHMARK_RESULTS.md` |
| Mesh | `sim/mesh` | delivery ratio, latency, tx per delivered P0, energy per node vs epidemic and spray-and-wait | `sim/mesh/run_experiments.py` | **done**: `sim/mesh/results/RESULTS.md` |

Already measured: solve_rounds vs greedy on 100x150 scenarios, mean distance 4.43 vs 4.89 km with
20 more units assigned (Wilcoxon p = 0.014, n = 10); smaller sizes not significant. Gossip: P0
delivery 1.00 at 26 tx per delivered P0 vs epidemic 113, energy per node 69 vs 153.

## Ablations (R-4.2)

| Study | Variants | How |
|---|---|---|
| Matcher | frozen vs unfreeze last 1/2 blocks; without contradiction negatives; without cross-image negatives; without generic-claim filter; temperature scaling on/off | `configs/*.yaml` (`unfreeze_last_n`), flags in `data.make_claim_pairs`, `calibrate.py` |
| IRD | synthetic-only vs synthetic + 10% real; with/without FFT branch | `ird/model.py` (drop `self.fft`), `baseline.py` |
| Trust | with/without IRD; with/without corroboration | policy dict passed to `compute_trust` in replay of logged reports |
| Dispatch | with/without MCFP guidance; with/without synergy; greedy | `benchmark_allocation.py` sizes/seeds |
| Mesh | duty cycle, density knee, battery weighting, burst window | `sim/mesh/simulator.Config` |

## Paper tasks (R-4.4)

* Related work: search per claim and record each verified source in `papers/refs.bib` with a URL or
  DOI. Do not cite from memory; FADLS, Drypp and TP-LW in particular need their exact references.
* Reproducibility package: configs, seeds, split manifests (`ml/splits`), the scripts above, model
  cards, and the exact commit.
* Ethics section: PII handling (`docs/PRIVACY.md`), and a harm analysis of false positives
  (fraud dispatched, wasted units) versus false negatives (real emergencies delayed in review).
* Venue: pick after the main results exist; check deadlines at that point.
