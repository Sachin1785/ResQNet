"""Tests for the v2 mesh simulator. Standard library + pytest only (CI: uv run --no-project --with pytest).

    python -m pytest -q sim/mesh/test_simulator.py
"""
import inspect
import json
import os
import random

import pytest

from sim.mesh import constants as K
from sim.mesh import experiments as E
from sim.mesh import protocols as P
from sim.mesh import simulator as S
from sim.mesh.mobility import MapMovement, StreetGraph, parse_wkt_lines
from sim.mesh.simulator import ALWAYS_METRICS, Bundle, Config, Simulation

GRID = os.path.join(S.REPO_ROOT, "sim", "maps", "test_grid.wkt")
TINY = dict(n_nodes=30, width=400.0, height=400.0, duration=300, n_messages=12, n_gateways=2)
ALL = sorted(P.PROTOCOLS)


def cfg(**kw):
    return Config.from_dict({**TINY, **kw})


def run(**kw):
    sim = Simulation(cfg(**kw))
    return sim.run(), sim


def strip(m):
    return {k: v for k, v in m.items() if k != "wall_time_s"}


def put(sim, node, msg_id, priority="P0", t=0):
    b = Bundle(msg_id, priority, node, t)
    sim.proto.init_bundle(b)
    sim.messages[msg_id] = (priority, t, node)
    assert sim.admit(sim.nodes[node], b, t)
    return b


def ready(sim, *ids, battery=1.0):
    for i in ids:
        n = sim.nodes[i]
        n.battery, n.low = battery, False


# ------------------------------------------------------------------ every protocol, determinism

@pytest.mark.parametrize("protocol", ALL)
def test_every_protocol_runs_and_returns_all_metrics(protocol):
    m, sim = run(protocol=protocol)
    missing = [k for k in ALWAYS_METRICS if k not in m]
    assert not missing, missing
    assert m["created"] == TINY["n_messages"]
    assert 0 <= m["delivered"] <= m["created"]
    assert m["delivered"] == sum(m[f"delivered_{p}"] for p in ("p0", "p1", "p2"))
    if m["delivered"]:
        for k in ("delivery_ratio", "latency_median_s", "latency_p90_s", "tx_per_delivered", "energy_per_delivered"):
            assert k in m


@pytest.mark.parametrize("protocol", ["resqnet", "gossip_v1", "prophet", "spray_wait"])
def test_deterministic_per_seed(protocol):
    (m1, s1), (m2, s2) = run(protocol=protocol, seed=7), run(protocol=protocol, seed=7)
    assert strip(m1) == strip(m2)
    assert s1.latency_records() == s2.latency_records()


def test_same_scenario_for_every_protocol():
    """Mobility, traffic and initial batteries depend on the seed only (paired comparisons)."""
    sims = [Simulation(cfg(protocol=p, seed=3)) for p in ALL]
    for s in sims[1:]:
        assert s.schedule == sims[0].schedule
        assert [n.battery for n in s.nodes] == [n.battery for n in sims[0].nodes]
        assert s.mob.xs == sims[0].mob.xs and s.mob.ys == sims[0].mob.ys
    assert Simulation(cfg(seed=4)).schedule != sims[0].schedule


# ------------------------------------------------------------------ delivery accounting

def test_no_duplicate_deliveries_counted():
    gw_rx = []
    sim = Simulation(cfg(protocol="epidemic", n_gateways=8, switches={"acks": False}, link_capacity=0))
    sim.on_transmit = lambda s, src, dst, b, t: gw_rx.append(b.msg_id) if dst.is_gateway else None
    m = sim.run()
    assert m["delivered"] == len(set(gw_rx)) == len(sim.ledger)
    assert m["delivered"] + m["duplicate_deliveries"] == len(gw_rx)
    assert m["delivered"] <= m["created"]


def test_ttl_and_lifetime_respected():
    short = dict(ttl_hops={"P0": 2, "P1": 1, "P2": 1}, lifetime_s={"P0": 120, "P1": 60, "P2": 30},
                 duration=400, n_messages=30, gen_window=[0.0, 0.8])
    for protocol in ("epidemic", "resqnet", "prophet", "gossip_v1"):
        bad = []

        def hook(s, src, dst, b, t, bad=bad):
            if not dst.is_gateway and b.hop_count > b.ttl:
                bad.append(("ttl", b))
            if t - b.created_at >= b.lifetime:
                bad.append(("lifetime", b))

        sim = Simulation(cfg(protocol=protocol, **short))
        sim.on_transmit = hook
        m = sim.run()
        assert not bad, (protocol, bad[:3])
        for r in sim.latency_records():
            if r["latency_s"] is not None:
                assert r["latency_s"] < short["lifetime_s"][r["priority"]]
        end = sim.cfg.duration - 1
        for n in sim.nodes:
            for b in n.store.values():
                assert end - b.created_at < b.lifetime + sim.cfg.purge_interval_s
        assert m["created"] == short["n_messages"]


