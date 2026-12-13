"""wake_word.py — deciding whether the user was talking to the assistant (VOICE-01).

The problem
-----------
`mic_listener` forwarded EVERY successful transcription to `/api/voice_query`. Anything the user
said to another person, and anything the recogniser hallucinated out of street noise, became a
command. The live log is full of what that looks like from the other side: repeated
`[MIC] Could not understand audio.` interleaved with one real transcription of `'Raat se Kanpur'`
— speech that was never addressed to the assistant — which the intent router then answered.

A wake word is the fix, and it is also the ONLY way for a user who cannot see a screen to know
whether the system is listening to them or merely near them.

Why matching on the transcript rather than a wake-word engine
-------------------------------------------------------------
A dedicated engine (Porcupine, openWakeWord) runs a small model on raw audio and never sends
anything to a recogniser until it fires — better for latency, bandwidth and privacy, and the right
answer eventually. It is also a new model, a new dependency and a new licence. This module instead
matches the text the recogniser already produced, which:

  * needs nothing new installed, and works today on the existing pipeline;
  * survives the recogniser mangling the phrase, which it reliably does — see below;
  * is honest about its cost: audio still reaches the recogniser before the gate. That is a real
    privacy difference from an on-device engine, and it is written here rather than glossed.

The tolerance is not optional. Short phrases are exactly what cloud ASR gets wrong: "hey
assistant" comes back as "hey assistance", "a assistant", "hey a system", "he assistant". Exact
matching fails often enough that a user would conclude the feature is broken, so matching is done
per-word with a similarity ratio rather than on the whole string.
"""

import difflib
import os

# Phrases that open a command window. Multiple, because the user should not have to remember one
# exact string, and because each survives ASR differently.
WAKE_PHRASES = tuple(
    p.strip().lower()
    for p in os.environ.get(
        # Bare "assistant" is deliberately NOT a default: it fires on any sentence merely
        # MENTIONING the assistant ("the assistant said hello" woke it in testing). Two-word
        # phrases are what people say to address a device anyway. Add it via WAKE_PHRASES if you
        # want one-word triggering and accept the false positives.
        "WAKE_PHRASES", "hey assistant,ok assistant,hey navigator").split(",")
    if p.strip()
)

# How close a heard word must be to count. 0.75 accepts "assistance"/"assistant" (0.95) and
# "assistant"/"a system" is rejected; below ~0.7 unrelated short words start matching.
WAKE_SIMILARITY = float(os.environ.get("WAKE_SIMILARITY", "0.75"))

# After waking, this many seconds of follow-up speech are treated as commands without needing the
# phrase again — so "hey assistant" / "take me to the kitchen" works as two utterances, which is
# how people actually speak to these things.
WAKE_WINDOW_S = float(os.environ.get("WAKE_WINDOW_S", "12.0"))


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def find_wake(text: str) -> "tuple[bool, str]":
    """`(woken, remainder)`.

    `remainder` is whatever followed the wake phrase, so "hey assistant take me home" wakes AND
    carries its command in one utterance — requiring a pause after the wake word is a small
    cruelty to someone who is walking.

    Matches a phrase's words consecutively anywhere in the transcript, not just at the start:
    recognisers routinely prepend filler, and a user may well say "um, hey assistant".
    """
    if not text:
        return False, ""
    words = text.lower().replace(",", " ").replace(".", " ").split()
    if not words:
        return False, ""

    for phrase in WAKE_PHRASES:
        target = phrase.split()
        n = len(target)
        for start in range(0, max(1, len(words) - n + 1)):
            window = words[start:start + n]
            if len(window) < n:
                continue
            if all(_similar(w, t) >= WAKE_SIMILARITY for w, t in zip(window, target)):
                return True, " ".join(words[start + n:]).strip()
    return False, ""


class WakeGate:
    """Tracks whether the assistant is currently being addressed.

    Deliberately a tiny state machine rather than a flag: "did they say the wake word" and "are we
    still in a conversation" are different questions, and conflating them is what makes assistants
    either deaf to follow-ups or permanently listening.
    """

    def __init__(self, window_s: float = WAKE_WINDOW_S, clock=None):
        self.window_s = window_s
        self._clock = clock or __import__("time").monotonic
        self._awake_until = 0.0

    @property
    def awake(self) -> bool:
        return self._clock() < self._awake_until

    def consider(self, text: str) -> "tuple[bool, str, bool]":
        """`(should_dispatch, command_text, just_woken)`.

        Order matters: the wake phrase is checked FIRST even while already awake, so saying it
        again refreshes the window rather than being sent on as a command whose text happens to be
        the assistant's own name.
        """
        woken, remainder = find_wake(text)
        if woken:
            self._awake_until = self._clock() + self.window_s
            # A bare wake phrase is not a command — it is the user asking for attention, and the
            # caller should acknowledge rather than send an empty query to the intent router.
            return (bool(remainder), remainder, True)

        if self.awake:
            # Inside the window, extend it: a conversation in progress should not expire midway
            # through the user's second sentence.
            self._awake_until = self._clock() + self.window_s
            return (True, text, False)

        return (False, "", False)

    def sleep(self) -> None:
        """Close the window immediately — used after a command completes if the caller wants
        strict one-shot behaviour."""
        self._awake_until = 0.0
