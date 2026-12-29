# FROZEN COPY of the v1 simulator (was sim/mesh/simulator.py up to commit 7d5f31b).
# Do not edit: `python -m sim.mesh.run_experiments --legacy` uses it to regenerate
# sim/mesh/results/results.json exactly. Known flaws kept on purpose (see sim/mesh/README.md):
#   * _should_forward reads the global delivered set (an oracle), and
#   * only the gossip protocol spreads delivery ACKs and duty-cycles.
# The v2 simulator is sim/mesh/simulator.py.
"""Discrete-time DTN simulator for the SOS Mesh design (plan R-3.2).

World: N phones in a W x H metre area, random-waypoint mobility, BLE contact range R, a few
"gateway" phones that have internet and deliver bundles to /mesh/sync. Each step is 1 s.

Protocols (all share the same bundle store, TTL and ACK handling):
  epidemic       copy every bundle the neighbour lacks to every neighbour (upper bound on delivery)
  spray_wait     binary spray-and-wait with L copies, then direct delivery only
  gossip         ResQNet GossipEngine:
                   - priority sets TTL (hops) and base forward probability (P0 > P1 > P2)
                   - adaptive flooding (FADLS-style): forward probability shrinks with local density
                   - battery-aware relaying (Drypp-style): relay probability scales with battery
                   - TP-LW wake scheduling: radios duty-cycle, but always listen while holding a P0
                   - P2 (bulk) waits for a long contact (WiFi-Direct burst window), not BLE adverts
Delivery ACKs: once a gateway uploads a bundle, the ACK floods back (MultiTierAck) and nodes that
learn it drop the bundle, which stops further transmissions.

Metrics: delivery ratio and latency per priority, transmissions per delivered P0, energy per node.
"""
import math
import random
from dataclasses import dataclass, field

TX_COST = 1.0  # energy units per bundle transmission
RX_COST = 0.4
IDLE_AWAKE_COST = 0.02  # per second awake
IDLE_SLEEP_COST = 0.002

PRIORITY_TTL = {"P0": 12, "P1": 6, "P2": 3}
PRIORITY_BASE_P = {"P0": 1.0, "P1": 0.6, "P2": 0.3}


@dataclass
class Bundle:
    msg_id: int
    priority: str
    origin: int
    created: int
    hops: int = 0
    copies: int = 8  # spray-and-wait budget


@dataclass
class Node:
    nid: int
    x: float
    y: float
    tx: float
    ty: float
    speed: float
    battery: float
    gateway: bool = False
    store: dict = field(default_factory=dict)
    acked: set = field(default_factory=set)
    energy: float = 0.0
    contact_age: dict = field(default_factory=dict)


@dataclass
class Config:
    n_nodes: int = 120
    width: float = 2000.0
    height: float = 2000.0
    ble_range: float = 60.0
    n_gateways: int = 4
    duration: int = 3600
    n_messages: int = 60
    priority_mix: tuple = (0.5, 0.3, 0.2)  # P0, P1, P2
    speed: tuple = (0.5, 1.6)  # walking m/s
    spray_copies: int = 8
    duty_cycle: float = 0.3  # gossip: fraction of seconds a non-P0 node is awake
    burst_contact_s: int = 30  # P2 needs a contact at least this long
    seed: int = 1


