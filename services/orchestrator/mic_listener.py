"""Feature-request addition: wire the phone's own microphone into voice commands.

Until this change, "the phone is the microphone input" was true only in the sense that the phone
streamed real audio (PROTOCOL.md Type 4, int16 LE PCM, mono, 16kHz) to the laptop — nothing
downstream ever recognized speech from it. `vision_source.py`'s `ingest_audio` says so directly:
"Counted, not buffered. The microphone consumer (mic_listener.py) owns audio" — a design intent
this file did not, until now, actually fulfil: it opened `sr.Microphone()`, the *laptop's* own
mic, completely independent of the phone stream that same comment says it owns.

This subscribes directly to `phone_bridge_process.py`'s ZMQ PUB (:5560, topic "audio") —
independent of, and alongside, `PhoneBridgeSource`'s own subscription to the same endpoint inside
the orchestrator process. ZMQ PUB/SUB is built for exactly this: multiple independent subscribers
to one publisher. This does not create the second audio buffer `ingest_audio`'s comment warns
against — that comment is about *vision_source.py* not duplicating what this file already owns;
this file owning it was always the plan.

`--local-mic` preserves the original behaviour (this machine's own microphone via
`sr.Microphone()`) for development without a connected phone.

VERIFICATION STATUS: `UtteranceSegmenter` is pure Python with no hardware or network dependency
and has real, executed tests against synthetic PCM (tests/test_mic_listener.py). The ZMQ
subscription and the `sr.recognize_google` call are exercised the same way the rest of this
codebase's phone-bridge consumers are — reasoned against the real, shared `unpack_packet`
framing — but have not been run against a real phone; there is no hardware in this pipeline's
development to produce one.
"""
from __future__ import annotations

import argparse
import os
import queue
import struct
import sys
import threading
import time

import requests
from dotenv import load_dotenv

# Reuses the exact same framing PhoneBridgeSource uses, rather than a second implementation of
# PROTOCOL.md's header that could quietly drift from it.
from vision_source import PhoneBridgeSource

load_dotenv()
DASHBOARD_API_KEY = os.environ.get("DASHBOARD_API_KEY", "")
PHONE_BRIDGE_ENDPOINT = os.environ.get("PHONE_BRIDGE_ENDPOINT", "tcp://127.0.0.1:5560")
VOICE_QUERY_URL = os.environ.get("VOICE_QUERY_URL", "http://127.0.0.1:8000/api/voice_query")

# VOICE-01: the wake gate. Module-level so the command window survives across utterances — it is
# the whole point that "hey assistant" then "take me to the kitchen" works as two separate ones.
from wake_word import WakeGate, WAKE_PHRASES        # noqa: E402
_WAKE_GATE = WakeGate()

# Spoken through the orchestrator rather than played locally, so the acknowledgement follows
# AUDIO_OUTPUT_TARGET and reaches the phone in the user's ear — the laptop is not with them.
ACK_URL = os.environ.get("ACK_URL", "http://127.0.0.1:8000/api/voice_query")

# VOICE-03. Where to ask "is the assistant currently waiting for an answer?"
VOICE_STATE_URL = os.environ.get("VOICE_STATE_URL", "http://127.0.0.1:8000/api/voice/state")


def _assistant_holds_floor() -> bool:
    """Whether the orchestrator has asked the user something and is waiting.

    VOICE-03 — the fix for the assistant being deaf to its own questions.

    `WakeGate` answers "did the user address us?" by looking for a wake phrase. That is the right
    question for speech the user starts, and the WRONG question for speech the ASSISTANT started.
    When the system has just said "Do you want to register them?", the reply is "yes" — no wake
    phrase, and no reason for the user to think one is needed. Unless it happened to land inside
    the 12-second window left open by an earlier "hey assistant", it was discarded here with
    `Ignored (no wake word)` and never reached the orchestrator. The registration dialogue then
    sat in AWAITING_CONFIRM until it timed out. The user answered; nothing was listening.

    One HTTP GET per utterance, and ONLY on the path where the utterance would otherwise be
    thrown away. Utterances are seconds apart at worst, this process is not the frame path, and
    nothing here can delay a hazard warning. Fails closed: if the orchestrator cannot be reached
    the answer is False, which is exactly the old behaviour.
    """
    try:
        r = requests.get(VOICE_STATE_URL,
                         headers={"Authorization": f"Bearer {DASHBOARD_API_KEY}"}, timeout=1.5)
        if r.status_code != 200:
            _dbg("floor.query", f"HTTP {r.status_code} — treating as no floor")
            return False
        held = bool(r.json().get("holds_floor"))
        _dbg("floor.query", f"holds_floor={held} state={r.json().get('state')!r}")
        return held
    except Exception as e:
        _dbg("floor.query", f"unreachable ({type(e).__name__}) — treating as no floor")
        return False


