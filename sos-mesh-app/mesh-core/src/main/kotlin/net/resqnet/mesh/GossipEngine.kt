package net.resqnet.mesh

import kotlin.math.max
import kotlin.math.min
import kotlin.random.Random

/** Local radio context a forwarding decision depends on. */
data class LinkContext(
    val neighbourCount: Int,
    val peerBattery: Double, // 0..1, from the peer's advertisement
    val peerIsGateway: Boolean,
    val contactSeconds: Int,
)

/**
 * Forwarding policy, identical to the `gossip` protocol in sim/mesh/simulator.py so field
 * behaviour can be compared with simulation:
 *  - priority sets TTL (hops) and base probability
 *  - AdaptiveFlooding (FADLS-style): probability shrinks as local density grows
 *  - RelayPrioritization (Drypp-style): low-battery peers are chosen less often
 *  - P2 bulk only moves during a long contact (WiFi Direct burst window)
 *  - a gateway always gets everything
 */
class GossipEngine(
    private val random: Random = Random.Default,
    private val densityKnee: Int = 3,
    private val burstContactSeconds: Int = 30,
) {
    fun forwardProbability(bundle: Bundle, link: LinkContext): Double {
        if (link.peerIsGateway) return 1.0
        if (bundle.expired()) return 0.0
        if (bundle.priority == Priority.P2 && link.contactSeconds < burstContactSeconds) return 0.0
        var p = bundle.priority.baseForwardProbability
        p *= min(1.0, densityKnee.toDouble() / max(1, link.neighbourCount))
        p *= 0.3 + 0.7 * link.peerBattery.coerceIn(0.0, 1.0)
        return p
    }

    fun shouldForward(bundle: Bundle, link: LinkContext): Boolean = random.nextDouble() < forwardProbability(bundle, link)

    /** Which of the peer's missing bundles to send now, in order. */
    fun select(store: BundleStore, peerOffer: OfferHash, link: LinkContext): List<Bundle> =
        missingFor(store, peerOffer).filter { store.ackTier(it.msgId) != AckTier.GATEWAY && shouldForward(it, link) }
}

/**
 * WakeScheduler policy (TP-LW): duty-cycle the radio, but never sleep while carrying a P0.
 * Returns how many seconds of every `periodSeconds` the radio should be awake.
 */
fun awakeSeconds(battery: Double, carryingP0: Boolean, isGateway: Boolean, periodSeconds: Int = 10, dutyCycle: Double = 0.3): Int {
    if (carryingP0 || isGateway) return periodSeconds
    return max(1, (periodSeconds * dutyCycle * (0.5 + 0.5 * battery.coerceIn(0.0, 1.0))).toInt())
}