def test_ack_merge_removes_bundles():
    sim = Simulation(cfg())
    a, b = sim.nodes[5], sim.nodes[6]
    put(sim, 5, 999)
    sim.mark_delivered(b, 999)
    sim.ack_merge(a, b)
    assert 999 not in a.store and 999 in a.delivered
    assert sim.ack_removed == 1
    m, _ = run(protocol="epidemic", switches={"acks": False})
    assert m["ack_removed"] == 0


def test_ack_cache_is_bounded():
    sim = Simulation(cfg(ack_cache=5))
    n = sim.nodes[3]
    for i in range(20):
        sim.mark_delivered(n, i)
    assert list(n.delivered) == [15, 16, 17, 18, 19]


# ------------------------------------------------------------------ buffer

def test_priority_buffer_never_evicts_p0_for_lower_priority():
    sim = Simulation(cfg(protocol="resqnet", buffer_capacity=3))
    n = sim.nodes[4]
    for k in range(3):
        put(sim, 4, k, "P0", t=k)
    p1 = Bundle(10, "P1", 4, 5)
    sim.proto.init_bundle(p1)
    assert not sim.admit(n, p1, 5)
    assert sorted(n.store) == [0, 1, 2] and sim.drops["rejected_full"]["P1"] == 1
    p0 = Bundle(11, "P0", 4, 6)
    sim.proto.init_bundle(p0)
    assert sim.admit(n, p0, 6)
    assert sorted(n.store) == [1, 2, 11] and sim.drops["evicted"]["P0"] == 1
    # a P2 present is evicted for a P1
    sim2 = Simulation(cfg(protocol="resqnet", buffer_capacity=2))
    put(sim2, 4, 0, "P0")
    put(sim2, 4, 1, "P2")
    p1 = Bundle(2, "P1", 4, 1)
    sim2.proto.init_bundle(p1)
    assert sim2.admit(sim2.nodes[4], p1, 1)
    assert sorted(sim2.nodes[4].store) == [0, 2]


def test_priority_buffer_in_a_congested_run():
    bad = []

    def on_drop(s, node, b, cause, incoming):
        if cause == "evicted" and b.priority == "P0" and incoming.priority != "P0":
            bad.append((b, incoming))

    sim = Simulation(cfg(protocol="resqnet", buffer_capacity=4, n_messages=80, gen_window=[0.0, 0.3]))
    sim.on_drop = on_drop
    m = sim.run()
    assert not bad
    assert m["drops_evicted"] + m["drops_rejected_full"] > 0


# ------------------------------------------------------------------ copy budget, custody, roles

def test_spray_halves_copies():
    sim = Simulation(cfg(protocol="resqnet"))
    ready(sim, 5, 6)
    put(sim, 5, 1000, "P0")
    assert sim.nodes[5].store[1000].copies == K.COPY_BUDGET["P0"]
    sim.exchange(5, 6, t=0)
    got = sim.nodes[6].store[1000]
    assert got.copies == K.COPY_BUDGET["P0"] // 2 and got.hop_count == 1
    assert sim.nodes[5].store[1000].copies == K.COPY_BUDGET["P0"] - K.COPY_BUDGET["P0"] // 2
    sw = Simulation(cfg(protocol="spray_wait"))
    put(sw, 5, 7, "P1")
    sw.exchange(5, 6, t=0)
    assert sw.nodes[5].store[7].copies == 4 and sw.nodes[6].store[7].copies == 4


def test_focus_moves_custody_only_to_a_better_peer():
    sim = Simulation(cfg(protocol="resqnet"))
    ready(sim, 7, 8, 9)
    b = put(sim, 7, 2000, "P0")
    b.copies = 1
    sim.nodes[7].gw_score, sim.nodes[8].gw_score, sim.nodes[9].gw_score = 0.1, 0.5, 0.1
    sim.exchange(7, 9, t=0)                    # equal scores: keep the copy
    assert 2000 in sim.nodes[7].store and 2000 not in sim.nodes[9].store
    sim.exchange(7, 8, t=0)                    # peer better by >= FOCUS_DELTA: custody moves
    assert 2000 not in sim.nodes[7].store
    assert sim.nodes[8].store[2000].copies == 1