def _speak_ack() -> None:
    """Say "yes?" through the normal audio path. Best-effort: an acknowledgement that fails must
    never stop the listener from handling the command that follows it."""
    try:
        requests.post(ACK_URL, json={"query": "__wake_ack__"},
                      headers={"Authorization": f"Bearer {DASHBOARD_API_KEY}"}, timeout=3)
    except Exception as e:
        print(f"[MIC] Wake acknowledgement could not be spoken: {type(e).__name__}: {e}")

# VOICE-02. Per-stage tracing for the real-device wake path, off unless asked for.
#
# "Hey Assistant does not work on the phone" is not one failure, it is nine possible ones — mic
# not streaming, VAD never triggering, VAD triggering on noise, ASR unreachable, ASR returning
# something unlike the phrase, the matcher rejecting it, the gate in the wrong state, the
# acknowledgement not dispatched, the acknowledgement not played. Unit tests pass through every
# one of those because they start at "here is a transcript".
#
# This prints one line per stage per utterance so a failed wake says WHERE it failed. Off by
# default because it prints per utterance and this process runs for hours.
WAKE_DEBUG = os.environ.get("WAKE_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")

# VOICE-04. Bounds on the estimated noise floor.
#
# The old code was `noise_floor = max(50.0, mean(calibration_energies))`, calibrated ONCE over the
# first 1.5 s and never revisited. Two independent ways for that to make the system permanently
# deaf:
#
#   * `max(50.0, ...)` is a FLOOR, so in a quiet room it RAISES the bar to 50 -> threshold 125,
#     above the true ambient level, for no measured reason. 50.0 was arbitrary.
#   * The mean is dragged up by any transient in the calibration window, and there is a loud one
#     available by construction: the assistant's own spoken introduction, played out of the same
#     phone whose microphone is calibrating. A floor learned from the system's own voice is
#     several thousand RMS, and NOTHING the user says afterwards ever crosses it.
#
# The fix is not "lower the threshold until it works". It is (a) a robust estimator instead of a
# mean, (b) a CAP so a loud calibration window cannot poison the session, and (c) continuous
# re-estimation from packets that are not speech, so a bad start self-corrects.
#
# The asymmetry is deliberate and is the reason the minimum is low. The VAD's only job is to cut
# speech out of silence; being slightly too sensitive costs one wasted ASR call, while being too
# insensitive costs every command the user will ever give. Strictness belongs in the wake-phrase
# matcher (wake_word.WAKE_SIMILARITY), which is where false activations are actually prevented.
NOISE_FLOOR_MIN = float(os.environ.get("MIC_NOISE_FLOOR_MIN", "12.0"))
NOISE_FLOOR_MAX = float(os.environ.get("MIC_NOISE_FLOOR_MAX", "900.0"))
# How fast the floor tracks ambient level, per non-speech packet. Slow: it must follow a room, not
# a footstep.
NOISE_FLOOR_ADAPT = float(os.environ.get("MIC_NOISE_FLOOR_ADAPT", "0.01"))


def _dbg(stage: str, detail: str = "") -> None:
    if WAKE_DEBUG:
        print(f"[WAKE] {stage:<22}{detail}", flush=True)


SAMPLE_RATE_HZ = 16000
SAMPLE_WIDTH_BYTES = 2  # int16


