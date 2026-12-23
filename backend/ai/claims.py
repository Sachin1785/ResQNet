"""Claim templates for the image-claim matcher, built from (type, description)."""
import re

TEMPLATES = {
    "fire": "a photo of a fire with flames or smoke",
    "medical": "a photo of an injured or unwell person needing medical help",
    "accident": "a photo of a road accident with damaged vehicles",
    "rescue": "a photo of people trapped and needing rescue",
    "security": "a photo of a crime or security incident",
    "natural_disaster": "a photo of damage from a natural disaster",
    "flood": "a photo of a flooded street or buildings",
    "earthquake": "a photo of earthquake damage to buildings",
    "collapse": "a photo of a collapsed building",
    "hazmat": "a photo of a chemical or gas leak hazard",
}
MAX_DESC_CLAIMS = 2


def build_claims(incident_type, description):
    claims = [TEMPLATES.get(incident_type, "a photo of an emergency incident")]
    if description:
        parts = [p.strip() for p in re.split(r"[.\n!?]+", description) if len(p.strip()) >= 12]
        claims += parts[:MAX_DESC_CLAIMS]
    return claims
