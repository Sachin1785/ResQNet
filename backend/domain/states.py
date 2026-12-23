"""Single source of truth for every enum-like value shared by the backend and the UIs.

`scripts/gen_states_ts.py` turns this module into `lib/states.ts` for both Next apps,
so Python and TypeScript never drift. Edit here, then re-run the generator.
"""

ROLES = ("citizen", "responder", "dispatcher", "admin")
STAFF_ROLES = ("dispatcher", "admin")

SEVERITIES = ("low", "medium", "high", "critical")
SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

INCIDENT_TYPES = (
    "fire",
    "medical",
    "accident",
    "rescue",
    "security",
    "natural_disaster",
    "flood",
    "earthquake",
    "collapse",
    "hazmat",
    "general",
    "other",
)

INCIDENT_STATUSES = ("active", "pending_review", "resolved", "cancelled")
OPEN_INCIDENT_STATUSES = ("active", "pending_review")

TRUST_STATES = (
    "pending",
    "trusted",
    "unverified",
    "suspected_fraud",
    "dispatcher_confirmed",
)
DISPATCHABLE_TRUST_STATES = ("trusted", "dispatcher_confirmed")

PERSONNEL_STATUSES = ("available", "responding", "en-route", "on-scene", "off-duty")

ASSIGNMENT_STATES = (
    "dispatched",
    "accepted",
    "en_route",
    "on_scene",
    "completed",
    "declined",
    "cancelled",
)
ACTIVE_ASSIGNMENT_STATES = ("dispatched", "accepted", "en_route", "on_scene")
# States that "fill" an incident slot so the worker does not send another unit for it.
SLOT_FILLING_ASSIGNMENT_STATES = ACTIVE_ASSIGNMENT_STATES + ("completed",)

ASSIGNMENT_TRANSITIONS = {
    "dispatched": ("accepted", "declined", "en_route", "cancelled"),
    "accepted": ("en_route", "on_scene", "completed", "cancelled"),
    "en_route": ("on_scene", "completed", "cancelled"),
    "on_scene": ("completed", "cancelled"),
    "completed": (),
    "declined": (),
    "cancelled": (),
}

# Personnel.status that mirrors each assignment state.
ASSIGNMENT_TO_PERSONNEL_STATUS = {
    "dispatched": "responding",
    "accepted": "responding",
    "en_route": "en-route",
    "on_scene": "on-scene",
    "completed": "available",
    "declined": "available",
    "cancelled": "available",
}

VERIFICATION_VERDICTS = ("match", "mismatch", "abstain", "fraud", "error")

REPORT_SOURCES = ("web", "sms", "mesh", "voice", "iot_sensor", "dispatcher")

REPORT_EVENT_STATUSES = ("created", "merged", "duplicate", "needs_location", "rejected")

JOB_STATES = ("queued", "running", "done", "dead")

MESH_PRIORITIES = ("P0", "P1", "P2")
MESH_ACK_STATUSES = ("stored", "merged", "duplicate", "rejected")
