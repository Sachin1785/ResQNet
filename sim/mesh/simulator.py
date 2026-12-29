"""Discrete-time DTN simulator for the ResQNet SOS mesh, protocol v2 (docs/SOS_MESH_PROTOCOL_V2.md).

Standard library only (CI runs the tests with no third-party packages besides pytest).

World
    `n_nodes` phones; nodes 0..n_gateways-1 are gateways (stationary by default), the others walk
    (random waypoint, or shortest paths on a WKT street map). One step = 1 s. Two alive nodes within
    `ble_range` metres are in contact; a contact has a start time and lasts while they stay in range.
    Bundles move only while both ends are awake (wake schedule, spec 4.7), at most `link_capacity`
    bundles per second per link (both directions share it), so congestion is real.

Shared machinery (every protocol, spec section 6)
    store with `buffer_capacity`, ACK merge at contact start and whenever a side learns new delivered
    ids (spec 4.2 step 2), lifetime expiry, wake schedule, energy model and battery depletion (spec 7).
    Protocols only decide what to forward to a non-gateway peer and in which order; a gateway peer
    always gets every bundle it lacks (spec 4.3). See `sim/mesh/protocols.py`.

Fairness
    Nothing on the forwarding path reads the global record of deliveries (`DeliveryLedger`); it is used
    only for metrics. The v1 simulator's oracle can be switched back on with `legacy_oracle=True`
    (see README "Reproducing the v1 numbers").

Randomness
    One `random.Random(seed)` per run; four child streams are drawn from it in a fixed order
    (initial state, mobility, traffic, protocol), so mobility, traffic and initial batteries are
    identical for every protocol with the same seed (common random numbers for paired tests).
"""
import math
import os
import random
import time
from dataclasses import asdict, dataclass, field, fields
from itertools import islice

from sim.mesh import constants as K
from sim.mesh.mobility import MapMovement, RandomWaypoint, StreetGraph

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INF = float("inf")


def _d(x):
    return field(default_factory=lambda: dict(x))