class Simulation:
    def __init__(self, protocol, cfg=None):
        assert protocol in ("epidemic", "spray_wait", "gossip")
        self.protocol = protocol
        self.cfg = cfg or Config()
        self.rng = random.Random(self.cfg.seed)
        c = self.cfg
        self.nodes = []
        for i in range(c.n_nodes):
            x, y = self.rng.uniform(0, c.width), self.rng.uniform(0, c.height)
            self.nodes.append(Node(i, x, y, x, y, self.rng.uniform(*c.speed), battery=self.rng.uniform(0.15, 1.0),
                                   gateway=i < c.n_gateways))
        self.messages = {}
        self.delivered = {}
        self.transmissions = 0
        self.tx_by_priority = {"P0": 0, "P1": 0, "P2": 0}
        times = sorted(self.rng.randint(0, c.duration // 2) for _ in range(c.n_messages))
        self.schedule = []
        for k, t in enumerate(times):
            pr = self.rng.choices(["P0", "P1", "P2"], weights=c.priority_mix)[0]
            origin = self.rng.randrange(c.n_gateways, c.n_nodes)  # SOS comes from an offline phone
            self.schedule.append((t, Bundle(k, pr, origin, t, copies=c.spray_copies)))

    # ------------------------------------------------------------ mobility & radio
    def _move(self):
        c = self.cfg
        for n in self.nodes:
            dx, dy = n.tx - n.x, n.ty - n.y
            d = math.hypot(dx, dy)
            if d < n.speed:
                n.x, n.y = n.tx, n.ty
                n.tx, n.ty = self.rng.uniform(0, c.width), self.rng.uniform(0, c.height)
            else:
                n.x += n.speed * dx / d
                n.y += n.speed * dy / d

    def _awake(self, n, t):
        if self.protocol != "gossip" or n.gateway:
            return True
        if any(b.priority == "P0" for b in n.store.values()):
            return True
        # TP-LW: wake for duty_cycle of each 10 s period, phase by node id; low battery sleeps more
        period = 10
        on = max(1, int(period * self.cfg.duty_cycle * (0.5 + 0.5 * n.battery)))
        return (t + n.nid) % period < on

    def _neighbours(self, t):
        cell = self.cfg.ble_range
        grid = {}
        for n in self.nodes:
            grid.setdefault((int(n.x // cell), int(n.y // cell)), []).append(n)
        pairs = []
        for (gx, gy), members in grid.items():
            for dx in (0, 1):
                for dy in (-1, 0, 1):
                    if dx == 0 and dy < 0:
                        continue
                    other = members if (dx, dy) == (0, 0) else grid.get((gx + dx, gy + dy), [])
                    for a in members:
                        for b in other:
                            if (dx, dy) == (0, 0) and b.nid <= a.nid:
                                continue
                            if math.hypot(a.x - b.x, a.y - b.y) <= self.cfg.ble_range:
                                pairs.append((a, b))
        return pairs

    # ------------------------------------------------------------ forwarding policy
    def _should_forward(self, a, b, bundle, density, contact_s):
        if bundle.msg_id in b.store or bundle.msg_id in b.acked or bundle.msg_id in self.delivered and b.acked:
            return False
        if self.protocol == "epidemic":
            return True
        if self.protocol == "spray_wait":
            return bundle.copies > 1 or b.gateway
        # gossip
        if b.gateway:
            return True
        if bundle.hops >= PRIORITY_TTL[bundle.priority]:
            return False
        if bundle.priority == "P2" and contact_s < self.cfg.burst_contact_s:
            return False
        p = PRIORITY_BASE_P[bundle.priority]
        p *= min(1.0, 3.0 / max(1, density))  # adaptive: dense neighbourhoods need fewer copies
        p *= 0.3 + 0.7 * b.battery  # relays with low battery are chosen less
        return self.rng.random() < p

    def _transfer(self, a, b, bundle, t):
        copy = Bundle(bundle.msg_id, bundle.priority, bundle.origin, bundle.created, bundle.hops + 1, bundle.copies)
        if self.protocol == "spray_wait" and not b.gateway:
            give = bundle.copies // 2
            bundle.copies -= give
            copy.copies = give
        b.store[bundle.msg_id] = copy
        a.energy += TX_COST
        b.energy += RX_COST
        a.battery = max(0.0, a.battery - 0.0005)
        self.transmissions += 1
        self.tx_by_priority[bundle.priority] += 1
        if b.gateway and bundle.msg_id not in self.delivered:
            self.delivered[bundle.msg_id] = t
            b.acked.add(bundle.msg_id)

    def _spread_acks(self, a, b):
        if not a.acked and not b.acked:
            return
        union = a.acked | b.acked
        for n in (a, b):
            n.acked |= union
            for mid in list(n.store):
                if mid in n.acked:
                    del n.store[mid]

    # ------------------------------------------------------------ main loop
    def run(self):
        c = self.cfg
        sched = list(self.schedule)
        contact_start = {}
        for t in range(c.duration):
            while sched and sched[0][0] <= t:
                _, b = sched.pop(0)
                self.messages[b.msg_id] = b
                self.nodes[b.origin].store[b.msg_id] = b
            self._move()
            for n in self.nodes:
                n.energy += IDLE_AWAKE_COST if self._awake(n, t) else IDLE_SLEEP_COST
            pairs = self._neighbours(t)
            density = {}
            for a, b in pairs:
                density[a.nid] = density.get(a.nid, 0) + 1
                density[b.nid] = density.get(b.nid, 0) + 1
            live = set()
            for a, b in pairs:
                key = (a.nid, b.nid)
                live.add(key)
                contact_start.setdefault(key, t)
                if not (self._awake(a, t) and self._awake(b, t)):
                    continue
                contact_s = t - contact_start[key]
                if self.protocol == "gossip":
                    self._spread_acks(a, b)
                for src, dst in ((a, b), (b, a)):
                    for bundle in sorted(list(src.store.values()), key=lambda x: x.priority):
                        if self._should_forward(src, dst, bundle, density.get(src.nid, 1), contact_s):
                            self._transfer(src, dst, bundle, t)
            for key in list(contact_start):
                if key not in live:
                    del contact_start[key]
        return self.metrics()

    def metrics(self):
        out = {"protocol": self.protocol, "seed": self.cfg.seed, "transmissions": self.transmissions}
        for pr in ("P0", "P1", "P2"):
            ids = [m for m, b in self.messages.items() if b.priority == pr]
            got = [m for m in ids if m in self.delivered]
            lat = [self.delivered[m] - self.messages[m].created for m in got]
            out[pr] = {
                "messages": len(ids),
                "delivery_ratio": round(len(got) / len(ids), 3) if ids else None,
                "median_latency_s": sorted(lat)[len(lat) // 2] if lat else None,
            }
        p0_delivered = sum(1 for m, b in self.messages.items() if b.priority == "P0" and m in self.delivered)
        out["tx_per_delivered_p0"] = round(self.tx_by_priority["P0"] / p0_delivered, 1) if p0_delivered else None
        energies = [n.energy for n in self.nodes if not n.gateway]
        out["mean_energy_per_node"] = round(sum(energies) / len(energies), 1)
        out["max_energy_per_node"] = round(max(energies), 1)
        return out
