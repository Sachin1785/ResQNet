/*
 * "flood_hop" (spec section 6): epidemic with ttl = 5 for all priorities, which is what the old
 * android-gatt app did. Same idea as the original v0 SosMeshRouter (hop-bounded epidemic), but under the
 * shared anycast/ACK/store/energy rules so it is comparable with the other protocols.
 * Setting: AnycastFloodHopRouter.ttl (default 5).
 */
package routing;

import core.Settings;

public class AnycastFloodHopRouter extends AnycastEpidemicRouter {

    private final int ttl;

    public AnycastFloodHopRouter(Settings s) {
        super(s);
        ttl = (int) num(new Settings(getClass().getSimpleName()), null, "ttl", 5);
    }

    protected AnycastFloodHopRouter(AnycastFloodHopRouter r) {
        super(r);
        ttl = r.ttl;
    }

    @Override
    public MessageRouter replicate() {
        return new AnycastFloodHopRouter(this);
    }

    @Override
    protected int ttlFor(int p) {
        return ttl;
    }
}