@dataclass
class Config:
    # ---- protocol and run
    protocol: str = "resqnet"
    seed: int = 1
    duration: int = 3600
    # ---- world
    n_nodes: int = 120                 # including gateways
    width: float = 2000.0              # ignored for mobility="map" (map extent is used)
    height: float = 2000.0
    mobility: str = "rwp"              # rwp | map
    map_file: str = "sim/maps/mumbai.wkt"
    speed: tuple = (0.5, 1.6)          # m/s, drawn per leg
    pause: tuple = (0.0, 0.0)          # s, drawn after each leg
    # ---- radio
    ble_range: float = 60.0
    link_capacity: float = 1.0         # bundles per second per link (both directions); 0 = unlimited
    node_capacity: float = 0.0         # bundles per second per node (tx + rx); 0 = unlimited
    # ---- gateways
    n_gateways: int = 4
    gateway_mobility: str = "stationary"   # stationary | mobile
    gateway_positions: list = None     # [[x, y], ...] for stationary gateways; None = random
    gateway_powered: bool = True       # gateways do not deplete their battery
    # ---- traffic
    n_messages: int = 60
    priority_mix: tuple = (0.5, 0.3, 0.2)   # P0, P1, P2
    p0_fraction: float = None          # if set: priority_mix = (p, 0.6(1-p), 0.4(1-p))
    gen_window: tuple = (0.0, 0.5)     # messages are created uniformly in this fraction of duration
    # ---- protocol constants (spec section 2)
    ttl_hops: dict = _d(K.TTL_HOPS)
    lifetime_s: dict = _d(K.LIFETIME_S)
    copy_budget: dict = _d(K.COPY_BUDGET)
    base_forward_p: dict = _d(K.BASE_FORWARD_P)
    density_knee: int = K.DENSITY_KNEE
    battery_relay_min: float = K.BATTERY_RELAY_MIN
    burst_contact_s: int = K.BURST_CONTACT_S
    gw_p_init: float = K.GW_P_INIT
    gw_beta: float = K.GW_BETA
    gw_gamma: float = K.GW_GAMMA
    gw_aging_unit_s: int = K.GW_AGING_UNIT_S
    focus_delta: float = K.FOCUS_DELTA
    buffer_capacity: int = K.BUFFER_CAPACITY   # 0 = unlimited
    ack_cache: int = K.ACK_CACHE
    ack_exchange_max: int = K.ACK_EXCHANGE_MAX  # 0 = whole delivered set
    duty_period_s: int = K.DUTY_PERIOD_S
    duty_cycle: float = K.DUTY_CYCLE
    # spec 4.7: a node carrying a P0 stays awake. Sensitivity control only (experiment sensitivity_p0_awake):
    # False lets P0 carriers sleep like idle nodes, to show how much of the energy gap comes from this rule.
    p0_keeps_awake: bool = True
    flood_hop_ttl: int = K.FLOOD_HOP_TTL
    spray_wait_l: int = K.SPRAY_WAIT_L
    # ---- energy (spec section 7)
    tx_cost: float = K.TX_COST
    rx_cost: float = K.RX_COST
    awake_cost: float = K.AWAKE_COST_PER_S
    sleep_cost: float = K.SLEEP_COST_PER_S
    battery_capacity: float = K.BATTERY_CAPACITY
    battery_init: tuple = K.BATTERY_INIT_RANGE
    battery_scale: float = 1.0         # initial battery = U(battery_init) * battery_scale
    # ---- switches (spec 6.1); duty_cycle and acks apply to every protocol, the rest to resqnet
    switches: dict = field(default_factory=lambda: {s: True for s in K.SWITCHES})
    priority_aware_baselines: bool = False   # baselines also send P0 first and use the priority buffer
    legacy_oracle: bool = False        # v1 behaviour: oracle check + ACKs/duty cycle only for gossip_v1
    # ---- bookkeeping
    occupancy_sample_s: int = 60
    purge_interval_s: int = 10
    record_latencies: bool = False

    # Fields that do not change simulated behaviour (excluded from config hashes).
    OUTPUT_ONLY = ("record_latencies",)

    @classmethod
    def from_dict(cls, d):
        known = {f.name: f for f in fields(cls)}
        base = cls()
        kw = {}
        for k, v in (d or {}).items():
            if k not in known:
                raise ValueError(f"unknown config key {k!r}")
            default = getattr(base, k)
            if isinstance(default, dict) and isinstance(v, dict):
                v = {**default, **v}
            elif isinstance(default, tuple) and isinstance(v, list):
                v = tuple(v)
            kw[k] = v
        cfg = cls(**kw)
        unknown = set(cfg.switches) - set(K.SWITCHES)
        if unknown:
            raise ValueError(f"unknown switches {sorted(unknown)}")
        return cfg

    def to_dict(self):
        out = asdict(self)
        for k, v in out.items():
            if isinstance(v, tuple):
                out[k] = list(v)
        return out

    def effective_priority_mix(self):
        if self.p0_fraction is not None:
            p = float(self.p0_fraction)
            return (p, 0.6 * (1 - p), 0.4 * (1 - p))
        return tuple(self.priority_mix)


class Bundle:
    __slots__ = ("msg_id", "priority", "rp", "origin", "created_at", "hop_count", "ttl", "copies", "lifetime")

    def __init__(self, msg_id, priority, origin, created_at):
        self.msg_id = msg_id
        self.priority = priority   # true class, for metrics
        self.rp = priority         # class for TTL/lifetime/copies/base probability (P0 when `priorities` is off)
        self.origin = origin
        self.created_at = created_at
        self.hop_count = 0
        self.ttl = K.TTL_HOPS[priority]
        self.copies = 1
        self.lifetime = K.LIFETIME_S[priority]

    def clone(self):
        b = Bundle.__new__(Bundle)
        for s in Bundle.__slots__:
            setattr(b, s, getattr(self, s))
        return b

    def __repr__(self):
        return f"Bundle({self.msg_id},{self.priority},hop={self.hop_count},copies={self.copies})"


class Node:
    __slots__ = ("nid", "is_gateway", "alive", "battery", "energy", "store", "delivered", "p0_count",
                 "gw_score", "gw_t", "ver", "ack_ver", "phase", "death_t", "low", "nbr", "budget",
                 "_order")

    def __init__(self, nid, is_gateway, battery, phase):
        self.nid = nid
        self.is_gateway = is_gateway
        self.alive = True
        self.battery = battery
        self.energy = 0.0
        self.store = {}          # msg_id -> Bundle
        self.delivered = {}      # ordered set of msg_ids known delivered (anti-packets)
        self.p0_count = 0        # bundles in store whose rule class is P0
        self.gw_score = 1.0 if is_gateway else 0.0
        self.gw_t = 0
        self.ver = 0             # bumps on any change that can make new bundles eligible
        self.ack_ver = 0
        self.phase = phase
        self.death_t = None
        self.low = False         # LOW_BATTERY role
        self.nbr = 0             # alive neighbours in range this step
        self.budget = 0.0        # node_capacity budget used this step
        self._order = (None, ())

    def role(self):
        return "LOW_BATTERY" if self.low else "NORMAL"


