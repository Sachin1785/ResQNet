/*
 * "prophet" (spec section 6): PRoPHET with the gateway score of spec 4.1 as the delivery predictability
 * for the destination class "any gateway". Replicate to a non-gateway peer iff g_peer > g_self (standard
 * PRoPHET forwarding strategy GRTR; the sender keeps its copy). Hop TTL per priority applies. FIFO buffer.
 * The score itself (aging, direct and transitive updates) lives in GatewayAnycastRouter so that all
 * protocols share identical score dynamics.
 */
package routing;

import core.Message;
import core.Settings;

public class AnycastProphetRouter extends GatewayAnycastRouter {

    public AnycastProphetRouter(Settings s) {
        super(s);
        bufferPolicy = BUF_FIFO;
    }

    protected AnycastProphetRouter(AnycastProphetRouter r) {
        super(r);
    }

    @Override
    public MessageRouter replicate() {
        return new AnycastProphetRouter(this);
    }

    @Override
    protected Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        if (!hopOk(m)) {
            return null;
        }
        return peer.agedScore(now) > agedScore(now) ? tReplicate() : null;
    }
}
