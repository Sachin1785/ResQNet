/*
 * "maxprop" (spec section 6), MaxProp-style under anycast:
 *   - replicate every bundle the peer lacks (hop TTL per priority applies), never back to a node already
 *     on the bundle's path;
 *   - transmission order: hop count ascending, then estimated delivery cost (1 - gateway score of this
 *     node), then oldest created_at. Under anycast the cost is the same for every bundle held by one node,
 *     so in practice the order is hop count, then age;
 *   - when the store is full, drop the highest-cost bundle first; with equal per-node cost this is the
 *     highest hop count, then the oldest (GatewayAnycastRouter.BUF_MAXPROP);
 *   - delivery ACKs are the shared anti-packets of the base class.
 * This is not a full MaxProp (no meeting-probability vectors per destination, no adaptive hop threshold);
 * see README "Deviations".
 */
package routing;

import core.Message;
import core.Settings;

import java.util.Comparator;

public class AnycastMaxPropRouter extends GatewayAnycastRouter {

    public AnycastMaxPropRouter(Settings s) {
        super(s);
        bufferPolicy = BUF_MAXPROP;
    }

    protected AnycastMaxPropRouter(AnycastMaxPropRouter r) {
        super(r);
    }

    @Override
    public MessageRouter replicate() {
        return new AnycastMaxPropRouter(this);
    }

    @Override
    protected Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        if (!hopOk(m) || m.getHops().contains(peer.getHost())) {
            return null;
        }
        return tReplicate();
    }

    @Override
    protected Comparator<Message> sendOrder() {
        // Second key, estimated delivery cost = 1 - gateway score of this node, is the same for every
        // bundle held here under anycast, so it cannot change the order and is omitted.
        return new Comparator<Message>() {
            public int compare(Message a, Message b) {
                int c = Integer.compare(a.getHopCount(), b.getHopCount());
                if (c != 0) {
                    return c;
                }
                c = Double.compare(a.getCreationTime(), b.getCreationTime());
                return c != 0 ? c : a.getId().compareTo(b.getId());
            }
        };
    }
}