class Contact:
    __slots__ = ("start", "last", "hello", "credit", "decisions", "ack_vers", "exhausted", "turn", "done",
                 "pre", "post")

    def __init__(self, t):
        self.start = t
        self.last = t
        self.hello = False
        self.credit = 0.0
        self.decisions = {}     # (src nid, msg_id) -> bool, "draw once per bundle per contact"
        self.ack_vers = None
        self.exhausted = {}     # src nid -> (src.ver, dst.ver, burst flag) when nothing was eligible
        self.turn = 0
        self.done = set()       # (src nid, msg_id) already transmitted in this contact: never resent
        self.pre = {}           # nid -> gateway score before this contact's update (spec 4.1)
        self.post = {}          # nid -> gateway score right after this contact's update


class DeliveryLedger:
    """Global truth about deliveries. Metrics only; forwarding code must not read it (see tests)."""

    def __init__(self):
        self._first = {}        # msg_id -> (t, hops, gateway nid)
        self.duplicates = 0
        self.oracle_reads = 0

    def record(self, msg_id, t, hops, gw):
        if msg_id in self._first:
            self.duplicates += 1
            return False
        self._first[msg_id] = (t, hops, gw)
        return True

    def knows(self, msg_id):
        """Only for legacy_oracle=True (the v1 simulator's oracle)."""
        self.oracle_reads += 1
        return msg_id in self._first

    def items(self):
        return self._first.items()

    def __len__(self):
        return len(self._first)


_GRAPH_CACHE = {}


def load_graph(path):
    p = path if os.path.isabs(path) else os.path.join(REPO_ROOT, path)
    if p not in _GRAPH_CACHE:
        if not os.path.exists(p):
            raise FileNotFoundError(f"map file {p} not found; build it with sim/maps/build_osm_wkt.py")
        _GRAPH_CACHE[p] = StreetGraph.from_file(p)
    return _GRAPH_CACHE[p]


