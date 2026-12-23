"""Run the three protocols over several seeds and write results for the paper (R-4.1, mesh row).

    uv run --project backend python -m sim.mesh.run_experiments --seeds 5 --duration 3600
Writes sim/mesh/results/results.json and sim/mesh/results/RESULTS.md.
"""
import argparse
import json
import os
import statistics
import time

from sim.mesh.simulator import Config, Simulation

PROTOCOLS = ("epidemic", "spray_wait", "gossip")


def summarize(runs):
    def m(path):
        vals = []
        for r in runs:
            v = r
            for p in path:
                v = v.get(p) if isinstance(v, dict) else None
            if v is not None:
                vals.append(v)
        if not vals:
            return None
        return round(statistics.mean(vals), 3), round(statistics.pstdev(vals), 3)

    return {
        "P0_delivery": m(["P0", "delivery_ratio"]),
        "P1_delivery": m(["P1", "delivery_ratio"]),
        "P2_delivery": m(["P2", "delivery_ratio"]),
        "P0_median_latency_s": m(["P0", "median_latency_s"]),
        "tx_per_delivered_P0": m(["tx_per_delivered_p0"]),
        "transmissions": m(["transmissions"]),
        "mean_energy_per_node": m(["mean_energy_per_node"]),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--duration", type=int, default=3600)
    ap.add_argument("--nodes", type=int, default=120)
    a = ap.parse_args()
    results = {}
    t0 = time.time()
    for proto in PROTOCOLS:
        runs = [Simulation(proto, Config(seed=s, duration=a.duration, n_nodes=a.nodes)).run() for s in range(1, a.seeds + 1)]
        results[proto] = {"runs": runs, "summary": summarize(runs)}
        print(proto, json.dumps(results[proto]["summary"]))
    out_dir = os.path.join(os.path.dirname(__file__), "results")
    os.makedirs(out_dir, exist_ok=True)
    json.dump(results, open(os.path.join(out_dir, "results.json"), "w"), indent=2)
    c = Config()
    lines = [
        "# SOS Mesh simulation results",
        "",
        f"`sim/mesh/run_experiments.py --seeds {a.seeds} --duration {a.duration} --nodes {a.nodes}`; "
        f"{c.width:.0f}x{c.height:.0f} m, BLE range {c.ble_range:.0f} m, {c.n_gateways} gateways, "
        f"{c.n_messages} messages (P0/P1/P2 mix {c.priority_mix}), random-waypoint walking. Mean ± std over seeds. "
        f"Wall time {time.time() - t0:.0f}s.",
        "",
        "| Protocol | P0 delivery | P1 delivery | P2 delivery | P0 median latency (s) | Tx per delivered P0 | Total tx | Energy / node |",
        "|---|---|---|---|---|---|---|---|",
    ]
    fmt = lambda v: "n/a" if v is None else f"{v[0]} ± {v[1]}"  # noqa: E731
    for proto in PROTOCOLS:
        s = results[proto]["summary"]
        lines.append(f"| {proto} | {fmt(s['P0_delivery'])} | {fmt(s['P1_delivery'])} | {fmt(s['P2_delivery'])} | "
                     f"{fmt(s['P0_median_latency_s'])} | {fmt(s['tx_per_delivered_P0'])} | {fmt(s['transmissions'])} | "
                     f"{fmt(s['mean_energy_per_node'])} |")
    lines += ["", "Model limits: unit-disc radio, no interference/collisions, no BLE advertising payload limits,",
              "synthetic mobility. Use these to tune parameters before field tests, not as field-performance claims."]
    open(os.path.join(out_dir, "RESULTS.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
