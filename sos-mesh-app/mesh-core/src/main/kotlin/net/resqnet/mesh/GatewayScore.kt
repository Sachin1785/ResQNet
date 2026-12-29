package net.resqnet.mesh

import kotlin.math.max
import kotlin.math.pow

/**
 * PRoPHET-style delivery predictability towards "any gateway" (SOS_MESH_PROTOCOL_V2 section 4.1).
 *
 * - Aging before every use: `g = g * GW_GAMMA ^ ((now - t) / GW_AGING_UNIT_S)` (real-valued exponent), `t = now`.
 * - Meeting a gateway: `g = g + (1 - g) * GW_P_INIT`.
 * - Meeting a non-gateway with score `gB` (its pre-contact value from its Hello):
 *   `g = max(g, g + (1 - g) * gB * GW_BETA)`.
 * - While [isGateway] returns true the value is 1.0. The stored value is also set to 1.0 at that moment,
 *   so a phone that loses its internet connection starts from 1.0 and ages down.
 * - With `gatewayScoreOn = false` the score is not tracked: [value] is 1.0 for a gateway, else 0.0.
 *
 * Not thread-safe by itself; calls are synchronized on the instance.
 *
 * @param initialValue persisted value to resume from (0..1).
 * @param initialTimeSeconds time [initialValue] was last aged; null = first use starts the clock.
 */
class GatewayScore(
    private val cfg: ProtocolConfig,
    private val isGateway: () -> Boolean,
    initialValue: Double = 0.0,
    initialTimeSeconds: Long? = null,
) {
    private var g: Double = initialValue.coerceIn(0.0, 1.0)
    private var t: Long? = initialTimeSeconds

    /** Stored (last aged) value, for persistence. */
    val storedValue: Double
        @Synchronized get() = g

    /** Time of the last aging, for persistence; null before first use. */
    val storedTimeSeconds: Long?
        @Synchronized get() = t

    /** Aged value at [nowSeconds] (also commits the aging, as the spec says "set gw_score_t = now"). */
    @Synchronized
    fun value(nowSeconds: Long): Double {
        if (isGateway()) {
            g = 1.0
            t = nowSeconds
            return 1.0
        }
        if (!cfg.gatewayScoreOn) return 0.0
        age(nowSeconds)
        return g
    }

    /**
     * Update on a contact (step 3 of 4.2). [peerScore] is the peer's pre-contact score from its Hello.
     * No-op for a gateway and when the score is switched off.
     */
    @Synchronized
    fun onContact(peerIsGateway: Boolean, peerScore: Double, nowSeconds: Long) {
        if (isGateway()) {
            g = 1.0
            t = nowSeconds
            return
        }
        if (!cfg.gatewayScoreOn) return
        age(nowSeconds)
        g = if (peerIsGateway) {
            g + (1.0 - g) * cfg.gwPInit
        } else {
            max(g, g + (1.0 - g) * peerScore.coerceIn(0.0, 1.0) * cfg.gwBeta)
        }
        g = g.coerceIn(0.0, 1.0)
    }

    private fun age(nowSeconds: Long) {
        val last = t
        if (last != null && nowSeconds > last && cfg.gwAgingUnitSeconds > 0) {
            g *= cfg.gwGamma.pow((nowSeconds - last).toDouble() / cfg.gwAgingUnitSeconds.toDouble())
        }
        if (last == null || nowSeconds > last) t = nowSeconds
    }
}
