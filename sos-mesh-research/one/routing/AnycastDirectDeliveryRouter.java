/*
 * "direct" (spec section 6): the origin hands its bundles only to a gateway (done by
 * GatewayAnycastRouter); nothing is ever relayed through other phones. FIFO buffer.
 */
package routing;

import core.Message;
import core.Settings;

public class AnycastDirectDeliveryRouter extends GatewayAnycastRouter {

    public AnycastDirectDeliveryRouter(Settings s) {
        super(s);
        bufferPolicy = BUF_FIFO;
    }

    protected AnycastDirectDeliveryRouter(AnycastDirectDeliveryRouter r) {
        super(r);
    }

    @Override
    public MessageRouter replicate() {
        return new AnycastDirectDeliveryRouter(this);
    }

    @Override
    protected Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        return null;
    }
}
