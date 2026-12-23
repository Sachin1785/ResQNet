# SOS Mesh simulation results

`sim/mesh/run_experiments.py --seeds 5 --duration 3600 --nodes 120`; 2000x2000 m, BLE range 60 m, 4 gateways, 60 messages (P0/P1/P2 mix (0.5, 0.3, 0.2)), random-waypoint walking. Mean ± std over seeds. Wall time 60s.

| Protocol | P0 delivery | P1 delivery | P2 delivery | P0 median latency (s) | Tx per delivered P0 | Total tx | Energy / node |
|---|---|---|---|---|---|---|---|
| epidemic | 1.0 ± 0.0 | 0.989 ± 0.022 | 1.0 ± 0.0 | 590.2 ± 104.333 | 113.28 ± 1.889 | 6789.6 ± 49.886 | 152.64 ± 0.609 |
| spray_wait | 0.97 ± 0.038 | 0.989 ± 0.022 | 0.953 ± 0.058 | 738.6 ± 67.369 | 8.72 ± 0.232 | 504.6 ± 8.523 | 77.76 ± 0.049 |
| gossip | 1.0 ± 0.0 | 1.0 ± 0.0 | 0.978 ± 0.044 | 596.2 ± 148.55 | 25.54 ± 6.895 | 1379.6 ± 384.983 | 68.78 ± 7.137 |

Model limits: unit-disc radio, no interference/collisions, no BLE advertising payload limits,
synthetic mobility. Use these to tune parameters before field tests, not as field-performance claims.