class UtteranceSegmenter:
    """Turns a stream of raw int16 PCM packets into complete utterances using energy-based voice
    activity detection, calibrating its own noise floor the same way the original script's
    `r.adjust_for_ambient_noise(source, duration=2)` did — just against the phone's mic instead
    of the laptop's.

    No ZMQ, no speech_recognition, no network: this class only ever sees bytes it's handed and
    returns bytes, which is what makes it possible to actually test — see
    tests/test_mic_listener.py.
    """

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE_HZ,
        calibration_s: float = 1.5,
        silence_hangover_s: float = 0.7,
        min_utterance_s: float = 0.3,
        max_utterance_s: float = 10.0,
        threshold_multiplier: float = 2.5,
    ):
        self.sample_rate = sample_rate
        self._calibration_energies: list[float] = []
        self._calibration_s = calibration_s
        self._silence_hangover_s = silence_hangover_s
        self._min_utterance_s = min_utterance_s
        self._max_utterance_s = max_utterance_s
        self._threshold_multiplier = threshold_multiplier

        self._noise_floor: float | None = None
        self._speaking = False
        self._buffer = bytearray()
        self._silence_s_accum = 0.0
        self._speech_s_accum = 0.0

    @staticmethod
    def _rms(pcm: bytes) -> float:
        if not pcm:
            return 0.0
        count = len(pcm) // 2
        samples = struct.unpack(f"<{count}h", pcm[: count * 2])
        return (sum(s * s for s in samples) / count) ** 0.5

    def _packet_duration_s(self, pcm: bytes) -> float:
        return (len(pcm) // SAMPLE_WIDTH_BYTES) / self.sample_rate

    def push(self, pcm: bytes):
        """Feed one packet's worth of raw PCM. Returns a complete utterance's raw PCM bytes
        exactly when one just ended, else None. Call once per received audio packet, in order.
        """
        if not pcm:
            return None
        duration = self._packet_duration_s(pcm)
        energy = self._rms(pcm)

        if self._noise_floor is None:
            self._calibration_energies.append(energy)
            calibrated_s = len(self._calibration_energies) * duration
            if calibrated_s >= self._calibration_s:
                # Calibrating from real ambient packets, same intent as the original script's
                # adjust_for_ambient_noise — just measured directly rather than through the
                # sr.Microphone() abstraction, which isn't available for a ZMQ byte stream anyway.
                # VOICE-04: MEDIAN, not mean. The mean is dragged up by a single loud packet in
                # the calibration window; the median ignores it. Then clamped, so neither a
                # silent room nor the assistant's own greeting can set an unusable bar.
                ordered = sorted(self._calibration_energies)
                median = ordered[len(ordered) // 2]
                self._noise_floor = min(NOISE_FLOOR_MAX, max(NOISE_FLOOR_MIN, median))
                print(f"[MIC] Calibrated phone-mic noise floor: {self._noise_floor:.1f} "
                      f"(median of {len(ordered)} packets; adapts continuously)")
                _dbg("vad.calibrated",
                     f"floor={self._noise_floor:.1f} "
                     f"threshold={self._noise_floor * self._threshold_multiplier:.1f} "
                     f"median={median:.1f} min={ordered[0]:.1f} max={ordered[-1]:.1f} "
                     f"from {len(ordered)} packets — re-estimated continuously from non-speech "
                     f"packets, so a noisy calibration window no longer poisons the session")
            return None

        threshold = self._noise_floor * self._threshold_multiplier
        is_loud = energy > threshold

        if not self._speaking:
            if not is_loud:
                # VOICE-04: track the room. Only ever from packets we did NOT classify as speech,
                # so the user's own voice cannot raise the bar against them.
                self._noise_floor = min(
                    NOISE_FLOOR_MAX,
                    max(NOISE_FLOOR_MIN,
                        (1.0 - NOISE_FLOOR_ADAPT) * self._noise_floor + NOISE_FLOOR_ADAPT * energy),
                )
            if is_loud:
                _dbg("vad.speech_start", f"energy={energy:.0f} > threshold={threshold:.0f} "
                                         f"floor={self._noise_floor:.0f}")
                self._speaking = True
                self._buffer = bytearray(pcm)
                self._speech_s_accum = duration
                self._silence_s_accum = 0.0
            return None

        # Already speaking.
        self._buffer.extend(pcm)
        self._speech_s_accum += duration
        if is_loud:
            self._silence_s_accum = 0.0
        else:
            self._silence_s_accum += duration

        ended_by_silence = self._silence_s_accum >= self._silence_hangover_s
        ended_by_max_length = self._speech_s_accum >= self._max_utterance_s
        if ended_by_silence or ended_by_max_length:
            self._speaking = False
            finished = bytes(self._buffer)
            self._buffer = bytearray()
            finished_duration = self._speech_s_accum - (self._silence_s_accum if ended_by_silence else 0)
            self._speech_s_accum = 0.0
            self._silence_s_accum = 0.0
            # VOICE-04: report `finished_duration`, NOT `_speech_s_accum`.
            #
            # Both of these lines used to read `_speech_s_accum` — two statements after it was
            # reset to 0.0 — so the two most important diagnostics in this file always printed
            # "0.00s". Anyone debugging a wake-word failure saw "0.00s < min 0.30s" on every
            # single utterance and concluded the VAD was capturing nothing, which was not what was
            # happening. A diagnostic that lies is worse than no diagnostic.
            if finished_duration < self._min_utterance_s:
                _dbg("vad.too_short",
                     f"{finished_duration:.2f}s < min {self._min_utterance_s:.2f}s — discarded "
                     f"before ASR; a clipped wake phrase dies here and never reaches the matcher")
                return None  # a cough or a door closing, not a phrase
            _dbg("vad.utterance", f"{finished_duration:.2f}s of speech -> ASR")
            return finished
        return None


def _recognize_and_forward(recognizer, pcm: bytes, language: str):
    import speech_recognition as sr

    audio = sr.AudioData(pcm, SAMPLE_RATE_HZ, SAMPLE_WIDTH_BYTES)
    seconds = (len(pcm) // SAMPLE_WIDTH_BYTES) / SAMPLE_RATE_HZ
    _dbg("asr.invoke", f"{seconds:.2f}s of PCM, {len(pcm)} bytes, lang={language}")
    try:
        text = recognizer.recognize_google(audio, language=language)
    except sr.UnknownValueError:
        # The single most common real-device outcome, and the least informative message in the
        # file: it means Google RECEIVED the audio and could not transcribe it — which usually
        # means the VAD sent noise, or a fragment too short to contain the phrase.
        _dbg("asr.reject", f"UnknownValueError — audio reached Google but was not speech "
                           f"it could transcribe ({seconds:.2f}s clip)")
        print("[MIC] Could not understand audio.")
        return
    except sr.RequestError as e:
        _dbg("asr.error", f"RequestError — no network path to the recogniser: {e}")
        print(f"[MIC] Could not request results: {e}")
        return

    _dbg("asr.transcript", repr(text))
    print(f"[MIC] You said: '{text}'")

    # VOICE-01: only speech ADDRESSED to the assistant becomes a command.
    #
    # Everything the recogniser understood used to be forwarded, so a remark to another person —
    # or a hallucination out of street noise — reached the intent router and was answered. The
    # gate keeps a short window open after the wake phrase so follow-ups need not repeat it.
    if WAKE_DEBUG:
        import wake_word as _ww
        _dbg("match.normalised", repr(_ww._norm(text) if hasattr(_ww, "_norm") else text.lower()))
        woken, remainder = _ww.find_wake(text)
        _dbg("match.result", f"woken={woken} remainder={remainder!r} "
                             f"threshold={_ww.WAKE_SIMILARITY} phrases={list(_ww.WAKE_PHRASES)}")
        if not woken:
            # Show the best per-word score against each phrase, so a near-miss is visible as a
            # number rather than as a bare rejection.
            import difflib
            words = text.lower().replace(",", " ").replace(".", " ").split()
            for phrase in _ww.WAKE_PHRASES:
                tgt = phrase.split()
                best = None
                for i in range(max(1, len(words) - len(tgt) + 1)):
                    win = words[i:i + len(tgt)]
                    if len(win) < len(tgt):
                        continue
                    ratios = [difflib.SequenceMatcher(None, a, b).ratio()
                              for a, b in zip(win, tgt)]
                    if best is None or min(ratios) > min(best):
                        best = ratios
                if best:
                    _dbg("match.scores", f"{phrase!r}: " +
                         " ".join(f"{r:.2f}" for r in best) +
                         f"  (min {min(best):.2f} vs {_ww.WAKE_SIMILARITY})")
        _dbg("gate.before", f"awake={_WAKE_GATE.awake}")

    should_dispatch, command, just_woken = _WAKE_GATE.consider(text)
    _dbg("gate.after", f"dispatch={should_dispatch} just_woken={just_woken} "
                       f"awake={_WAKE_GATE.awake} command={command!r}")
    if just_woken and not command:
        # A bare wake phrase is a request for attention. Acknowledge it — for a user who cannot
        # see a screen this is the ONLY signal that the system is now listening to them.
        print("[MIC] Wake word heard — listening.")
        _dbg("ack.dispatch", "posting __wake_ack__ to the orchestrator")
        _speak_ack()
        _dbg("ack.done", "posted — playback is the orchestrator's TTS path, not this process")
        return
    if not should_dispatch:
        # VOICE-03: before discarding, ask whether the assistant is holding the floor.
        #
        # An utterance is addressed to us if it carries the wake phrase OR if we just asked the
        # user a question. Only the first half had any representation before this.
        if _assistant_holds_floor():
            _dbg("gate.floor_override",
                 "no wake phrase, but the assistant asked a question — dispatching the answer")
            print("[MIC] Answering the assistant's question — dispatching without a wake word.")
            text = text  # the whole utterance IS the answer; there is no wake phrase to strip
        else:
            print("[MIC] Ignored (no wake word, and not inside a command window).")
            return
    else:
        text = command

    try:
        response = requests.post(
            VOICE_QUERY_URL, json={"query": text},
            headers={"Authorization": f"Bearer {DASHBOARD_API_KEY}"}, timeout=5,
        )
        if response.status_code == 200:
            print(f"[MIC] AI Response: {response.json().get('response')}")
        else:
            print(f"[MIC] Backend error: {response.status_code}")
    except Exception as e:
        print(f"[MIC] Failed to connect to backend: {e}")


def listen_from_phone(language: str = "en-US"):
    """Default path: subscribe to the phone's real mic audio over ZMQ with async ASR worker."""
    import zmq
    import speech_recognition as sr

    if not DASHBOARD_API_KEY:
        print("[MIC] WARNING: DASHBOARD_API_KEY is not set — /api/voice_query will 401.")

    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.SUB)
    sock.setsockopt(zmq.SUBSCRIBE, b"audio")
    sock.connect(PHONE_BRIDGE_ENDPOINT)
    print(f"[MIC] Subscribed to phone audio at {PHONE_BRIDGE_ENDPOINT}. "
          f"Calibrating ambient noise from the phone's mic...")

    segmenter = UtteranceSegmenter()
    recognizer = sr.Recognizer()
    asr_queue: "queue.Queue[bytes | None]" = queue.Queue(maxsize=6)

    def _asr_worker():
        while True:
            utt = asr_queue.get()
            if utt is None:
                break
            try:
                print("[MIC] Processing speech...")
                _recognize_and_forward(recognizer, utt, language)
            except Exception as exc:
                print(f"[MIC] ASR worker error: {type(exc).__name__}: {exc}")

    threading.Thread(target=_asr_worker, name="mic-asr-worker", daemon=True).start()

    while True:
        try:
            parts = sock.recv_multipart()
        except Exception as e:
            print(f"[MIC] ZMQ recv failed: {type(e).__name__}: {e}")
            time.sleep(0.5)
            continue
        if len(parts) < 2:
            continue
        try:
            ptype, _ts, pcm = PhoneBridgeSource.unpack_packet(parts[1])
        except ValueError as e:
            print(f"[MIC] Framing error, dropping packet: {e}")
            continue
        if ptype != PhoneBridgeSource.TYPE_AUDIO:
            continue

        utterance = segmenter.push(pcm)
        if utterance is not None:
            try:
                asr_queue.put_nowait(utterance)
            except queue.Full:
                try:
                    asr_queue.get_nowait()
                    asr_queue.put_nowait(utterance)
                except Exception:
                    pass


def _listen_local_via_sounddevice(recognizer, segmenter: UtteranceSegmenter, language: str):
    import sounddevice as sd
    import numpy as np

    print("[MIC] Using sounddevice local microphone stream (16kHz mono)...")
    with sd.InputStream(samplerate=SAMPLE_RATE_HZ, channels=1, dtype="int16", blocksize=320) as stream:
        while True:
            indata, _overflowed = stream.read(320)
            pcm = np.asarray(indata, dtype=np.int16).tobytes()
            utt = segmenter.push(pcm)
            if utt is not None:
                print("[MIC] Processing speech...")
                _recognize_and_forward(recognizer, utt, language)


def listen_from_local_mic(language: str = "en-US"):
    """--local-mic: use this machine's microphone, routed through WakeGate & assistant floor."""
    import speech_recognition as sr

    if not DASHBOARD_API_KEY:
        print("[MIC] WARNING: DASHBOARD_API_KEY is not set — /api/voice_query will 401.")
    r = sr.Recognizer()
    try:
        mic = sr.Microphone()
    except (OSError, AttributeError):
        _listen_local_via_sounddevice(r, UtteranceSegmenter(), language)
        return

    print("[MIC] Adjusting for ambient noise... Please wait.")
    with mic as source:
        r.adjust_for_ambient_noise(source, duration=2)
    print("[MIC] Local microphone listening active (--local-mic).")
    while True:
        with mic as source:
            try:
                print("\n[MIC] Listening...")
                audio = r.listen(source, timeout=5, phrase_time_limit=10)
                print("[MIC] Processing speech...")
                pcm = audio.get_raw_data(convert_rate=SAMPLE_RATE_HZ, convert_width=SAMPLE_WIDTH_BYTES)
                _recognize_and_forward(r, pcm, language)
            except sr.WaitTimeoutError:
                pass
            except Exception as e:
                print(f"[MIC] Unexpected error: {e}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-mic", action="store_true",
                         help="Use this machine's own microphone instead of the phone's.")
    parser.add_argument("--language", default="en-US",
                         help="recognize_google locale code, e.g. en-US, hi-IN.")
    args = parser.parse_args()

    if args.local_mic:
        listen_from_local_mic(language=args.language)
    else:
        listen_from_phone(language=args.language)
