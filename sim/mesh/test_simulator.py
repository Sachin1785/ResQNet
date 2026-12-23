from sim.mesh.simulator import Config, Simulation

SMALL = dict(n_nodes=60, width=900, height=900, duration=900, n_messages=20, n_gateways=3)


def run(proto, seed=1, **kw):
    return Simulation(proto, Config(seed=seed, **{**SMALL, **kw})).run()


def test_deterministic_for_a_seed():
    assert run("gossip") == run("gossip")


def test_epidemic_upper_bounds_delivery_and_costs_most():
    e, s, g = run("epidemic"), run("spray_wait"), run("gossip")
    assert e["P0"]["delivery_ratio"] >= s["P0"]["delivery_ratio"]
    assert e["P0"]["delivery_ratio"] >= g["P0"]["delivery_ratio"]
    assert e["transmissions"] > s["transmissions"]
    assert e["transmissions"] > g["transmissions"]


def test_gossip_prioritises_p0_over_p2():
    r = run("gossip", duration=1200, n_messages=40, priority_mix=(0.5, 0.0, 0.5))
    assert r["P0"]["delivery_ratio"] >= r["P2"]["delivery_ratio"]


def test_no_gateway_means_no_delivery():
    r = run("epidemic", n_gateways=0)
    assert all(r[p]["delivery_ratio"] in (0.0, None) for p in ("P0", "P1", "P2"))