class Simulation:
    def __init__(self, cfg=None, protocol=None):
        from sim.mesh.protocols import make_protocol  # local import: protocols imports this module

        self.cfg = cfg = cfg or Config()
        if protocol is not None:
            cfg.protocol = protocol
        if cfg.n_gateways >= cfg.n_nodes:
            raise ValueError("need at least one non-gateway node")
        master = random.Random(cfg.seed)
        init_rng, mob_rng, traffic_rng, proto_rng = (random.Random(master.getrandbits(64)) for _ in range(4))
        self.rng = proto_rng
        self.proto = make_protocol(cfg.protocol, cfg, proto_rng)
        self.legacy = bool(cfg.legacy_oracle)
        legacy_only_v1 = self.legacy and cfg.protocol != "gossip_v1"
        self.acks_on = cfg.switches.get("acks", True) and not legacy_only_v1
        self.duty_on = cfg.switches.get("duty_cycle", True) and not legacy_only_v1

        # ---- nodes
        lo, hi = cfg.battery_init
        self.nodes = []
        for i in range(cfg.n_nodes):
            bat = min(1.0, max(0.0, init_rng.uniform(lo, hi) * cfg.battery_scale))
            self.nodes.append(Node(i, i < cfg.n_gateways, bat, init_rng.randrange(max(1, cfg.duty_period_s))))
        for n in self.nodes:
            n.low = (not n.is_gateway) and n.battery < cfg.battery_relay_min

        # ---- mobility
        stationary = {}
        if cfg.gateway_mobility == "stationary":
            graph = load_graph(cfg.map_file) if cfg.mobility == "map" else None
            for g in range(cfg.n_gateways):
                if cfg.gateway_positions and g < len(cfg.gateway_positions):
                    stationary[g] = tuple(cfg.gateway_positions[g])
                elif graph is not None:
                    stationary[g] = graph.points[init_rng.randrange(len(graph.points))]
                else:
                    stationary[g] = (init_rng.uniform(0, cfg.width), init_rng.uniform(0, cfg.height))
        if cfg.mobility == "rwp":
            self.mob = RandomWaypoint(cfg.n_nodes, cfg.width, cfg.height, cfg.speed, cfg.pause, mob_rng, stationary)
        elif cfg.mobility == "map":
            self.mob = MapMovement(cfg.n_nodes, load_graph(cfg.map_file), cfg.speed, cfg.pause, mob_rng, stationary)
        else:
            raise ValueError(f"unknown mobility {cfg.mobility!r}")

        # ---- traffic
        mix = cfg.effective_priority_mix()
        w0, w1 = cfg.gen_window
        times = sorted(int(traffic_rng.uniform(w0 * cfg.duration, w1 * cfg.duration)) for _ in range(cfg.n_messages))
        self.schedule = []
        for k, t in enumerate(times):
            pr = traffic_rng.choices(K.PRIORITIES, weights=mix)[0]
            origin = traffic_rng.randrange(cfg.n_gateways, cfg.n_nodes)
            self.schedule.append((t, k, pr, origin))

        # ---- state and counters
        self.t = 0
        self._sched_i = 0
        self.ledger = DeliveryLedger()
        self.messages = {}            # msg_id -> (priority, created_at, origin)
        self.contacts = {}            # (i, j) i < j -> Contact
        self.contact_durations = []
        self.n_contacts = 0
        self.hellos = 0
        self.tx = 0
        self.tx_by_pr = dict.fromkeys(K.PRIORITIES, 0)
        self.drops = {c: dict.fromkeys(K.PRIORITIES, 0) for c in K.DROP_CAUSES}
        self.ack_removed = 0
        self.origin_dead = 0
        self.occ_samples = []
        self.on_transmit = None       # test hook: f(sim, src, dst, bundle_as_sent, t)
        self.on_drop = None           # test hook: f(sim, node, bundle, cause, incoming)
        self.wall_time_s = 0.0

    # ------------------------------------------------------------------ node helpers
    def score(self, n, t):
        """Aged gateway score (spec 4.1)."""
        if n.is_gateway:
            return 1.0
        if t != n.gw_t:
            n.gw_score *= self.cfg.gw_gamma ** ((t - n.gw_t) / self.cfg.gw_aging_unit_s)
            n.gw_t = t
        return n.gw_score

    def spend(self, n, e):
        n.energy += e
        if not (n.is_gateway and self.cfg.gateway_powered):
            n.battery -= e / self.cfg.battery_capacity

    def awake(self, n, t):
        if not n.alive:
            return False
        if not self.duty_on or n.is_gateway or (n.p0_count > 0 and self.cfg.p0_keeps_awake):   # real priority
            return True
        c = self.cfg
        on = max(1, int(math.floor(c.duty_period_s * c.duty_cycle * (0.5 + 0.5 * max(0.0, n.battery)))))
        return (t + n.phase) % c.duty_period_s < on

    def _store_add(self, n, b):
        n.store[b.msg_id] = b
        if b.priority == "P0":
            n.p0_count += 1
        n.ver += 1

    def _store_remove(self, n, mid):
        b = n.store.pop(mid)
        if b.priority == "P0":
            n.p0_count -= 1
        n.ver += 1
        return b

    def _drop(self, n, b, cause, incoming=None):
        self.drops[cause][b.priority] += 1
        if self.on_drop:
            self.on_drop(self, n, b, cause, incoming)

    def _purge_expired(self, n, t):
        for mid in [m for m, b in n.store.items() if t - b.created_at >= b.lifetime]:
            self._drop(n, self._store_remove(n, mid), "expired")

    def ordered(self, n):
        ver, lst = n._order
        if ver != n.ver:
            lst = sorted(n.store.values(), key=self.proto.order_key)
            n._order = (n.ver, lst)
        return lst

    # ------------------------------------------------------------------ buffer (spec 4.6 and baselines)
    def admit(self, n, b, t):
        """Store `b` at node `n` if the buffer policy allows. Returns True if stored."""
        cap = self.cfg.buffer_capacity
        if cap and len(n.store) >= cap:
            self._purge_expired(n, t)
        if not cap or len(n.store) < cap:
            self._store_add(n, b)
            return True
        policy = self.proto.buffer_policy
        if policy == "priority":
            victim = max(n.store.values(), key=lambda x: (K.PRIORITY_RANK[x.priority], -x.created_at, -x.msg_id))
            ok = K.PRIORITY_RANK[victim.priority] >= K.PRIORITY_RANK[b.priority]
        elif policy == "maxprop":
            key = lambda x: (x.hop_count, -x.created_at, -x.msg_id)  # noqa: E731  highest cost first
            victim = max(n.store.values(), key=key)
            ok = key(victim) > key(b)
        else:  # "oldest": drop the oldest bundle (the incoming one if it is the oldest)
            key = lambda x: (x.created_at, x.msg_id)  # noqa: E731
            victim = min(n.store.values(), key=key)
            ok = key(victim) < key(b)
        if not ok:
            self._drop(n, b, "rejected_full", b)
            return False
        self._drop(n, self._store_remove(n, victim.msg_id), "evicted", b)
        self._store_add(n, b)
        return True

    # ------------------------------------------------------------------ ACKs (spec 4.2 step 2)
    def _recent(self, n):
        k = self.cfg.ack_exchange_max
        return list(islice(reversed(n.delivered), k)) if k else list(reversed(n.delivered))

    def _absorb(self, n, ids_newest_first):
        changed = False
        for mid in reversed(ids_newest_first):
            if mid in n.delivered:
                continue
            n.delivered[mid] = None
            changed = True
            if mid in n.store:
                self._store_remove(n, mid)
                self.ack_removed += 1
        while len(n.delivered) > self.cfg.ack_cache:
            del n.delivered[next(iter(n.delivered))]
        if changed:
            n.ack_ver += 1
            n.ver += 1

    def ack_merge(self, a, b):
        ra, rb = self._recent(a), self._recent(b)
        self._absorb(a, rb)
        self._absorb(b, ra)

    def mark_delivered(self, n, mid):
        if mid not in n.delivered:
            n.delivered[mid] = None
            while len(n.delivered) > self.cfg.ack_cache:
                del n.delivered[next(iter(n.delivered))]
            n.ack_ver += 1
            n.ver += 1

    # ------------------------------------------------------------------ contact procedure (spec 4.2)
    def _hello(self, a, b, c, t):
        self.hellos += 1
        c.hello = True
        if self.acks_on:
            self.ack_merge(a, b)
        if self.proto.tracks_gw_score:
            ga, gb = self.score(a, t), self.score(b, t)   # pre-contact values, both aged
            cfg = self.cfg
            c.pre = {a.nid: ga, b.nid: gb}
            for n, peer, g_self, g_peer in ((a, b, ga, gb), (b, a, gb, ga)):
                if n.is_gateway:
                    continue
                if peer.is_gateway:
                    n.gw_score = g_self + (1 - g_self) * cfg.gw_p_init
                else:
                    n.gw_score = max(g_self, g_self + (1 - g_self) * g_peer * cfg.gw_beta)
                n.ver += 1
            c.post = {a.nid: self.score(a, t), b.nid: self.score(b, t)}
        c.ack_vers = (a.ack_ver, b.ack_ver)

    def candidates(self, src, dst, c, t):
        """Yield (bundle, copies_given, copies_kept) for src -> dst in send order (spec 4.3-4.5)."""
        if src.is_gateway:
            return
        proto = self.proto
        contact_s = t - c.start
        ledger = self.ledger
        for b in self.ordered(src):
            mid = b.msg_id
            if src.store.get(mid) is not b:
                continue
            if t - b.created_at >= b.lifetime:
                continue
            if mid in dst.store or mid in dst.delivered or mid in src.delivered:
                continue
            if (src.nid, mid) in c.done:
                continue
            if self.legacy and ledger.knows(mid) and dst.delivered:
                continue   # v1 oracle, reproduced on purpose; off by default
            if dst.is_gateway:
                yield b, b.copies, b.copies   # delivery; sender keeps its copies until the ACK
                continue
            if b.hop_count >= b.ttl:
                continue
            d = proto.relay(self, src, dst, b, c, contact_s, t)
            if d is not None:
                yield b, d[0], d[1]

    def transmit(self, src, dst, b, give, keep, t):
        """One bundle transmission src -> dst. Returns True if the receiver stored/uploaded it."""
        cfg = self.cfg
        self.tx += 1
        self.tx_by_pr[b.priority] += 1
        self.spend(src, cfg.tx_cost)
        self.spend(dst, cfg.rx_cost)
        if cfg.node_capacity:
            src.budget += 1
            dst.budget += 1
        sent = b.clone()
        sent.hop_count = b.hop_count + 1
        sent.copies = max(1, give)
        if self.on_transmit:
            self.on_transmit(self, src, dst, sent, t)
        if dst.is_gateway:
            self.ledger.record(b.msg_id, t, sent.hop_count, dst.nid)
            self.mark_delivered(dst, b.msg_id)   # upload succeeded (spec 4.2 step 5)
            return True
        if not self.admit(dst, sent, t):
            return False
        if keep <= 0:
            self._store_remove(src, b.msg_id)   # custody moved (focus phase)
        elif keep != b.copies:
            b.copies = keep
            src.ver += 1
        return True

    def _exchange(self, a, b, c, t):
        cfg = self.cfg
        cap = cfg.link_capacity
        if cap and cap > 0:
            c.credit += cap
        else:
            c.credit = INF
        burst = (t - c.start) >= cfg.burst_contact_s
        memo = self.proto.memoizable
        gens = []
        for src, dst in ((a, b), (b, a)):
            key = (src.ver, dst.ver, burst)
            if memo and c.exhausted.get(src.nid) == key:
                gens.append(None)
            else:
                gens.append(self.candidates(src, dst, c, t))
        pair = ((a, b), (b, a))
        turn = c.turn
        c.turn ^= 1
        ncap = cfg.node_capacity
        while c.credit >= 1 and (gens[0] is not None or gens[1] is not None):
            k = turn if gens[turn] is not None else 1 - turn
            turn = 1 - turn
            src, dst = pair[k]
            if ncap and (src.budget >= ncap or dst.budget >= ncap):
                gens[k] = None
                continue
            item = next(gens[k], None)
            if item is None:
                gens[k] = None
                c.exhausted[src.nid] = (src.ver, dst.ver, burst)
                continue
            bnd, give, keep = item
            c.done.add((src.nid, bnd.msg_id))
            self.transmit(src, dst, bnd, give, keep, t)
            if c.credit != INF:
                c.credit -= 1
        if c.credit != INF:
            # carry only fractional progress: an idle second must not let the next one send extra
            c.credit = min(c.credit, 1.0) if cap < 1 else c.credit - math.floor(c.credit)

    def exchange(self, i, j, t=None):
        """Run one second of contact between nodes i and j (helper for tests and notebooks)."""
        t = self.t if t is None else t
        key = (min(i, j), max(i, j))
        c = self.contacts.get(key)
        if c is None:
            c = self.contacts[key] = Contact(t)
        a, b = self.nodes[key[0]], self.nodes[key[1]]
        if not c.hello:
            self._hello(a, b, c, t)
        self._exchange(a, b, c, t)
        return c

    # ------------------------------------------------------------------ main loop
    def _pairs(self):
        r = self.cfg.ble_range
        r2 = r * r
        xs, ys = self.mob.xs, self.mob.ys
        grid = {}
        for n in self.nodes:
            if n.alive:
                grid.setdefault((int(xs[n.nid] // r), int(ys[n.nid] // r)), []).append(n.nid)
        pairs = []
        for (gx, gy), members in grid.items():
            for dx, dy in ((0, 0), (1, -1), (1, 0), (1, 1), (0, 1)):
                other = members if dx == 0 and dy == 0 else grid.get((gx + dx, gy + dy))
                if not other:
                    continue
                same = dx == 0 and dy == 0
                for i in members:
                    xi, yi = xs[i], ys[i]
                    for j in other:
                        if same and j <= i:
                            continue
                        ddx, ddy = xs[j] - xi, ys[j] - yi
                        if ddx * ddx + ddy * ddy <= r2:
                            pairs.append((i, j) if i < j else (j, i))
        pairs.sort()
        return pairs

    def _create(self, t, k, pr, origin):
        self.messages[k] = (pr, t, origin)
        n = self.nodes[origin]
        if not n.alive:
            self.origin_dead += 1
            return
        b = Bundle(k, pr, origin, t)
        self.proto.init_bundle(b)
        self.admit(n, b, t)

    def step(self, t):
        cfg = self.cfg
        nodes = self.nodes
        self.t = t
        while self._sched_i < len(self.schedule) and self.schedule[self._sched_i][0] <= t:
            _, k, pr, origin = self.schedule[self._sched_i]
            self._sched_i += 1
            self._create(t, k, pr, origin)
        if cfg.purge_interval_s and t % cfg.purge_interval_s == 0:
            for n in nodes:
                if n.store:
                    self._purge_expired(n, t)
        self.mob.step(1.0)
        awake = [self.awake(n, t) for n in nodes]
        for n in nodes:
            if n.alive:
                self.spend(n, cfg.awake_cost if awake[n.nid] else cfg.sleep_cost)
            n.nbr = 0
            n.budget = 0.0
        pairs = self._pairs()
        for i, j in pairs:
            nodes[i].nbr += 1
            nodes[j].nbr += 1
        live = set(pairs)
        for key in [k for k in self.contacts if k not in live]:
            c = self.contacts.pop(key)
            self.contact_durations.append(c.last - c.start + 1)
        for key in pairs:
            c = self.contacts.get(key)
            if c is None:
                c = self.contacts[key] = Contact(t)
                self.n_contacts += 1
            c.last = t
            i, j = key
            if not (awake[i] and awake[j]):
                continue
            a, b = nodes[i], nodes[j]
            if not c.hello:
                self._hello(a, b, c, t)
            elif self.acks_on and c.ack_vers != (a.ack_ver, b.ack_ver):
                self.ack_merge(a, b)
                c.ack_vers = (a.ack_ver, b.ack_ver)
            self._exchange(a, b, c, t)
        # battery, death, roles
        relay_min = cfg.battery_relay_min
        for n in nodes:
            if not n.alive:
                continue
            if n.battery <= 0.0 and not (n.is_gateway and cfg.gateway_powered):
                n.alive = False
                n.battery = 0.0
                n.death_t = t
                for mid in list(n.store):
                    self._drop(n, self._store_remove(n, mid), "dead")
                continue
            low = (not n.is_gateway) and n.battery < relay_min
            if low != n.low:
                n.low = low
                n.ver += 1
        if cfg.occupancy_sample_s and t % cfg.occupancy_sample_s == 0:
            alive = [len(n.store) for n in nodes if n.alive and not n.is_gateway]
            if alive:
                self.occ_samples.append(sum(alive) / len(alive))

    def run(self):
        t0 = time.perf_counter()
        self._sched_i = 0
        for t in range(self.cfg.duration):
            self.step(t)
        for c in self.contacts.values():
            self.contact_durations.append(c.last - c.start + 1)
        self.wall_time_s = time.perf_counter() - t0
        return self.metrics()

    # ------------------------------------------------------------------ metrics (spec section 7)
    def latency_records(self):
        rows = []
        first = dict(self.ledger.items())
        for mid, (pr, created, _origin) in sorted(self.messages.items()):
            d = first.get(mid)
            rows.append({"msg_id": mid, "priority": pr, "created_s": created,
                         "delivered_s": d[0] if d else None, "latency_s": d[0] - created if d else None,
                         "hops": d[1] if d else None})
        return rows

    def metrics(self):
        cfg = self.cfg
        out = {}
        first = dict(self.ledger.items())
        lat = {p: [] for p in K.PRIORITIES}
        hops = {p: [] for p in K.PRIORITIES}
        created = dict.fromkeys(K.PRIORITIES, 0)
        for mid, (pr, c_t, _o) in self.messages.items():
            created[pr] += 1
            if mid in first:
                lat[pr].append(first[mid][0] - c_t)
                hops[pr].append(first[mid][1])
        all_lat = sorted(x for p in K.PRIORITIES for x in lat[p])
        all_hops = [x for p in K.PRIORITIES for x in hops[p]]
        n_created = sum(created.values())
        n_deliv = len(all_lat)
        out["created"] = n_created
        out["delivered"] = n_deliv
        if n_created:
            out["delivery_ratio"] = n_deliv / n_created
        for p in K.PRIORITIES:
            s = p.lower()
            out[f"created_{s}"] = created[p]
            out[f"delivered_{s}"] = len(lat[p])
            if created[p]:
                out[f"delivery_ratio_{s}"] = len(lat[p]) / created[p]
            _lat_stats(out, sorted(lat[p]), "_" + s)
        _lat_stats(out, all_lat, "")
        # Censoring-aware latency over ALL created bundles (undelivered ones count as censored at the run end),
        # so a protocol cannot look faster by delivering fewer, easier bundles. Use these for comparisons.
        cens = {p: [] for p in K.PRIORITIES}
        for mid, (pr, c_t, _o) in self.messages.items():
            cens[pr].append((c_t, first[mid][0] - c_t if mid in first else None))
        _censored_lat_stats(out, [x for p in K.PRIORITIES for x in cens[p]], "", cfg.duration)
        for p in K.PRIORITIES:
            _censored_lat_stats(out, cens[p], "_" + p.lower(), cfg.duration)
        if all_hops:
            out["hops_mean"] = sum(all_hops) / len(all_hops)
        if hops["P0"]:
            out["hops_mean_p0"] = sum(hops["P0"]) / len(hops["P0"])
        out["transmissions"] = self.tx
        out["transmissions_p0"] = self.tx_by_pr["P0"]
        if n_deliv:
            out["tx_per_delivered"] = self.tx / n_deliv
        if lat["P0"]:
            out["tx_per_delivered_p0"] = self.tx_by_pr["P0"] / len(lat["P0"])
        out["duplicate_deliveries"] = self.ledger.duplicates
        phones = [n for n in self.nodes if not n.is_gateway]
        energies = [n.energy for n in phones]
        out["energy_mean_per_node"] = sum(energies) / len(energies)
        out["energy_max_per_node"] = max(energies)
        if n_deliv:
            out["energy_per_delivered"] = sum(energies) / n_deliv
        out["battery_mean_end"] = sum(max(0.0, n.battery) for n in phones) / len(phones)
        deaths = sorted(n.death_t for n in phones if n.death_t is not None)
        out["dead_fraction_end"] = len(deaths) / len(phones)
        for frac in K.LIFETIME_DEAD_FRACTIONS:
            need = max(1, math.ceil(frac * len(phones)))
            tag = f"lifetime_{int(round(frac * 100))}"
            if len(deaths) >= need:
                out[f"{tag}_s"] = deaths[need - 1]
                out[f"{tag}_censored"] = 0
            else:
                out[f"{tag}_s"] = cfg.duration
                out[f"{tag}_censored"] = 1
        if self.occ_samples:
            occ = sum(self.occ_samples) / len(self.occ_samples)
            out["buffer_occupancy_mean"] = occ
            if cfg.buffer_capacity:
                out["buffer_occupancy_frac"] = occ / cfg.buffer_capacity
        for cause in K.DROP_CAUSES:
            out[f"drops_{cause}"] = sum(self.drops[cause].values())
        for cause in ("evicted", "expired", "rejected_full"):
            out[f"drops_{cause}_p0"] = self.drops[cause]["P0"]
        out["ack_removed"] = self.ack_removed
        out["origin_dead"] = self.origin_dead
        out["contacts"] = self.n_contacts
        if self.contact_durations:
            out["contact_duration_mean_s"] = sum(self.contact_durations) / len(self.contact_durations)
        out["hellos"] = self.hellos
        out["wall_time_s"] = self.wall_time_s
        return out


def _quantile(sorted_vals, q):
    """Linear-interpolation quantile (same as numpy's default)."""
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _censored_lat_stats(out, items, suffix, duration):
    """items: (created_t, latency or None) for every created bundle of a class.

    latency_rmean_s : restricted mean latency; an undelivered bundle contributes its remaining run time
                      (duration - created_t), i.e. it is censored at the end of the run.
    latency_t50_s   : time after creation by which half of the CREATED bundles were delivered; if fewer than
                      half were delivered it is set to the longest possible horizon and latency_t50_censored = 1.
    """
    if not items:
        return
    vals = [lat if lat is not None else max(0.0, duration - c_t) for c_t, lat in items]
    out[f"latency_rmean_s{suffix}"] = sum(vals) / len(vals)
    lats = sorted(lat for _c, lat in items if lat is not None)
    need = max(1, math.ceil(0.5 * len(items)))
    if len(lats) >= need:
        out[f"latency_t50_s{suffix}"] = lats[need - 1]
        out[f"latency_t50_censored{suffix}"] = 0
    else:
        out[f"latency_t50_s{suffix}"] = float(duration)
        out[f"latency_t50_censored{suffix}"] = 1


def _lat_stats(out, sorted_lat, suffix):
    if not sorted_lat:
        return
    out[f"latency_median_s{suffix}"] = _quantile(sorted_lat, 0.5)
    out[f"latency_p90_s{suffix}"] = _quantile(sorted_lat, 0.9)
    out[f"latency_mean_s{suffix}"] = sum(sorted_lat) / len(sorted_lat)


# Metrics present in every run (others are omitted when undefined, e.g. latency with no deliveries).
ALWAYS_METRICS = (
    "created", "delivered", "created_p0", "created_p1", "created_p2", "delivered_p0", "delivered_p1",
    "delivered_p2", "transmissions", "transmissions_p0", "duplicate_deliveries", "energy_mean_per_node",
    "energy_max_per_node", "battery_mean_end", "dead_fraction_end", "lifetime_10_s", "lifetime_50_s",
    "lifetime_10_censored", "lifetime_50_censored", "drops_evicted", "drops_expired", "drops_rejected_full",
    "drops_dead", "drops_evicted_p0", "drops_expired_p0", "drops_rejected_full_p0", "ack_removed",
    "origin_dead", "contacts", "hellos", "wall_time_s",
)


def run(cfg=None, **overrides):
    """Convenience: run one simulation. `overrides` are Config fields."""
    if cfg is None:
        cfg = Config.from_dict(overrides)
    sim = Simulation(cfg)
    m = sim.run()
    return m, sim
