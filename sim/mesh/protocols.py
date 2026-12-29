"""Forwarding protocols for the v2 simulator (spec section 6). Standard library only.

A protocol decides three things; everything else (store, ACK merge, lifetime, wake schedule,
radio, energy, delivery to gateways, TTL check) is shared machinery in `simulator.py`:

    init_bundle(b)                      ttl, lifetime and copy budget at creation
    order_key(b)                        transmission order within a contact (smaller first)
    relay(sim, src, dst, b, contact, contact_s, t) -> (copies_given, copies_kept) | None
                                        whether src forwards b to a NON-gateway peer dst; kept=0 moves custody
plus the attributes `buffer_policy` ("oldest" | "priority" | "maxprop"), `tracks_gw_score`
(maintain the spec 4.1 gateway score at contact start) and `memoizable` (decisions do not change
within a contact unless node state changes; lets the simulator skip re-scanning a store).

The simulator only calls `relay` after these shared checks passed: the bundle is not expired, the
peer does not hold it or know it delivered, the peer is not a gateway, and hop_count < ttl.

Protocols never see the global delivery record (enforced by tests): they use only node-local state
(store, delivered ids learnt through ACK merge, gateway score, battery, neighbour count).
"""
from sim.mesh import constants as K


def _prio_key(b):
    return (K.PRIORITY_RANK[b.priority], b.created_at, b.msg_id)


def _fifo_key(b):
    return (b.created_at, b.msg_id)


class Protocol:
    name = "base"
    buffer_policy = "oldest"
    tracks_gw_score = False
    memoizable = True

    def __init__(self, cfg, rng):
        self.cfg = cfg
        self.rng = rng
        if cfg.priority_aware_baselines and self.name not in ("resqnet", "gossip_v1"):
            self.order_key = _prio_key
            self.buffer_policy = "priority"

    def init_bundle(self, b):
        b.ttl = self.cfg.ttl_hops[b.priority]
        b.lifetime = self.cfg.lifetime_s[b.priority]
        b.copies = 1

    def order_key(self, b):
        return _fifo_key(b)

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        return None


class Epidemic(Protocol):
    """Send every bundle the peer lacks (TTL still applies)."""
    name = "epidemic"

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        return (b.copies, b.copies)


class FloodHop(Epidemic):
    """Epidemic with ttl = 5 for every priority (the old android-gatt app)."""
    name = "flood_hop"

    def init_bundle(self, b):
        super().init_bundle(b)
        b.ttl = self.cfg.flood_hop_ttl


class SprayWait(Protocol):
    """Binary spray-and-wait, L = 8 for every priority, then direct delivery to a gateway only."""
    name = "spray_wait"

    def init_bundle(self, b):
        super().init_bundle(b)
        b.copies = self.cfg.spray_wait_l

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        if b.copies > 1:
            give = b.copies // 2
            return (give, b.copies - give)
        return None


class Direct(Protocol):
    """Hand bundles only to a gateway (relay never happens)."""
    name = "direct"


class Prophet(Protocol):
    """PRoPHET with the spec 4.1 gateway score as delivery predictability; replicate if g_peer > g_self."""
    name = "prophet"
    tracks_gw_score = True

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        if sim.score(dst, t) > sim.score(src, t):
            return (b.copies, b.copies)
        return None


class MaxProp(Protocol):
    """MaxProp-style: replicate to any peer; send lowest hop count first, then lowest delivery cost
    (1 - gateway score; with a single destination class the cost is the same for every bundle a node
    holds, so it does not change the order); when full drop the highest hop count (then oldest)."""
    name = "maxprop"
    tracks_gw_score = True
    buffer_policy = "maxprop"

    def order_key(self, b):
        return (b.hop_count, b.created_at, b.msg_id)

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        return (b.copies, b.copies)


