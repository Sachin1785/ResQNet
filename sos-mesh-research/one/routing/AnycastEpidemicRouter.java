/*
 * "epidemic" (spec section 6) under the shared anycast rules of GatewayAnycastRouter: send every bundle
 * the peer lacks; the hop TTL (TTL_HOPS per priority) still applies. FIFO buffer.
 * ONE's own EpidemicRouter is unicast (single destination) and is not used for the comparison.
 */
package routing;

import core.Message;
import core.Settings;

public class AnycastEpidemicRouter extends GatewayAnycastRouter {

    public AnycastEpidemicRouter(Settings s) {
        super(s);
        bufferPolicy = BUF_FIFO;
    }

    protected AnycastEpidemicRouter(AnycastEpidemicRouter r) {
        super(r);
    }

    @Override
    public MessageRouter replicate() {
        return new AnycastEpidemicRouter(this);
    }

    @Override
    protected Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        return hopOk(m) ? tReplicate() : null;
    }
}
