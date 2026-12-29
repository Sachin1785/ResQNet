package net.resqnet.mesh

import java.util.Locale

/**
 * Forwarding protocols the app can run in field trials (SOS_MESH_PROTOCOL_V2 section 6).
 * `prophet`, `maxprop`, `direct` and `gossip_v1` exist only in the simulators.
 */
enum class Protocol {
    RESQNET,
    EPIDEMIC,
    SPRAY_WAIT,
    FLOOD_HOP;

    /** Lower-case name used in the Hello JSON and in field logs (`resqnet`, `epidemic`, `spray_wait`, `flood_hop`). */
    val wireName: String get() = name.lowercase(Locale.ROOT)

    companion object {
        /** Inverse of [wireName], case-insensitive; null for an unknown name. */
        fun fromWire(name: String): Protocol? = entries.firstOrNull { it.name.equals(name.trim(), ignoreCase = true) }
    }
}

/**
 * Section 2 constants and section 6.1 ablation switches.
 *
 * The first block of parameters is exactly the section 8 API. The parameters after `acks` are
 * extensions (constants of section 2 that section 8 does not list); they all default to the spec values.
 *
 * Scope of the switches:
 * - `acks` and `dutyCycleOn` apply to every protocol (section 6: all variants share ACK merge and the
 *   wake schedule).
 * - All other switches only change [Protocol.RESQNET]. The variants never use LOW_BATTERY roles, the
 *   gateway score, the P2 burst rule, the density factor, or the priority-aware buffer (they use the
 *   plain drop-oldest buffer).
 * - `priorities = false` changes exactly the four per-priority parameters named in section 6.1 (TTL,
 *   lifetime, copy budget, base probability) to P0's values. Rules that test the class itself (P0 density
 *   exemption, P2 burst rule, transfer order, buffer eviction order, wake schedule "carries a P0") keep
 *   using the bundle's real priority.
 */
data class ProtocolConfig(
    val protocol: Protocol = Protocol.RESQNET,
    val copyBudget: Map<Priority, Int> = mapOf(Priority.P0 to 32, Priority.P1 to 8, Priority.P2 to 4),
    val lifetimeSeconds: Map<Priority, Long> = mapOf(Priority.P0 to 21600L, Priority.P1 to 10800L, Priority.P2 to 3600L),
    val bufferCapacity: Int = 200,
    val batteryRelayMin: Double = 0.20,
    val focusDelta: Double = 0.10,
    val gwPInit: Double = 0.75,
    val gwBeta: Double = 0.25,
    val gwGamma: Double = 0.98,
    val gwAgingUnitSeconds: Long = 30,
    val densityKnee: Int = 3,
    val burstContactSeconds: Int = 30,
    val priorities: Boolean = true,
    val copyBudgetOn: Boolean = true,
    val gatewayScoreOn: Boolean = true,
    val priorityBuffer: Boolean = true,
    val batteryRoles: Boolean = true,
    val adaptiveDensity: Boolean = true,
    val dutyCycleOn: Boolean = true,
    val acks: Boolean = true,
    // ---- extensions (section 2 constants not listed in section 8) ----
    /** `TTL_HOPS`. */
    val ttlHops: Map<Priority, Int> = mapOf(Priority.P0 to 12, Priority.P1 to 6, Priority.P2 to 3),
    /** `BASE_FORWARD_P`. */
    val baseForwardP: Map<Priority, Double> = mapOf(Priority.P0 to 1.0, Priority.P1 to 0.6, Priority.P2 to 0.3),
    /** `ACK_CACHE`: delivered ids kept per node. */
    val ackCache: Int = 2000,
    /** `DUTY_PERIOD_S`. */
    val dutyPeriodSeconds: Int = 10,
    /** `DUTY_CYCLE`. */
    val dutyCycle: Double = 0.3,
    /** `L` of the `spray_wait` variant (all priorities). */
    val sprayWaitCopies: Int = 8,
    /** TTL of the `flood_hop` variant (all priorities). */
    val floodHopTtl: Int = 5,
    /** Max delivered ids carried in a Hello (section 5: up to 64). */
    val helloDeliveredMax: Int = 64,
    /** Max delivered ids served on the ACKS characteristic (section 5: up to 256). */
    val acksCharacteristicMax: Int = 256,
) {
    private val isResqnet: Boolean get() = protocol == Protocol.RESQNET

    /** Class whose per-priority parameters apply: P0 for everything when `priorities` is off (RESQNET only). */
    fun parameterClass(p: Priority): Priority = if (isResqnet && !priorities) Priority.P0 else p

    /** TTL (hops) given to a new bundle of priority [p]. */
    fun ttlFor(p: Priority): Int = when (protocol) {
        Protocol.FLOOD_HOP -> floodHopTtl
        else -> parameterClass(p).let { c -> ttlHops[c] ?: c.ttlHops }
    }

    /** TTL used when deciding whether [b] may still be relayed. Same as [ttlFor] where the protocol fixes it, else the bundle's own `ttl`. */
    fun effectiveTtl(b: Bundle): Int = when {
        protocol == Protocol.FLOOD_HOP -> floodHopTtl
        isResqnet && !priorities -> ttlFor(Priority.P0)
        else -> b.ttl
    }

    /** `LIFETIME_S` for priority [p]. */
    fun lifetimeFor(p: Priority): Long = parameterClass(p).let { c -> lifetimeSeconds[c] ?: c.lifetimeSeconds }

    /** Copy budget `L` a new bundle starts with. EPIDEMIC / FLOOD_HOP do not use copies (1). */
    fun initialCopies(p: Priority): Int = when (protocol) {
        Protocol.RESQNET -> parameterClass(p).let { c -> copyBudget[c] ?: c.copyBudget }
        Protocol.SPRAY_WAIT -> sprayWaitCopies
        Protocol.EPIDEMIC, Protocol.FLOOD_HOP -> 1
    }

    /** `BASE_FORWARD_P` for priority [p] (RESQNET). */
    fun baseProbability(p: Priority): Double = parameterClass(p).let { c -> baseForwardP[c] ?: c.baseForwardProbability }

    /** Lifetime expiry of spec 4.3 (`now - created_at >= LIFETIME_S`). */
    fun isExpired(b: Bundle, nowSeconds: Long): Boolean = b.lifetimeExpired(nowSeconds, lifetimeFor(b.priority))

    /** True when the LOW_BATTERY role is in force (RESQNET with `batteryRoles`). */
    val batteryRolesActive: Boolean get() = isResqnet && batteryRoles

    /** Role rule of section 3: LOW_BATTERY iff battery < BATTERY_RELAY_MIN and not a gateway (and roles are on). */
    fun isLowBattery(battery: Double, isGateway: Boolean): Boolean = batteryRolesActive && !isGateway && battery < batteryRelayMin

    /** Priority-aware eviction (4.6) in force; otherwise the store evicts the oldest bundle. */
    val usesPriorityBuffer: Boolean get() = isResqnet && priorityBuffer

    /** Gateway score is tracked and used by the focus phase (RESQNET with `gatewayScoreOn`). */
    val gatewayScoreActive: Boolean get() = isResqnet && gatewayScoreOn

    companion object {
        /** Default configuration for [protocol] (all switches on). */
        fun forProtocol(protocol: Protocol): ProtocolConfig = ProtocolConfig(protocol = protocol)
    }
}