class GossipV1(Protocol):
    """v1 GossipEngine rules (docs/SOS_MESH.md), as in the v1 simulator: replicate with probability
    base(priority) * min(1, knee / neighbours) * (0.3 + 0.7 * peer_battery), redrawn every second;
    P2 only after BURST_CONTACT_S; highest priority first."""
    name = "gossip_v1"
    memoizable = False   # redraws every second, so a failed draw may pass later

    def order_key(self, b):
        return _prio_key(b)

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        cfg = self.cfg
        if b.priority == "P2" and contact_s < cfg.burst_contact_s:
            return None
        p = cfg.base_forward_p[b.priority]
        p *= min(1.0, cfg.density_knee / max(1, src.nbr))
        p *= 0.3 + 0.7 * max(0.0, min(1.0, dst.battery))
        if self.rng.random() < p:
            return (b.copies, b.copies)
        return None


class ResQNet(Protocol):
    """Protocol v2 (spec section 4) with the section 6.1 ablation switches."""
    name = "resqnet"

    def __init__(self, cfg, rng):
        super().__init__(cfg, rng)
        sw = cfg.switches
        self.sw_priorities = sw.get("priorities", True)
        self.sw_copy_budget = sw.get("copy_budget", True)
        self.sw_gateway_score = sw.get("gateway_score", True)
        self.sw_battery_roles = sw.get("battery_roles", True)
        self.sw_adaptive_density = sw.get("adaptive_density", True)
        self.buffer_policy = "priority" if sw.get("priority_buffer", True) else "oldest"
        self.tracks_gw_score = self.sw_gateway_score

    def init_bundle(self, b):
        cls = b.priority if self.sw_priorities else "P0"
        b.rp = cls
        b.ttl = self.cfg.ttl_hops[cls]
        b.lifetime = self.cfg.lifetime_s[cls]
        b.copies = self.cfg.copy_budget[cls]

    def order_key(self, b):
        return _prio_key(b)   # real priority even with `priorities` off

    def forward_p(self, src, dst, b):
        cfg = self.cfg
        p = cfg.base_forward_p[b.rp]                      # rule class (P0 when priorities off)
        if self.sw_adaptive_density and b.priority != "P0":   # exemption uses the real priority
            p *= min(1.0, cfg.density_knee / max(1, src.nbr))
        p *= 0.3 + 0.7 * max(0.0, min(1.0, dst.battery))
        return p

    def _decide(self, contact, src, b, p):
        key = (src.nid, b.msg_id)
        d = contact.decisions.get(key)
        if d is None:
            d = contact.decisions[key] = self.rng.random() < p
        return d

    def relay(self, sim, src, dst, b, contact, contact_s, t):
        cfg = self.cfg
        if self.sw_battery_roles:
            if dst.low:
                return None                       # LOW_BATTERY peers never relay
            if src.low and b.origin != src.nid:
                return None                       # LOW_BATTERY sender: own bundles only
        if b.priority == "P2" and contact_s < cfg.burst_contact_s:
            return None                           # burst rule uses the real priority
        if not self.sw_copy_budget:
            if self._decide(contact, src, b, self.forward_p(src, dst, b)):
                return (b.copies, b.copies)
            return None
        if b.copies > 1:                          # spray phase
            if not self._decide(contact, src, b, self.forward_p(src, dst, b)):
                return None
            give = b.copies // 2
            return (give, b.copies - give)
        if not self.sw_gateway_score:             # plain wait phase: gateways only
            return None
        # focus: peer's PRE-contact score vs this node's score AFTER this contact's update
        g_peer = contact.pre.get(dst.nid, sim.score(dst, t))
        g_self = contact.post.get(src.nid, sim.score(src, t))
        if g_peer >= g_self + cfg.focus_delta - 1e-9:
            return (1, 0)                         # custody moves
        return None


PROTOCOLS = {
    cls.name: cls
    for cls in (Epidemic, FloodHop, SprayWait, Prophet, MaxProp, Direct, GossipV1, ResQNet)
}


def make_protocol(name, cfg, rng):
    try:
        return PROTOCOLS[name](cfg, rng)
    except KeyError:
        raise ValueError(f"unknown protocol {name!r}; choose from {sorted(PROTOCOLS)}") from None
