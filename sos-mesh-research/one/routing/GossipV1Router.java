/*
 * "gossip_v1" (spec section 6): the v1 GossipEngine rules (docs/SOS_MESH.md and the old sim/mesh
 * simulator) on the shared anycast base: priority TTL and base probability, adaptive density factor,
 * battery factor (also on P0), P2 burst rule, wake schedule, ACKs, P0-first send order; probability redrawn
 * every tick (not once per contact); no copy budget, no gateway-score focus phase, no LOW_BATTERY roles,
 * FIFO buffer. Implemented as ResQNetGossipRouter with those switches forced off and v1Draws on, matching
 * the Python simulator's gossip_v1 (sim/mesh/protocols.py GossipV1).
 * Remaining switches can still be set under "GossipV1Router." (e.g. GossipV1Router.dutyCycle = false).
 */
package routing;

import core.Settings;

public class GossipV1Router extends ResQNetGossipRouter {

    public GossipV1Router(Settings s) {
        super(s);
        forceV1();
    }

    protected GossipV1Router(GossipV1Router r) {
        super(r);
        forceV1();
    }

    private void forceV1() {
        copyBudget = false;
        gatewayScore = false;
        priorityBuffer = false;
        batteryRoles = false;
        v1Draws = true;
        applySwitches();
    }

    @Override
    public MessageRouter replicate() {
        return new GossipV1Router(this);
    }
}