def test_no_resend_within_a_contact():
    sim = Simulation(cfg(protocol="epidemic", link_capacity=0))
    put(sim, 5, 1, "P1")
    sim.exchange(5, 6, t=0)
    del sim.nodes[6].store[1]                  # receiver lost it (e.g. evicted)
    sim.nodes[6].ver += 1
    tx = sim.tx
    sim.exchange(5, 6, t=1)
    assert sim.tx == tx and 1 not in sim.nodes[6].store


def test_low_battery_nodes_never_relay():
    seen = {"low_src": 0}

    def hook(s, src, dst, b, t):
        if dst.is_gateway:
            return
        assert not dst.low, "a LOW_BATTERY node received a relay"
        if src.low:
            seen["low_src"] += 1
            assert b.origin == src.nid, "a LOW_BATTERY node relayed someone else's bundle"

    for seed in (1, 2):
        sim = Simulation(cfg(protocol="resqnet", battery_scale=0.35, seed=seed, n_messages=30))
        sim.on_transmit = hook
        sim.run()
    sim = Simulation(cfg(protocol="resqnet"))
    ready(sim, 5, 6)
    sim.nodes[6].low = True
    put(sim, 5, 1, "P0")
    sim.exchange(5, 6, t=0)
    assert 1 not in sim.nodes[6].store


def test_link_capacity_limits_transfers():
    for cap, expect in ((1.0, 1), (2.0, 2), (0, 5)):
        sim = Simulation(cfg(protocol="epidemic", link_capacity=cap))
        for k in range(5):
            put(sim, 5, k, "P1", t=k)
        sim.exchange(5, 6, t=10)
        assert len(sim.nodes[6].store) == expect, cap
    sim = Simulation(cfg(protocol="epidemic", link_capacity=0.5))
    for k in range(3):
        put(sim, 5, k, "P1", t=k)
    sent = [len(sim.nodes[6].store) for t in range(10, 14) if sim.exchange(5, 6, t=t)]
    assert sent == [0, 1, 1, 2]


def test_battery_depletion_kills_nodes_and_dead_nodes_are_silent():
    def hook(s, src, dst, b, t):
        assert src.alive and dst.alive

    sim = Simulation(cfg(protocol="epidemic", battery_capacity=3.0, duration=400))
    sim.on_transmit = hook
    m = sim.run()
    assert m["dead_fraction_end"] > 0
    assert m["lifetime_10_censored"] == 0 and m["lifetime_10_s"] < 400
    assert all(n.store == {} for n in sim.nodes if not n.alive)


# ------------------------------------------------------------------ fairness (no oracle)

def test_no_protocol_reads_the_global_delivered_set():
    assert "ledger" not in inspect.getsource(P), "protocols must not touch the delivery ledger"
    src = inspect.getsource(S.Simulation)
    reads = [ln for ln in src.splitlines() if ".knows(" in ln]
    assert len(reads) == 1 and "self.legacy and" in reads[0]
    for protocol in ALL:
        _, sim = run(protocol=protocol)
        assert sim.ledger.oracle_reads == 0, protocol
    _, sim = run(protocol="gossip_v1", legacy_oracle=True)
    assert sim.ledger.oracle_reads > 0


def test_epidemic_is_an_upper_bound_when_unconstrained():
    """Unlimited store and link, no deaths, always awake, hop limits out of the way: epidemic's set of
    holders is a superset of any other protocol's at every step, so it delivers at least as much.
    (With duty cycling, ACK-driven sleep can break the superset; with TTLs the first copy to arrive
    may carry a higher hop count than another protocol's copy.)"""
    big = {"P0": 1000, "P1": 1000, "P2": 1000}
    base = dict(buffer_capacity=0, link_capacity=0, battery_init=[1.0, 1.0], battery_capacity=1e9,
                n_messages=20, duration=400, switches={"duty_cycle": False}, ttl_hops=big, flood_hop_ttl=1000)
    for seed in (1, 2, 3):
        res = {p: run(protocol=p, seed=seed, **base)[0] for p in ALL}
        for p in ALL:
            assert res["epidemic"]["delivered"] >= res[p]["delivered"], (seed, p)
        assert res["direct"]["transmissions"] <= res["epidemic"]["transmissions"]


def test_no_gateway_contact_means_no_delivery():
    m, _ = run(protocol="epidemic", ble_range=0.001)
    assert m["delivered"] == 0 and m["transmissions"] == 0


# ------------------------------------------------------------------ mobility

def test_wkt_parser_and_one_transform():
    lines = parse_wkt_lines("LINESTRING (0 0, 10 0, 10 5)\nMULTILINESTRING ((20 0, 30 0), (30 0, 30 1e1))")
    assert lines[0] == [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0)] and len(lines) == 3
    g = StreetGraph([[(100.0, 50.0), (110.0, 50.0), (110.0, 55.0)]])
    # ONE frame: x - min_x, max_y - y
    assert sorted(g.points) == [(0.0, 5.0), (10.0, 0.0), (10.0, 5.0)]


