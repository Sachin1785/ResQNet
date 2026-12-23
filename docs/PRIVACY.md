# Privacy and data handling

What ResQNet stores, where it is sent, and how long it is kept. Keep this in sync with the code;
`scripts/retention.py` implements the retention rules.

## Data map

| Data | Where stored | Who can see it | Sent to third parties |
|---|---|---|---|
| Account (username, name, email, phone, password hash) | `users` | the user; admins (`/auth/users`) | no |
| Report text, type, severity, location | `incidents`, `report_events` | dispatch, responders; citizens see trusted active incidents without reporter identity | photo + text to Gemini when verification runs |
| Reporter phone (SMS) | `incidents.reporter_phone`, `report_events.reporter_key` | dispatch only (masked for the reporter, hidden for responders) | Twilio (inherent to SMS) |
| Photos / video | `uploads/` (EXIF and GPS stripped), `attachments` (sha256, perceptual hash, EXIF summary: make, model, software, date) | dispatch, responders, the reporter; served via signed, expiring URLs | Gemini (photo) when verification runs |
| Voice conversation | not stored, except the transcript inside the created incident's description | dispatch, responders | Gemini (text), ElevenLabs (bot replies, not the caller's audio) |
| Free-text location for SMS | `report_events.payload_json` | dispatch | Nominatim (OpenStreetMap geocoder) |
| Responder GPS | `personnel.lat/lng` (last position, written at most every 30 s) | dispatch; teammates on the same incident | no |
| Mesh bundles | `mesh_bundles` | dispatch | no |
| IoT readings | `iot_sensors.db` | dispatch | no |

## Retention (scripts/retention.py, run nightly)

* `reporter_phone` cleared 30 days after an incident is resolved or cancelled
  (`RETENTION_PHONE_DAYS`); `report_events.reporter_key` for phones is replaced by a short hash so
  corroboration history survives without the number.
* Photos/videos deleted 90 days after resolution (`RETENTION_MEDIA_DAYS`), except incidents flagged
  `suspected_fraud`, which are kept as evidence until a dispatcher clears them.
* Database backups (`docker-compose` `backup` service) keep 14 days.

## Consent and notices

* The citizen report screen and the registration screen state that reports, location and photos go
  to dispatch, that photos may be checked by an automated verification service, and that false
  reports may be investigated. Registration requires ticking the notice.
* OpenStreetMap attribution is shown on every map.

## Open items (owner decision needed)

* **Gemini data use (Q-11).** Confirm whether the Gemini API tier in use may use inputs for model
  improvement. If it can, either move to a tier that does not, or extend the notice text accordingly.
* **DisasterVQA licence (Q-4).** The matcher's training data licence must be confirmed before any
  commercial use; record the outcome in `ml/matcher/model_card.md`.
* Production deployments under the Indian DPDP Act 2023 need a named grievance officer and a
  documented purpose for each data category above.
