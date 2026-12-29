/*
 * ResQNet SOS mesh protocol v2 (docs/SOS_MESH_PROTOCOL_V2.md, method name "resqnet").
 *
 * Implements sections 4.1-4.7 on top of GatewayAnycastRouter, which provides the parts shared with the
 * baselines (anycast delivery to any gateway, ACK merge 4.2, gateway score 4.1, wake schedule 4.7,
 * lifetime expiry, energy/battery). This class adds:
 *   4.3 who may receive what (LOW_BATTERY roles, P2 burst rule, hop TTL),
 *   4.4 copy budget (spray and focus),
 *   4.5 forwarding probability (density and battery factors, P0 exempt from density),
 *   4.6 priority-aware buffer.
 *
 * Ablation switches (spec 6.1), all default true, settings keys under "ResQNetGossipRouter.":
 *   priorities, copyBudget, gatewayScore, priorityBuffer, batteryRoles, adaptiveDensity, dutyCycle, acks
 * (dutyCycle and acks are read by the base class with the same namespace precedence.)
 * Constants (spec 2) use the GatewayAnycast keys and can be overridden here too, e.g.
 *   ResQNetGossipRouter.copyBudgets = 32, 8, 4
 */
package routing;

import core.Message;
import core.Settings;

import java.util.Comparator;

public class ResQNetGossipRouter extends GatewayAnycastRouter {

    protected boolean priorities;
    protected boolean copyBudget;
    protected boolean gatewayScore;
    protected boolean priorityBuffer;
    protected boolean batteryRoles;
    protected boolean adaptiveDensity;
    /**
     * gossip_v1 forwarding draw (set by GossipV1Router): redrawn whenever the bundle is considered (every
     * tick), and the density factor applies to P0 too, as the v1 GossipEngine and the Python simulator's
     * gossip_v1. false (resqnet, spec 4.5): drawn once per bundle per contact, P0 exempt from density.
     */
    protected boolean v1Draws = false;

    public ResQNetGossipRouter(Settings s) {
        super(s);
        Settings own = new Settings(getClass().getSimpleName());
        Settings shared = new Settings(NS);
        priorities = bool(own, shared, "priorities", true);
        copyBudget = bool(own, shared, "copyBudget", true);
        gatewayScore = bool(own, shared, "gatewayScore", true);
        priorityBuffer = bool(own, shared, "priorityBuffer", true);
        batteryRoles = bool(own, shared, "batteryRoles", true);
        adaptiveDensity = bool(own, shared, "adaptiveDensity", true);
        applySwitches();
    }

    protected ResQNetGossipRouter(ResQNetGossipRouter r) {
        super(r);
        priorities = r.priorities;
        copyBudget = r.copyBudget;
        gatewayScore = r.gatewayScore;
        priorityBuffer = r.priorityBuffer;
        batteryRoles = r.batteryRoles;
        adaptiveDensity = r.adaptiveDensity;
        v1Draws = r.v1Draws;
        applySwitches();
    }

    /** Called after switches change (constructors, GossipV1Router). */
    protected final void applySwitches() {
        bufferPolicy = priorityBuffer ? BUF_PRIORITY : BUF_FIFO;
    }

    @Override
    public MessageRouter replicate() {
        return new ResQNetGossipRouter(this);
    }

    /** Spec 4.2 step 4: highest (real) priority first, then oldest created_at, whatever priorityOrder says. */
    @Override
    protected Comparator<Message> sendOrder() {
        return priorityThenOldest();
    }

    /**
     * priorities off: TTL, lifetime, copy budget and base probability use P0's values. The P0 density
     * exemption, P2 burst rule, transfer order and eviction order keep the real priority.
     */
    @Override
    protected int effPriority(Message m) {
        return priorities ? priorityOf(m) : 0;
    }

    @Override
    public boolean isLowBattery() {
        return batteryRoles && super.isLowBattery();
    }

    @Override
    protected Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        int p = effPriority(m);    // parameter class (TTL/lifetime/copies/base probability)
        int real = priorityOf(m); // density exemption, burst rule
        // 4.3 roles (gateway peers never reach this method)
        if (isLowBattery()) {
            if (m.getFrom() != getHost()) {
                return null; // LOW_BATTERY sender: only bundles it originated
            }
            if (peer.isLowBattery()) {
                return null; // ... and only to NORMAL peers
            }
        }
        if (peer.isLowBattery()) {
            return null; // never make a LOW_BATTERY node relay
        }
        if (!hopOk(m)) {
            return null;
        }
        if (real == 2 && now - cs.start < cfg.burstContactS) {
            return null; // P2 only in a long enough contact
        }
        if (!copyBudget) {
            return draw(m, peer, cs, p, real) ? tReplicate() : null;
        }
        int c = copiesOf(m);
        if (c > 1) { // spray phase
            return draw(m, peer, cs, p, real) ? tSpray(c / 2) : null;
        }
        // focus phase (c == 1)
        if (!gatewayScore) {
            return null; // plain spray-and-wait: wait for a gateway
        }
        // peer's PRE-contact score vs this node's score AFTER this contact's update, tolerance 1e-9
        if (cs.peerPreScore >= cs.selfPostScore + cfg.focusDelta - 1e-9) {
            return tFocus();
        }
        return null;
    }

    /** Spec 4.5, drawn once per bundle per contact (gossip_v1: redrawn every time, see v1Draws). */
    private boolean draw(Message m, GatewayAnycastRouter peer, ContactState cs, int p, int real) {
        if (!v1Draws) {
            Boolean d = cs.draws.get(m.getId());
            if (d != null) {
                return d;
            }
        }
        double prob = cfg.baseForwardP[p];
        if (adaptiveDensity && (v1Draws || real != 0)) {
            prob *= Math.min(1.0, cfg.densityKnee / (double) Math.max(1, neighbourCount()));
        }
        prob *= 0.3 + 0.7 * peer.battery();
        boolean ok = rng.nextDouble() < prob;
        if (!v1Draws) {
            cs.draws.put(m.getId(), ok);
        }
        return ok;
    }
}