def test_map_mobility_stays_on_the_graph():
    g = StreetGraph.from_file(GRID)
    assert (g.width, g.height) == (400.0, 400.0) and len(g.points) == 25
    mm = MapMovement(12, g, (0.5, 3.0), (0.0, 5.0), random.Random(3), stationary={0: (210.0, 190.0)})
    assert (mm.xs[0], mm.ys[0]) == (200.0, 200.0)
    for _ in range(600):
        mm.step(1.0)
        for i in range(12):
            assert g.distance_to_graph(mm.xs[i], mm.ys[i]) < 1e-6
    assert (mm.xs[0], mm.ys[0]) == (200.0, 200.0)
    path = g.shortest_path(0, len(g.points) - 1)
    assert path[0] == 0 and path[-1] == len(g.points) - 1


def test_simulation_on_a_map():
    m, sim = run(mobility="map", map_file=GRID, n_nodes=15, duration=200)
    assert m["created"] == TINY["n_messages"]
    for i in range(sim.cfg.n_nodes):
        assert sim.mob.g.distance_to_graph(sim.mob.xs[i], sim.mob.ys[i]) < 1e-6


# ------------------------------------------------------------------ experiments and legacy

def test_experiment_configs_expand():
    names = E.list_experiments()
    for required in ("smoke", "main", "ablation", "n_nodes", "ble_range", "n_gateways", "message_load",
                     "buffer_capacity", "priority_mix", "battery", "mobility", "congestion", "lifetime",
                     "crosscheck"):
        assert required in names
    for name in names:
        jobs = E.expand(E.load_experiment(name), seeds=2)
        assert jobs
        keys = {(j["method"], j["sweep_value"], j["seed"]) for j in jobs}
        assert len(keys) == len(jobs), name
        hashes = {(j["method"], j["sweep_value"]): j["config_hash"] for j in jobs}
        assert len(set(hashes.values())) == len(hashes), name
    ab = {j["method"] for j in E.expand(E.load_experiment("ablation"), seeds=1)}
    assert ab == {"resqnet"} | {f"resqnet-no_{s}" for s in K.SWITCHES}


def test_field_params_override_defaults_but_not_pinned_values(tmp_path):
    fp = tmp_path / "field_params.json"
    fp.write_text(json.dumps({"schema": "resqnet-field-params/1", "params": {"ble_range": 42.0, "link_capacity": 0.5}}))
    params = E.load_field_params(str(fp))
    main = E.expand(E.load_experiment("main"), seeds=1, field_params=params)
    assert all(j["config"]["ble_range"] == 42.0 and j["config"]["link_capacity"] == 0.5 for j in main)
    cross = E.expand(E.load_experiment("crosscheck"), seeds=1, field_params=params)
    assert all(j["config"]["ble_range"] == 60.0 for j in cross)
    sweep = E.expand(E.load_experiment("ble_range"), seeds=1, field_params=params)
    assert sorted({j["config"]["ble_range"] for j in sweep}) == [20, 30, 45, 60, 90]


def test_unknown_config_keys_are_rejected():
    with pytest.raises(ValueError):
        Config.from_dict({"n_node": 5})
    with pytest.raises(ValueError):
        Config.from_dict({"switches": {"prioritise": False}})


def test_legacy_v1_simulator_still_runs():
    from sim.mesh.legacy_v1 import Config as V1Config
    from sim.mesh.legacy_v1 import Simulation as V1Simulation

    small = dict(n_nodes=40, width=600, height=600, duration=300, n_messages=10, n_gateways=2)
    r1 = V1Simulation("gossip", V1Config(seed=1, **small)).run()
    r2 = V1Simulation("gossip", V1Config(seed=1, **small)).run()
    assert r1 == r2 and r1["protocol"] == "gossip"


def test_censored_latency_counts_undelivered_bundles():
    from sim.mesh.simulator import _censored_lat_stats
    out = {}
    # 4 created at t=0, run lasts 100 s; two delivered after 10 s and 30 s, two never delivered
    _censored_lat_stats(out, [(0, 10.0), (0, 30.0), (0, None), (0, None)], "_p0", 100)
    assert out["latency_rmean_s_p0"] == (10 + 30 + 100 + 100) / 4
    assert out["latency_t50_s_p0"] == 30.0 and out["latency_t50_censored_p0"] == 0
    out = {}
    _censored_lat_stats(out, [(50, 5.0), (0, None), (0, None)], "", 100)
    assert out["latency_t50_s"] == 100.0 and out["latency_t50_censored"] == 1
    assert out["latency_rmean_s"] == (5 + 100 + 100) / 3
