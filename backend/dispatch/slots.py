"""Team composition (slots) per incident type and severity, torch-free.

Mirrors resqnet-module2/resqnet/core/slots.py (agency 0=police, 1=fire, 2=medical) so the
worker can dispatch without importing torch. `tests/test_dispatch.py` asserts the two tables
stay identical whenever module2 is importable.
"""

AGENCY_REQUIREMENTS = {
    "fire": {"critical": {1: 2, 2: 1}, "high": {1: 1, 2: 1}, "medium": {1: 1}, "low": {1: 1}},
    "medical": {"critical": {2: 2}, "high": {2: 1}, "medium": {2: 1}, "low": {2: 1}},
    "accident": {"critical": {0: 1, 2: 2}, "high": {0: 1, 2: 1}, "medium": {0: 1, 2: 1}, "low": {0: 1}},
    "natural_disaster": {"critical": {0: 1, 1: 1, 2: 1}, "high": {1: 1, 2: 1}, "medium": {0: 1}, "low": {0: 1}},
    "other": {"critical": {0: 1, 2: 1}, "high": {0: 1}, "medium": {0: 1}, "low": {0: 1}},
}

# Backend incident types -> the canonical types the allocator was designed for.
CANONICAL_TYPE = {
    "fire": "fire",
    "hazmat": "fire",
    "rescue": "natural_disaster",
    "medical": "medical",
    "accident": "accident",
    "natural_disaster": "natural_disaster",
    "flood": "natural_disaster",
    "earthquake": "natural_disaster",
    "collapse": "natural_disaster",
    "security": "other",
    "general": "other",
    "other": "other",
}


def role_to_agency(role):
    r = (role or "").lower()
    if "police" in r or "officer" in r or "law" in r:
        return 0
    if "fire" in r or "hazmat" in r:
        return 1
    return 2


def canonical_type(incident_type):
    return CANONICAL_TYPE.get((incident_type or "other").lower(), "other")


def target_team(incident_type, severity):
    reqs = AGENCY_REQUIREMENTS[canonical_type(incident_type)]
    return dict(reqs.get(severity, reqs["low"]))


def open_slots(target, assigned_agencies):
    slots = dict(target)
    for a in assigned_agencies:
        if a in slots:
            slots[a] = max(0, slots[a] - 1)
    return slots
