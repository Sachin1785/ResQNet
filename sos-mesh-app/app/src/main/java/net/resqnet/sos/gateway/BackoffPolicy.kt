package net.resqnet.sos.gateway

import kotlin.random.Random

/**
 * Exponential backoff for upload retries while online: attempt 1 waits [baseMs], each further
 * attempt multiplies by [factor], capped at [maxMs]. Optional +/- [jitter] fraction spreads retries
 * of many gateways hitting the same server.
 */
class BackoffPolicy(
    val baseMs: Long = 10_000,
    val maxMs: Long = 15 * 60_000,
    val factor: Double = 2.0,
    val jitter: Double = 0.0,
    private val random: Random = Random.Default,
) {
    init {
        require(baseMs > 0 && maxMs >= baseMs && factor >= 1.0 && jitter in 0.0..1.0)
    }

    fun delayMs(attempt: Int): Long {
        if (attempt <= 0) return 0
        var d = baseMs.toDouble()
        for (i in 1 until attempt) {
            d *= factor
            if (d >= maxMs) break
        }
        val capped = d.coerceAtMost(maxMs.toDouble())
        val j = if (jitter > 0) 1.0 + (random.nextDouble() * 2 - 1) * jitter else 1.0
        return (capped * j).toLong().coerceIn(1, maxMs)
    }
}
