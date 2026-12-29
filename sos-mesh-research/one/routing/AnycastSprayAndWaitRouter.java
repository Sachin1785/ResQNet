/*
 * "spray_wait" (spec section 6): binary spray-and-wait with L = 8 copies for all priorities, then
 * direct delivery to a gateway only (gateway hand-off is done by GatewayAnycastRouter). The hop TTL per
 * priority still applies to relays. FIFO buffer.
 * Setting: AnycastSprayAndWaitRouter.copies (default 8).
 */
package routing;

import core.Message;
import core.Settings;

public class AnycastSprayAndWaitRouter extends GatewayAnycastRouter {

    private final int copies;

    public AnycastSprayAndWaitRouter(Settings s) {
        super(s);
        copies = (int) num(new Settings(getClass().getSimpleName()), null, "copies", 8);
        bufferPolicy = BUF_FIFO;
    }

    protected AnycastSprayAndWaitRouter(AnycastSprayAndWaitRouter r) {
        super(r);
        copies = r.copies;
    }

    @Override
    public MessageRouter replicate() {
        return new AnycastSprayAndWaitRouter(this);
    }

    @Override
    protected int initialCopies(int p) {
        return copies;
    }

    @Override
    protected Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        int c = copiesOf(m);
        if (c > 1 && hopOk(m)) {
            return tSpray(c / 2); // receiver gets floor(c/2), sender keeps ceil(c/2)
        }
        return null; // wait phase
    }
}
