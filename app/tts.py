"""Natural-sounding speech made on the server, with neural Indian-language voices.

Providers: Sarvam Bulbul (Indian voices, needs SARVAM_API_KEY) or Gemini TTS (works with the GEMINI_API_KEY
the agent already uses). A reply may be played as several clips (first sentence first, then the rest, and a short
acknowledgement before it), so every clip is made the same way and evened out: the language is fixed rather than
guessed per clip, the style and seed are identical, and each clip gets the same loudness and the same short silence
at both ends. Played back to back, they sound like one continuous voice.
`Speech.speak()` returns None whenever server speech is off, can't do the language, or is failing; the browser
then uses its own voice, so speech never breaks.
"""
import base64
import io
import os
import sys
from array import array
import threading
import time
import wave
from collections import OrderedDict

import httpx

from app import config

SARVAM_URL = "https://api.sarvam.ai/text-to-speech"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
# Languages Bulbul speaks (browser codes). Sarvam writes Odia as od-IN; it has no Assamese.
SARVAM_LANGS = {"hi-IN", "bn-IN", "ta-IN", "te-IN", "gu-IN", "kn-IN", "ml-IN", "mr-IN", "en-IN", "pa-IN", "or-IN"}
_PAUSE_ON = {401, 402, 403, 429}  # bad key, no credit or rate limited: stop trying for a while

# Unicode blocks of the scripts in use, with the languages written in each (the first is the default).
_SCRIPTS = {"deva": ((0x0900, 0x097F), ("hi-IN", "mr-IN")), "beng": ((0x0980, 0x09FF), ("bn-IN", "as-IN")),
            "guru": ((0x0A00, 0x0A7F), ("pa-IN",)), "gujr": ((0x0A80, 0x0AFF), ("gu-IN",)),
            "orya": ((0x0B00, 0x0B7F), ("or-IN",)), "taml": ((0x0B80, 0x0BFF), ("ta-IN",)),
            "telu": ((0x0C00, 0x0C7F), ("te-IN",)), "knda": ((0x0C80, 0x0CFF), ("kn-IN",)),
            "mlym": ((0x0D00, 0x0D7F), ("ml-IN",))}
# Small words that only a real English sentence has; brand and pack names ("Parachute 500 ml") have none.
_ENGLISH = {"i", "you", "your", "we", "our", "is", "are", "am", "was", "the", "a", "an", "of", "and", "to", "for", "in",
            "it", "this", "that", "have", "has", "would", "like", "can", "could", "will", "do", "please", "sure",
            "thank", "thanks", "what", "which", "how", "any", "also", "yes", "okay", "with", "me", "my", "let"}


def spoken_language(text: str, call_lang: str) -> str:
    """The language a clip is actually written in, so the voice reads it with the right accent, clip by clip.

    The call's language is only a hint: after a switch, or when the agent answers one question in English, the text
    can be in another language. Rules: native-script text is that script's language (the call's own language if it
    uses that script, so Marathi stays Marathi and Assamese stays Assamese); English names and brands inside it are
    read in that language's accent. A real English sentence (it has words like "you", "the", "can") is English.
    Latin text with no such words (brand names, romanised Hindi) keeps the call's language."""
    counts = {name: 0 for name in _SCRIPTS}
    latin = 0
    for ch in text:
        code = ord(ch)
        if ch.isascii():
            latin += ch.isalpha()
            continue
        for name, ((low, high), _) in _SCRIPTS.items():
            if low <= code <= high:
                counts[name] += 1
                break
    script, native = max(counts.items(), key=lambda kv: kv[1])
    english = sum(word.strip(",.?!।'\"").lower() in _ENGLISH for word in text.split())
    if english >= 2 and native < latin:
        return "en-IN"
    if native >= 3:
        langs = _SCRIPTS[script][1]
        return call_lang if call_lang in langs else langs[0]
    return "en-IN" if english >= 2 else call_lang


def _env(*names: str) -> str:
    return next((os.environ[n] for n in names if os.environ.get(n)), "")


def _as_wav(audio: bytes, rate: int = 24000) -> bytes:
    """Wrap raw 16-bit mono PCM in a WAV header (no-op if it already is a WAV file)."""
    if audio[:4] == b"RIFF":
        return audio
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(audio)
    return out.getvalue()


