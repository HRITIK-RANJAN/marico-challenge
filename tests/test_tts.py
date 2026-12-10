"""Server voice (app/tts.py): request shapes per provider, fallbacks, caching, and the /api/tts endpoint. Offline."""
import base64
import io
import json
import wave
from array import array

import httpx
import pytest
from fastapi.testclient import TestClient

from app import tts
from app.server import create_app
from tests.fakes import ScriptedLLM

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "  # enough of a WAV header for the checks
AUDIO_REPLY = {"steps": [{"type": "model_output", "content": [{"type": "audio", "data": base64.b64encode(b"\x00\x00" * 10).decode()}]}]}


class Provider:
    """Stands in for the voice provider: records each request and answers with `reply` (status, JSON body)."""

    def __init__(self):
        self.requests, self.reply = [], (200, {})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append({"url": str(request.url), "json": json.loads(request.content), "headers": request.headers})
        status, body = self.handle_reply() if hasattr(self, "handle_reply") else self.reply
        return httpx.Response(status, json=body)

    def speech(self) -> tts.Speech:
        return tts.Speech(transport=httpx.MockTransport(self.handle))


@pytest.fixture
def provider(monkeypatch):
    for name in ("SARVAM_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "TTS_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    return Provider()


def test_no_key_means_the_browser_speaks(provider):
    speech = provider.speech()
    assert speech.provider == "browser" and speech.speak("नमस्ते", "hi-IN") is None and not provider.requests


def test_sarvam_request_matches_its_api(provider, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "k")
    provider.reply = (200, {"request_id": "r", "audios": [base64.b64encode(WAV).decode()]})
    assert provider.speech().speak("ନମସ୍କାର", "or-IN") == WAV
    sent = provider.requests[0]
    assert sent["url"] == tts.SARVAM_URL and sent["headers"]["api-subscription-key"] == "k"
    assert sent["json"]["language_code"] == "od-IN"  # Sarvam spells Odia differently from browsers
    assert sent["json"]["model"] == "bulbul:v3" and sent["json"]["speaker"] == "priya" and sent["json"]["text"] == "ନମସ୍କାର"


def test_sarvam_has_no_assamese_so_the_browser_speaks_it(provider, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "k")
    assert provider.speech().speak("নমস্কাৰ", "as-IN") is None and not provider.requests


def test_gemini_request_and_raw_audio_is_wrapped_as_wav(provider, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    pcm = b"\x00\x01" * 50
    provider.reply = (200, {"steps": [{"type": "thought"}, {"type": "model_output", "content": [
        {"type": "audio", "data": base64.b64encode(pcm).decode()}]}]})
    audio = provider.speech().speak("नमस्ते", "hi-IN")
    assert audio[:4] == b"RIFF" and audio.endswith(pcm)
    sent = provider.requests[0]
    assert sent["url"] == tts.GEMINI_URL and sent["headers"]["x-goog-api-key"] == "g"
    assert sent["json"]["model"] == "gemini-3.8-flash-tts" and sent["json"]["response_format"] == {"type": "audio"}
    assert sent["json"]["generation_config"] == {"speech_config": [{"voice": "Kore", "language": "hi-IN"}], "seed": 7}
    assert sent["json"]["input"][0]["content"][0]["text"] == "नमस्ते" and "stream" not in sent["json"]


def test_the_same_line_is_only_synthesised_once(provider, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "k")
    provider.reply = (200, {"audios": [base64.b64encode(WAV).decode()]})
    speech = provider.speech()
    assert speech.speak("नमस्ते", "hi-IN") == speech.speak("नमस्ते", "hi-IN") and len(provider.requests) == 1


def test_a_rate_limit_pauses_server_speech_and_the_browser_takes_over(provider, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    provider.reply = (429, {"error": "quota"})
    speech = provider.speech()
    assert speech.speak("एक", "hi-IN") is None and "429" in speech.last_error
    assert speech.speak("दो", "hi-IN") is None and len(provider.requests) == 1  # paused: no second request


def test_if_gemini_refuses_language_and_seed_for_a_language_that_language_goes_plain(provider, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    replies = iter([(400, {"error": "unknown field"}), (200, AUDIO_REPLY), (200, AUDIO_REPLY), (200, AUDIO_REPLY)])
    provider.handle_reply = lambda: next(replies)
    speech = provider.speech()
    assert speech.speak("एक", "hi-IN") and speech.speak("दो", "hi-IN") and speech.speak("ଏକ", "or-IN")
    configs = [r["json"]["generation_config"] for r in provider.requests]
    assert "seed" in configs[0] and configs[1] == configs[2] == {"speech_config": [{"voice": "Kore"}]}
    assert configs[3]["speech_config"][0]["language"] == "or-IN"  # other languages keep the fixed language


@pytest.mark.parametrize("text, call, spoken", [
    ("Parachute Coconut Oil 500 ml के 12 पीस लिख लिए।", "hi-IN", "hi-IN"),  # brands inside Hindi: Hindi accent
    ("ନମସ୍କାର! ମୁଁ Marico ର AI ସହାୟିକା Priya କହୁଛି। ମୁଁ କ'ଣ Friends Kirana Store ସହ କଥା ହେଉଛି?", "or-IN", "or-IN"),
    ("Sure, Supriya ji, I can speak in English.", "hi-IN", "en-IN"),  # an English sentence on a Hindi call
    ("Sure, सुप्रिया ji, I can help you with that.", "hi-IN", "en-IN"),
    ("जी सुप्रिया जी, हम हिंदी में बात कर सकते हैं।", "en-IN", "hi-IN"),  # Hindi after a switch to English
    ("Saffola Gold 1 litre, Parachute 500 ml.", "hi-IN", "hi-IN"),  # only brand names: keep the call's language
    ("Achha theek hai, Parachute 12", "hi-IN", "hi-IN"),  # romanised Hindi is still Hindi
    ("हो, एक सेकंद.", "mr-IN", "mr-IN"),  # Marathi shares Devanagari with Hindi
    ("হয়, এক ছেকেণ্ড।", "as-IN", "as-IN"),  # Assamese shares its script with Bengali
    ("please confirm कर दीजिए, Parachute 500 ml के 12 पीस।", "hi-IN", "hi-IN"),
    ("சரி, Parachute 500 ml 12 எழுதிக்கொண்டேன்.", "ta-IN", "ta-IN"),
    ("Parachute 500 ml, 12.", "en-IN", "en-IN"),
])
def test_each_clip_is_voiced_in_the_language_it_is_written_in(text, call, spoken):
    assert tts.spoken_language(text, call) == spoken


def test_the_detected_language_is_what_gemini_is_told(provider, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    provider.reply = (200, AUDIO_REPLY)
    provider.speech().speak("Sure, Supriya ji, I can speak in English.", "hi-IN")
    assert provider.requests[0]["json"]["generation_config"]["speech_config"][0]["language"] == "en-IN"


def tone(seconds: float, amplitude: int, rate: int = 24000) -> bytes:
    import math
    return array("h", (round(amplitude * math.sin(i / 8)) for i in range(int(seconds * rate)))).tobytes()


def wav(pcm: bytes, rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def read(audio: bytes) -> tuple[array, int]:
    with wave.open(io.BytesIO(audio)) as w:
        return array("h", w.readframes(w.getnframes())), w.getframerate()


def test_clips_get_the_same_short_silence_at_both_ends_and_the_same_loudness():
    silence = b"\x00\x00" * 24000
    quiet = tts._even_out(wav(silence + tone(1.0, 2000) + silence))  # 1 s of speech inside 1 s of silence each side
    loud = tts._even_out(wav(silence[:4800] + tone(1.0, 12000) + silence[:9600]))
    for clip in (quiet, loud):
        samples, rate = read(clip)
        assert abs(len(samples) / rate - (1.0 + 2 * tts.EDGE_SILENCE_S)) < 0.03  # edges trimmed to the same margin
    rms = [(sum(x * x for x in read(c)[0]) / len(read(c)[0])) ** 0.5 for c in (quiet, loud)]
    assert abs(rms[0] - rms[1]) / rms[1] < 0.05  # same loudness, though one was made 6x louder


def test_silence_or_odd_audio_is_left_alone():
    silence = wav(b"\x00\x00" * 2400)
    assert tts._even_out(silence) == silence and tts._even_out(b"not a wav") == b"not a wav"


class FakeSpeech:
    label = "Fake voice"
    last_error = "fake voice is off"

    def __init__(self, audio):
        self.audio = audio

    def speak(self, text, lang):
        return self.audio


@pytest.mark.parametrize("audio, status", [(WAV, 200), (None, 204)])
def test_tts_endpoint(world, audio, status):
    client = TestClient(create_app(world, ScriptedLLM([]), FakeSpeech(audio)))
    response = client.post("/api/tts", json={"text": "नमस्ते", "lang": "hi-IN"})
    assert response.status_code == status
    if audio:
        assert response.content == WAV and response.headers["content-type"] == "audio/wav"
        assert response.headers["x-voice"] == "Fake voice"
    else:
        assert response.headers["x-voice-note"] == "fake voice is off"


def test_a_per_minute_rate_limit_pauses_the_server_voice_for_a_minute_not_five(provider, monkeypatch):
    import time
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    provider.reply = (429, {"error": "quota"})
    speech = provider.speech()
    speech.speak("एक", "hi-IN")
    assert 55 < speech._paused_until - time.time() <= 60
