package net.resqnet.mesh

/**
 * Wake schedule of SOS_MESH_PROTOCOL_V2 section 4.7, configured from [ProtocolConfig]
 * (`dutyPeriodSeconds`, `dutyCycle`, `dutyCycleOn`).
 *
 * Per period of `DUTY_PERIOD_S` seconds a node is awake the whole period if it carries a P0 or is a
 * gateway, otherwise `max(1, floor(DUTY_PERIOD_S * DUTY_CYCLE * (0.5 + 0.5 * battery)))` seconds.
 * With `dutyCycleOn = false` a node is always awake. The legacy top-level [awakeSeconds] computes the
 * same formula from explicit parameters.
 */
object WakeSchedule {
    /** Awake seconds per period. */
    fun awakeSeconds(cfg: ProtocolConfig, battery: Double, carryingP0: Boolean, isGateway: Boolean): Int {
        if (!cfg.dutyCycleOn) return cfg.dutyPeriodSeconds
        return net.resqnet.mesh.awakeSeconds(battery, carryingP0, isGateway, cfg.dutyPeriodSeconds, cfg.dutyCycle)
    }

    /**
     * Whether the radio should be on at [nowSeconds]: awake for the first [awakeSeconds] of each period.
     * [phaseSeconds] shifts the period start. With 0 every phone uses wall-clock aligned periods, which
     * maximises the overlap of neighbours' awake windows (two nodes exchange only while both are awake).
     */
    fun isAwake(cfg: ProtocolConfig, battery: Double, carryingP0: Boolean, isGateway: Boolean, nowSeconds: Long, phaseSeconds: Int = 0): Boolean {
        val period = cfg.dutyPeriodSeconds
        if (period <= 0) return true
        val pos = Math.floorMod(nowSeconds + phaseSeconds, period.toLong())
        return pos < awakeSeconds(cfg, battery, carryingP0, isGateway)
    }

    /** Seconds from [nowSeconds] until the next wake-up (0 if awake now). */
    fun secondsUntilAwake(cfg: ProtocolConfig, battery: Double, carryingP0: Boolean, isGateway: Boolean, nowSeconds: Long, phaseSeconds: Int = 0): Long {
        val period = cfg.dutyPeriodSeconds
        if (period <= 0 || isAwake(cfg, battery, carryingP0, isGateway, nowSeconds, phaseSeconds)) return 0
        val pos = Math.floorMod(nowSeconds + phaseSeconds, period.toLong())
        return period - pos
    }
}
