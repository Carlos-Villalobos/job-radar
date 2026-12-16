"""Minimal client for the Gemini API (Google) to write texts. The key goes in a header, never in the URL
(so it does not show in logs or errors). Free tier: Google may use what is sent to improve its products."""
import requests

from job_radar.config import env

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(RuntimeError):
    pass


def generate(prompt: str, temperature: float = 0.6) -> str:
    key = env("GEMINI_API_KEY")
    if not key:
        raise GeminiError("GEMINI_API_KEY is missing in .env")
    model = env("GEMINI_MODEL", "gemini-3.5-flash-lite")
    try:
        r = requests.post(API.format(model=model), headers={"x-goog-api-key": key},
                          json={"contents": [{"parts": [{"text": prompt}]}],
                                "generationConfig": {"temperature": temperature}}, timeout=60)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise GeminiError(f"Gemini: {type(e).__name__}") from None
    if r.status_code != 200:
        raise GeminiError(f"Gemini: {r.status_code} {(data.get('error') or {}).get('message', '')[:200]}")
    try:
        return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()
    except (KeyError, IndexError):
        raise GeminiError("Gemini returned no text (blocked by its filters?)") from None
