"""Gemini client (fallback / current primary verifier).

* The client is created lazily, so a missing key never crashes app start.
* The model is pinned via GEMINI_MODEL (no `-latest` alias), so behaviour does not change
  under us. Check the current model list when upgrading.
"""
import json
import logging
import os
import re
import time

from config import Config

log = logging.getLogger(__name__)


class AIHandler:
    def __init__(self):
        self._client = None
        self.model_id = Config.GEMINI_MODEL

    @property
    def configured(self):
        return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))

    def client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
        return self._client

    def verify_incident_photo(self, photo_path, incident_type, incident_description):
        """Returns a dict. `transient=True` means the call failed and should be retried."""
        if not self.configured:
            return {
                "success": False,
                "transient": False,
                "error": "AI not configured",
                "is_verified": None,
                "confidence_score": 0,
                "analysis": "AI verification skipped: API key missing",
            }
        from PIL import Image

        prompt = f"""
Task: Verify if this image matches a reported emergency incident.
Reported Type: {incident_type}
Reported Description: {incident_description}

Respond ONLY with JSON:
{{"is_verified": true/false, "is_fake": true/false, "confidence_score": 0-100,
  "analysis": "1-2 sentences", "severity_estimate": "low|medium|high|critical"}}
'is_verified': the image clearly shows evidence of the reported incident.
'is_fake': prank, stock photo, AI-generated, screenshot/recapture, or unrelated to any emergency.
"""
        started = time.monotonic()
        try:
            with Image.open(photo_path) as img:
                img.load()
                response = self.client().models.generate_content(model=self.model_id, contents=[prompt, img])
            text = response.text or ""
        except Exception as exc:  # network, quota, 5xx: retry later
            log.warning("gemini call failed: %s", exc)
            return {"success": False, "transient": True, "error": str(exc)}
        latency_ms = int((time.monotonic() - started) * 1000)
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return {"success": False, "transient": False, "error": "unparseable response", "raw_text": text}
        try:
            result = json.loads(match.group())
        except json.JSONDecodeError:
            return {"success": False, "transient": False, "error": "invalid JSON", "raw_text": text}
        status = -1 if result.get("is_fake") else (1 if result.get("is_verified") else 0)
        return {
            "success": True,
            "is_verified": status,
            "confidence_score": result.get("confidence_score", 0),
            "analysis": result.get("analysis", ""),
            "severity_estimate": result.get("severity_estimate", "unknown"),
            "latency_ms": latency_ms,
            "model": self.model_id,
            "raw": result,
        }

    def extract_report(self, transcript):
        """Turn a voice-bot conversation into {type, location, victims, severity, summary}."""
        if not self.configured:
            return None
        prompt = (
            "Extract the emergency report from this dispatcher conversation. Respond ONLY with JSON: "
            '{"type": "fire|medical|accident|rescue|security|flood|earthquake|collapse|hazmat|other", '
            '"severity": "low|medium|high|critical", "location": "free text", "victims": 0, '
            '"summary": "one sentence"}\n\n' + transcript
        )
        try:
            response = self.client().models.generate_content(model=self.model_id, contents=[prompt])
            match = re.search(r"\{.*\}", response.text or "", re.DOTALL)
            return json.loads(match.group()) if match else None
        except Exception as exc:
            log.warning("gemini extraction failed: %s", exc)
            return None


ai_handler = AIHandler()
