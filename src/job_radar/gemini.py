"""Cliente mínimo de la API de Gemini (Google) para redactar textos. La clave va en una cabecera, nunca en la URL
(así no aparece en logs ni errores). Plan gratuito: Google puede usar lo enviado para mejorar sus productos."""
import requests

from job_radar.config import env

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(RuntimeError):
    pass


def generate(prompt: str, temperature: float = 0.6) -> str:
    key = env("GEMINI_API_KEY")
    if not key:
        raise GeminiError("Falta GEMINI_API_KEY en .env")
    model = env("GEMINI_MODEL", "gemini-2.5-flash")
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
        raise GeminiError("Gemini no devolvió texto (¿bloqueado por sus filtros?)") from None