class Speech:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.sarvam_key = _env("SARVAM_API_KEY")
        self.gemini_key = _env("GEMINI_API_KEY", "GOOGLE_API_KEY")
        provider = os.getenv("TTS_PROVIDER", "auto").lower()
        if provider == "auto":
            provider = "sarvam" if self.sarvam_key else "gemini" if self.gemini_key else "browser"
        self.provider = provider
        self.last_error = ""
        self.plain_langs: set[str] = set()  # languages for which the API refused the language/seed settings
        self._paused_until = 0.0
        self._cache: OrderedDict[tuple, bytes] = OrderedDict()  # repeated lines (greetings) cost nothing
        self._lock = threading.Lock()
        # One kept-open connection: later replies skip the connect and TLS handshake (a few hundred ms each).
        self._http = httpx.Client(transport=transport, timeout=config.TTS_TIMEOUT_S,
                                  limits=httpx.Limits(keepalive_expiry=120))

    @property
    def label(self) -> str:
        if self.provider == "sarvam":
            return f"Sarvam {config.SARVAM_TTS_MODEL}, speaker {config.SARVAM_SPEAKER}"
        if self.provider == "gemini":
            return f"Gemini {config.GEMINI_TTS_MODEL}, voice {config.GEMINI_VOICE}"
        return "browser voice"

    def speak(self, text: str, lang: str) -> bytes | None:
        """WAV audio for `text` in language `lang` (e.g. hi-IN), or None to let the browser speak it."""
        text = text.strip()
        if not text or self.provider not in ("sarvam", "gemini") or time.time() < self._paused_until:
            return None
        lang = spoken_language(text, lang)
        if self.provider == "sarvam" and lang not in SARVAM_LANGS:
            return None
        key = (self.provider, lang, text)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        try:
            audio = _even_out(self._sarvam(text, lang) if self.provider == "sarvam" else self._gemini(text, lang))
        except Exception as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            self.last_error = f"{self.provider} voice unavailable ({code or type(exc).__name__}), using the browser voice"
            if code in _PAUSE_ON:  # a per-minute rate limit clears quickly; a key or credit problem does not
                self._paused_until = time.time() + (60 if code == 429 else config.TTS_PAUSE_S)
            return None
        with self._lock:
            self._cache[key] = audio
            while len(self._cache) > 100:
                self._cache.popitem(last=False)
        return audio

    def _sarvam(self, text: str, lang: str) -> bytes:
        body = {"text": text, "language_code": "od-IN" if lang == "or-IN" else lang, "model": config.SARVAM_TTS_MODEL,
                "speaker": config.SARVAM_SPEAKER, "pace": config.TTS_PACE,
                "enable_preprocessing": True}  # reads digits and English words (brand names) naturally
        response = self._http.post(SARVAM_URL, json=body, headers={"api-subscription-key": self.sarvam_key})
        response.raise_for_status()
        return _as_wav(base64.b64decode("".join(response.json()["audios"])), rate=22050)

    def _gemini(self, text: str, lang: str) -> bytes:
        voice = {"voice": config.GEMINI_VOICE}
        body = {"model": config.GEMINI_TTS_MODEL,
                "input": [{"type": "user_input", "content": [{
                    "type": "text", "text": text,
                    "annotations": [{"type": "speech_metadata", "style": config.TTS_STYLE}]}]}],
                "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [voice]}}
        extras = lang not in self.plain_langs
        if extras:  # fixed language (not guessed per clip) and seed; dropped for a language the API refuses them for
            body["generation_config"] = {"speech_config": [{**voice, "language": lang}], "seed": config.TTS_SEED}
        response = self._http.post(GEMINI_URL, json=body, headers={"x-goog-api-key": self.gemini_key})
        if response.status_code == 400 and extras:
            self.plain_langs.add(lang)
            return self._gemini(text, lang)
        response.raise_for_status()
        clips = [c for step in response.json().get("steps", []) if step.get("type") == "model_output"
                 for c in step.get("content", []) if c.get("type") == "audio"]
        if not clips:
            raise ValueError("no audio in the response")
        return _as_wav(base64.b64decode(clips[-1]["data"]))


EDGE_SILENCE_S = 0.12  # kept at each end of a clip: two clips in a row then pause like a sentence break
TARGET_RMS = 3300  # about -20 dBFS: every clip at the same loudness
_QUIET = 500  # peak below this (about -36 dBFS) counts as silence


def _even_out(audio: bytes) -> bytes:
    """Trim each clip's own leading/trailing silence to the same short margin and bring it to the same loudness,
    so clips made separately join smoothly. Leaves anything that isn't 16-bit mono WAV untouched."""
    try:
        with wave.open(io.BytesIO(audio)) as w:
            rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return audio
    if width != 2 or channels != 1 or not frames:
        return audio
    samples = array("h", frames)
    if sys.byteorder == "big":
        samples.byteswap()
    step = max(1, rate // 100)  # 10 ms windows
    loud = [i for i in range(0, len(samples), step) if max(map(abs, samples[i:i + step])) > _QUIET]
    if not loud:
        return audio
    margin = int(rate * EDGE_SILENCE_S)
    start, end = max(0, loud[0] - margin), min(len(samples), loud[-1] + step + margin)
    speech = samples[start:end]
    rms = (sum(x * x for x in speech) / len(speech)) ** 0.5
    peak = max(map(abs, speech))
    gain = min(TARGET_RMS / rms if rms else 1.0, 32000 / peak if peak else 1.0, 4.0)
    out = array("h", (max(-32768, min(32767, round(x * gain))) for x in speech))
    if sys.byteorder == "big":
        out.byteswap()
    result = io.BytesIO()
    with wave.open(result, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(out.tobytes())
    return result.getvalue()
