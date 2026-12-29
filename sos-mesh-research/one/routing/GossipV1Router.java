/*
 * "gossip_v1" (spec section 6): the v1 GossipEngine rules (docs/SOS_MESH.md and the old sim/mesh
 * simulator) on the shared anycast base: priority TTL and base probability, adaptive density factor,
 * battery factor, P2 burst rule, wake schedule, ACKs; no copy budget, no gateway-score focus phase,
 * no LOW_BATTERY roles, FIFO buffer. Implemented as ResQNetGossipRouter with those switches forced off.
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
        applySwitches();
    }

    @Override
    public MessageRouter replicate() {
        return new GossipV1Router(this);
    }
}
