"""Voice dispatcher bot ("Arya").

* Gemini and ElevenLabs clients are created lazily, so missing keys never crash app start.
* `POST /voice-bot/finalize` turns the finished conversation into a real report: Gemini
  extracts {type, severity, location, victims}, the browser supplies GPS, and the report goes
  through `ingest_report(source="voice")`. Before this, callers were told "your report has been
  recorded" but no incident was ever created.
"""
import base64
import logging
import os

from flask import Blueprint, jsonify, request

from auth.decorators import ANY, current_user, require_auth
from config import Config
from extensions import limiter
from services.ingest import IngestValidationError, ingest_report
from utils.ai_utils import ai_handler

log = logging.getLogger(__name__)
voice_bot_bp = Blueprint("voice_bot", __name__)
VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "EXAVITQu4vr4xnSDxMaL")
_el = {"client": None}

SYSTEM_PROMPT = """
You are Arya, the ResQNet Emergency Dispatcher.
Understand the caller's emergency, gather the details needed, and give one relevant safety tip.
- Ask ONE short follow-up question at a time; never ask for something already given.
- Collect: what happened, where (landmark/area), how many people are hurt.
- If the user says exactly "START_DISPATCH_SESSION", greet them and ask what the emergency is.
- When you have enough, give ONE brief safety tip and end with EXACTLY:
  "Your report has been recorded. Help is being coordinated. Stay safe."
"""
END_PHRASE = "Your report has been recorded"


def _tts(text):
    key = os.getenv("ELEVENLABS_API_KEY")
    if not key:
        return None
    try:
        if _el["client"] is None:
            from elevenlabs.client import ElevenLabs

            _el["client"] = ElevenLabs(api_key=key)
        audio = _el["client"].text_to_speech.convert(
            text=text, voice_id=VOICE_ID, model_id="eleven_turbo_v2_5", output_format="mp3_44100_128"
        )
        return base64.b64encode(b"".join(audio)).decode("utf-8")
    except Exception as exc:
        log.warning("tts failed: %s", exc)
        return None


@voice_bot_bp.route("/voice-bot/chat", methods=["POST"])
@require_auth(ANY)
@limiter.limit("30 per minute")
def chat():
    data = request.get_json(silent=True) or {}
    user_text = (data.get("text") or "").strip()
    history = data.get("history", [])
    if not user_text:
        return jsonify(error="No text provided"), 400
    if not ai_handler.configured:
        return jsonify(error="voice bot unavailable: GEMINI_API_KEY not set"), 503
    from google.genai import types

    contents = [
        types.Content(role="user" if m.get("role") == "user" else "model",
                      parts=[types.Part.from_text(text=str(m.get("content", "")))])
        for m in history[-30:]
    ]
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_text)]))
    try:
        response = ai_handler.client().models.generate_content(
            model=Config.GEMINI_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT, temperature=0.5),
        )
        text = response.text or ""
    except Exception as exc:
        log.warning("voice bot error: %s", exc)
        return jsonify(error="voice bot temporarily unavailable"), 502
    return jsonify(
        text=text,
        audio=_tts(text),
        complete=END_PHRASE in text,
        history=history + [{"role": "user", "content": user_text}, {"role": "model", "content": text}],
    )


@voice_bot_bp.route("/voice-bot/finalize", methods=["POST"])
@require_auth(ANY)
@limiter.limit("10 per minute")
def finalize():
    """Body: {history: [...], lat, lng, client_id}. Browser geolocation is required."""
    data = request.get_json(silent=True) or {}
    if data.get("lat") is None or data.get("lng") is None:
        return jsonify(success=False, error="location required: allow location access and try again"), 400
    transcript = "\n".join(f"{m.get('role')}: {m.get('content')}" for m in data.get("history", []) if m.get("content"))
    if not transcript:
        return jsonify(success=False, error="empty conversation"), 400
    extracted = ai_handler.extract_report(transcript) or {}
    try:
        result = ingest_report(
            source="voice",
            type=extracted.get("type") or "other",
            severity=extracted.get("severity") if extracted.get("severity") in ("low", "medium", "high", "critical") else "high",
            lat=data["lat"],
            lng=data["lng"],
            title=f"Voice report: {extracted.get('summary') or 'emergency call'}"[:200],
            description=f"{extracted.get('summary', '')}\nCaller location: {extracted.get('location', 'n/a')}\n\nTranscript:\n{transcript[:4000]}",
            location_name=extracted.get("location") or "",
            victims_count=int(extracted.get("victims") or 0),
            reporter_id=current_user()["user_id"],
            external_id=data.get("client_id"),
            payload={"extracted": extracted},
        )
    except (IngestValidationError, ValueError) as exc:
        return jsonify(success=False, error=str(exc)), 400
    return jsonify(success=True, extracted=extracted, **result.as_dict()), 201 if result.status == "created" else 200
