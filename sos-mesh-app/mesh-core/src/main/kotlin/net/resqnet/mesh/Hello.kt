package net.resqnet.mesh

/**
 * What a node tells a peer at contact start (SOS_MESH_PROTOCOL_V2 sections 4.2 step 1 and 5).
 * Encode/decode with [Wire.encodeHello] / [Wire.decodeHello].
 *
 * @property nodeId this node's id. Must equal the `originDeviceId` this node writes into the bundles it
 *   creates: the LOW_BATTERY rule "send only bundles it originated" compares the two.
 * @property battery 0..1.
 * @property lowBattery the LOW_BATTERY role (section 3); build it with [ProtocolConfig.isLowBattery].
 * @property gwScore gateway score at contact start (aged), 1.0 for a gateway.
 * @property offer Bloom summary of the bundle ids this node holds.
 * @property recentDelivered up to 64 recently delivered ids (anti-packets).
 */
data class Hello(
    val nodeId: String,
    val battery: Double,
    val isGateway: Boolean,
    val lowBattery: Boolean,
    val gwScore: Double,
    val offer: OfferHash,
    val recentDelivered: List<String>,
    val protocol: Protocol,
)
