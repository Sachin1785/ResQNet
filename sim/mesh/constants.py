"""Constants of docs/SOS_MESH_PROTOCOL_V2.md (section 2 and section 7), same names as the spec.

Everything here is a default. `simulator.Config` copies these into per-run fields so sweeps can vary
them without touching this module. Standard library only.
"""

PRIORITIES = ("P0", "P1", "P2")
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2}  # lower rank = more important

# Section 2
TTL_HOPS = {"P0": 12, "P1": 6, "P2": 3}
LIFETIME_S = {"P0": 21600, "P1": 10800, "P2": 3600}
COPY_BUDGET = {"P0": 32, "P1": 8, "P2": 4}
BASE_FORWARD_P = {"P0": 1.0, "P1": 0.6, "P2": 0.3}
DENSITY_KNEE = 3
BATTERY_RELAY_MIN = 0.20
BURST_CONTACT_S = 30
GW_P_INIT = 0.75
GW_BETA = 0.25
GW_GAMMA = 0.98
GW_AGING_UNIT_S = 30
FOCUS_DELTA = 0.10
BUFFER_CAPACITY = 200
ACK_CACHE = 2000
DUTY_PERIOD_S = 10
DUTY_CYCLE = 0.3

# Section 5: a phone reads at most this many recent delivered ids from a peer (ACKS characteristic).
ACK_EXCHANGE_MAX = 256

# Section 6 variant constants
FLOOD_HOP_TTL = 5          # flood_hop: ttl = 5 for every priority
SPRAY_WAIT_L = 8           # spray_wait: L = 8 for every priority

# Section 7: energy model (units)
TX_COST = 1.0
RX_COST = 0.4
AWAKE_COST_PER_S = 0.02
SLEEP_COST_PER_S = 0.002
BATTERY_CAPACITY = 400.0
BATTERY_INIT_RANGE = (0.2, 1.0)
LIFETIME_DEAD_FRACTIONS = (0.10, 0.50)

# Section 6.1 ablation switches (all on by default)
SWITCHES = (
    "priorities",
    "copy_budget",
    "gateway_score",
    "priority_buffer",
    "battery_roles",
    "adaptive_density",
    "duty_cycle",
    "acks",
)
# Switches that act on the shared machinery and therefore apply to every protocol (spec section 6).
SHARED_SWITCHES = ("duty_cycle", "acks")

# Drop causes (section 7) plus two simulator-only causes.
DROP_CAUSES = ("evicted", "expired", "rejected_full", "dead")
