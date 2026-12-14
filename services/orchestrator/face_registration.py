"""face_registration.py — offering to remember someone, out loud (FACE-02).

The gap this closes
-------------------
Face recognition could already identify an approved person by name, but there was no way to GET
someone into the gallery without a laptop, a terminal and an HTTP client. In practice that meant
the system called everyone "person" forever, because the one person who could enrol a face — the
blind user — was the one person who could not use the enrolment interface.

So enrolment becomes a conversation:

    (an unfamiliar face stays in view for five seconds)
    system: "Someone I don't recognise is nearby. Do you want to register them for the future?"
    user:   "Yes"
    system: "What is their name?"
    user:   "Priya"
    system: "Registered Priya."
    ...and from then on: "Known person nearby: Priya."

Design notes that are not arbitrary
-----------------------------------
**Five seconds of CONTINUOUS presence, not five seconds of wall clock.** A face that flickers in
and out of detection — which is what walking past someone looks like to a detector — must not
accumulate toward the threshold. `note_face()` resets the moment a frame reports no face, with a
short grace period so a single dropped detection does not restart the count.

**The dwell timer only runs for a face that is actually there.** That is why the caller has to pass
`face_detected` separately from `state`: an empty corridor and an unfamiliar person both used to
report `state="unknown"`, and offering to register an empty corridor is the obvious failure of a
naive implementation.

**Nothing is enrolled without an explicit spoken yes AND a name.** A silent auto-enrol would fill
the gallery with strangers from a bus queue, and — because approval is what lets the system
announce a name — silently approving faces is precisely the impersonation route the approval gate
exists to close. The user says yes, the user gives the name, and only then does anything persist.

**The dialogue times out.** A question asked into an empty room must not leave the system waiting
forever, treating the user's next unrelated sentence as a person's name. After
`DIALOGUE_TIMEOUT_S` the offer lapses silently.

**One offer per person per cooldown.** Declining is remembered for `DECLINE_COOLDOWN_S`, so the
system does not ask again about the same colleague every five seconds for an afternoon.
"""

import re
import time as _time

# How long an unfamiliar face must be continuously visible before the offer is made. Five seconds
# is the figure in the feature request, and it is a reasonable one: shorter and the system offers
# to register everyone who walks past; longer and a genuine introduction is over before it asks.
DWELL_SECONDS = 5.0

# A detector drops a face for a frame or two constantly — a blink, a head turn, motion blur.
# Restarting the dwell on every gap would mean the threshold is never reached in real conditions,
# so a short gap is forgiven rather than treated as the person leaving.
PRESENCE_GRACE_S = 1.2

# How long the system waits for an answer before the offer lapses.
DIALOGUE_TIMEOUT_S = 20.0

# After "no", do not ask about that same face again for this long.
DECLINE_COOLDOWN_S = 300.0

# FACE-05. How long a prompt that was never answered suppresses the next one.
#
# Without this the system re-asks forever. Measured on the real state machine: prompts at
# t = 5.0, 30.5, 56.0, 81.5, 107.0 s — every DIALOGUE_TIMEOUT_S + DWELL_SECONDS — at a person who
# is simply standing there. An assistant that asks the same question every twenty-five seconds is
# one the user switches off.
#
# Shorter than DECLINE_COOLDOWN_S on purpose: silence is not a "no". The user may not have heard
# it, or may have been mid-sentence. One retry after a minute is reasonable; four an hour is not.
UNANSWERED_COOLDOWN_S = 60.0

# FACE-05. A gap longer than this ends the current ENCOUNTER.
#
# There is no identity for an unknown face — that is what makes them unknown — so "the same
# person" is approximated by "continuously present". PRESENCE_GRACE_S (1.2 s) is far too short to
# decide somebody has left and been replaced; this is the threshold at which a decline stops
# applying, so that a person who genuinely walks away and returns much later can be offered again.
ENCOUNTER_GAP_S = 20.0

# FACE-05. Automatic prompting pauses above this many simultaneous faces.
#
# The dwell tracks "an unfamiliar face is present", not WHICH one. With two strangers in shot,
# a prompt would be about whichever face happened to be largest at that instant — and the user
# has no way to know which one the assistant means. Asking an unanswerable question is worse than
# not asking. Manual registration stays available, and recognition of KNOWN faces is unaffected.
MULTI_FACE_PAUSE_AT = 2

PROMPT_MULTI_PAUSED = ("Multiple people are nearby, so I have paused automatic recognition. "
                       "Say, register this person, when you want to register someone.")
REPLY_NO_FACE = "I cannot see anyone to register right now."
REPLY_MULTI_MANUAL = ("I can see more than one person. Please face the person you want to "
                      "register, or step closer to them, and ask me again.")

PROMPT_OFFER = "Someone I don't recognise is nearby. Do you want to register them for the future?"
PROMPT_NAME = "What is their name?"
REPLY_CANCELLED = "Alright, I won't register them."
REPLY_NOT_UNDERSTOOD = "Sorry, I didn't catch the name. Say the name on its own, or say cancel."

_AFFIRMATIVE = {
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "affirmative", "please",
    "go ahead", "do it", "register", "register them", "add them", "haan", "ha",
}
_NEGATIVE = {
    "no", "nope", "nah", "don't", "dont", "cancel", "stop", "never mind", "nevermind",
    "negative", "skip", "later", "nahi",
}

# Lead-ins people actually use when giving a name, longest first so "this is my friend X" strips
# the whole phrase rather than leaving "my friend X".
_NAME_LEAD_INS = (
    "their name is", "his name is", "her name is", "the name is", "name is",
    "this is my friend", "that is my friend", "this is my", "that is my",
    "call them", "call him", "call her", "it is", "it's", "this is", "that is",
)

# Words that are never a person's name, so a stray "yes", "wait", or command following the name
# question is not enrolled as somebody called Wait / Help / Unknown.
_NOT_NAMES = (
    _AFFIRMATIVE
    | _NEGATIVE
    | {
        "person", "someone", "somebody", "register", "them",
        "wait", "hold", "help", "nobody", "none", "nothing",
        "unknown", "stranger", "anyone", "repeat", "exit", "quit",
        "pause", "resume", "mute", "louder", "quieter", "slower",
        "faster", "status", "privacy", "what", "who", "where", "why",
        "um", "uh", "err", "hmm",
    }
)

IDLE = "idle"
AWAITING_CONFIRM = "awaiting_confirm"
AWAITING_NAME = "awaiting_name"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z' ]+", " ", (text or "").lower()).strip()


def is_affirmative(text: str) -> bool:
    t = _norm(text)
    if not t:
        return False
    if t in _AFFIRMATIVE:
        return True
    # "yes please", "yeah go ahead" — an affirmative leading the sentence.
    first = t.split()[0]
    return first in _AFFIRMATIVE


def is_negative(text: str) -> bool:
    t = _norm(text)
    if not t:
        return False
    if t in _NEGATIVE:
        return True
    first = t.split()[0]
    return first in _NEGATIVE


def extract_name(text: str) -> "str | None":
    """The person's name out of a spoken answer, or None if there isn't one.

    Deliberately conservative. Enrolling the wrong string is worse than asking again: the name is
    what the system will say aloud on every future encounter, and a gallery entry called "Um Yes
    Okay" is not something a blind user can inspect and delete.
    """
    t = _norm(text)
    if not t:
        return None

    # Strip leading affirmatives and lead-in phrases REPEATEDLY, and in either order.
    #
    # A single pass in a fixed order gets "yes this is Priya" wrong — the string starts with
    # "yes", so no lead-in matches, and stripping the affirmative afterwards leaves "this is
    # priya", which enrols a person called "This Is Priya". That is exactly the sort of name the
    # system would then say aloud forever, so the loop runs until nothing more can be removed.
    for _ in range(4):  # bounded: each pass must strip something or we stop
        before = t
        for lead in _NAME_LEAD_INS:
            if t.startswith(lead + " "):
                t = t[len(lead) + 1:].strip()
                break
        parts = t.split()
        while parts and parts[0] in _AFFIRMATIVE:
            parts = parts[1:]
        t = " ".join(parts)
        if t == before:
            break

    parts = t.split()
    if not parts:
        return None
    # Names are short. Anything long is a sentence that happened to arrive here, and guessing which
    # word in it is the name is exactly the kind of confident wrongness to avoid.
    if len(parts) > 3:
        return None
    if any(p in _NOT_NAMES for p in parts):
        return None
    return " ".join(w.capitalize() for w in parts)


class FaceRegistrationDialogue:
    """Tracks an unfamiliar face and, if it stays, offers to remember it.

    Pure state and strings — it performs no I/O. The caller speaks what it returns and calls the
    face service when `pending_enrolment` appears, which keeps every branch here testable without
    a camera, a microphone or a network.
    """

    def __init__(self, clock=None):
        self._clock = clock or _time.monotonic
        self.state = IDLE
        self._present_since: float | None = None
        self._last_seen_at: float = 0.0
        self._asked_at: float = 0.0
        self._declined_until: float = 0.0
        # The frame that triggered the offer, kept so enrolment uses the picture the user was
        # actually asked about rather than whatever happens to be in shot when they answer.
        self.pending_frame_jpeg: "bytes | None" = None
        self.pending_pid: "str | None" = None
        # FACE-05. Encounter tracking. An unknown face has no identity by definition, so "the same
        # person" is approximated by "continuously present": a gap longer than ENCOUNTER_GAP_S
        # ends the encounter and clears its decline.
        self._encounter_id = 0
        self._declined_encounter = None
        self._auto_paused_multi = False
        self._multi_notice_sent = False
        # FACE-05. Set by a spoken "register this person" - bypasses the dwell entirely.
        self._manual_request = False
        self.last_face_count = 0

    # -- vision side ---------------------------------------------------------------------

    def note_face(self, *, face_detected: bool, state: str,
                  frame_jpeg: "bytes | None" = None,
                  face_count: "int | None" = None) -> "str | None":
        """Feed one recognition result in. Returns a sentence to speak, or None.

        `state` is the service's "known" / "seen" / "unknown".
        `face_count` is how many faces the detector found (FACE-05, multi-person pause).
        """
        now = self._clock()
        if face_count is not None:
            self.last_face_count = face_count

        # FACE-05: expire a lapsed prompt HERE, driven by perception.
        #
        # `awaiting_answer` used to be the only thing applying DIALOGUE_TIMEOUT_S, and it is only
        # ever evaluated on the voice path. So when the answer never arrived - exactly what
        # happened while the wake gate was swallowing "no" (VOICE-03) - the dialogue sat in
        # AWAITING_CONFIRM forever and NOBODY could be registered for the rest of the session.
        # Perception ticks reliably; the voice path does not. The timeout belongs here.
        self._expire_lapsed(now)

        # A recognised, approved person is not a candidate: they are already in the gallery.
        if not face_detected or state == "known":
            # Forgive a brief detection gap before deciding the person has gone (PRESENCE_GRACE_S).
            if self._present_since is not None and (now - self._last_seen_at) > PRESENCE_GRACE_S:
                self._present_since = None
            if self._last_seen_at and (now - self._last_seen_at) > ENCOUNTER_GAP_S:
                self._end_encounter()
            return None

        # FACE-05: a long gap ends the encounter, so a decline stops applying to whoever turns up
        # next. Checked BEFORE this sighting is recorded.
        if self._last_seen_at and (now - self._last_seen_at) > ENCOUNTER_GAP_S:
            self._end_encounter()

        self._last_seen_at = now
        if self._present_since is None:
            self._present_since = now

        # FACE-05: multiple people -> pause AUTOMATIC prompting. Recognition itself is untouched;
        # this method only ever gated the offer to enrol.
        if self.last_face_count >= MULTI_FACE_PAUSE_AT and not self._manual_request:
            self._auto_paused_multi = True
            if self.state == IDLE and not self._multi_notice_sent:
                self._multi_notice_sent = True
                return PROMPT_MULTI_PAUSED
            return None
        if self._auto_paused_multi:
            # FACE-05: coming out of the multi-person pause RESTARTS the dwell.
            #
            # Otherwise the presence accumulated while several people were in shot counts toward
            # the remaining person's five seconds, and the prompt fires the instant the second
            # person walks off — measured at t=0.0. The dwell is meant to mean "this one
            # unfamiliar person has been here alone for five seconds", which has just become true
            # for the first time.
            self._present_since = now
        self._auto_paused_multi = False

        # Only ever ask from IDLE - a dialogue already in progress must not be restarted by the
        # same face continuing to be visible, which it will be for the whole conversation.
        if self.state != IDLE:
            return None

        # FACE-05: an explicit spoken request bypasses the dwell and every cooldown. The user has
        # just asked for this by name; making them wait five more seconds would be absurd.
        if self._manual_request:
            self._manual_request = False
            return self._open_prompt(now, frame_jpeg)

        if now < self._declined_until:
            return None
        if self._declined_encounter == self._encounter_id:
            return None
        if (now - self._present_since) < DWELL_SECONDS:
            return None

        return self._open_prompt(now, frame_jpeg)

    # -- FACE-05 helpers -----------------------------------------------------------------

    def _open_prompt(self, now: float, frame_jpeg) -> str:
        self.state = AWAITING_CONFIRM
        self._asked_at = now
        self.pending_frame_jpeg = frame_jpeg
        return PROMPT_OFFER

    def _expire_lapsed(self, now: float) -> None:
        """A prompt nobody answered lapses, and counts as a soft decline for this encounter.

        Without the second half the system re-asks every DIALOGUE_TIMEOUT_S + DWELL_SECONDS
        forever - measured at t = 5.0, 30.5, 56.0, 81.5, 107.0 s at a person simply standing
        there. Silence is not a "no", so this suppression is shorter than an explicit decline.
        """
        if self.state == IDLE or not self._asked_at:
            return
        if (now - self._asked_at) <= DIALOGUE_TIMEOUT_S:
            return
        self._declined_until = now + UNANSWERED_COOLDOWN_S
        self._declined_encounter = self._encounter_id
        self._reset()

    def _end_encounter(self) -> None:
        self._encounter_id += 1
        self._present_since = None
        self._multi_notice_sent = False

    def request_manual_registration(self) -> None:
        """FACE-05. The user said "register this person". Honoured on the next sighting.

        Clears the decline too: an explicit request is newer and stronger than an earlier "no",
        and refusing to act on it because of that "no" would be the assistant arguing with the
        user about what they just asked for.
        """
        self._manual_request = True
        self._declined_until = 0.0
        self._declined_encounter = None

    @property
    def auto_paused_for_multiple_people(self) -> bool:
        return self._auto_paused_multi

    # -- voice side ----------------------------------------------------------------------

    @property
    def awaiting_answer(self) -> bool:
        """Whether the next utterance belongs to this dialogue rather than the intent router."""
        if self.state == IDLE:
            return False
        if (self._clock() - self._asked_at) > DIALOGUE_TIMEOUT_S:
            # FACE-05: go through _expire_lapsed, not a bare _reset().
            #
            # This path and note_face's both time the dialogue out, and whichever runs first wins.
            # A bare _reset() here cleared the state WITHOUT recording the lapse, so the
            # suppression never applied and the system re-asked every 25.5 s regardless -
            # measured at t = 5.0, 30.5, 56.0, 81.5, 107.0, 132.5 s. Two code paths for one
            # timeout, and only one of them remembered.
            self._expire_lapsed(self._clock())
            return False
        return True

    def handle_utterance(self, text: str) -> "tuple[bool, str, str | None]":
        """`(consumed, reply, name_to_enrol)`.

        `consumed` False means this utterance was not for us and the caller should route it
        normally — important, because swallowing an unrelated command would make the assistant
        appear to ignore the user.
        """
        if not self.awaiting_answer:
            return False, "", None

        if self.state == AWAITING_CONFIRM:
            if is_negative(text):
                self._declined_until = self._clock() + DECLINE_COOLDOWN_S
                self._declined_encounter = self._encounter_id   # FACE-05
                self._reset()
                return True, REPLY_CANCELLED, None
            if is_affirmative(text):
                # "yes, this is Priya" answers both questions at once — people do this, and asking
                # again for a name they just gave is the kind of thing that makes an assistant
                # feel deaf.
                name = extract_name(text)
                if name:
                    self._reset(keep_frame=True)
                    return True, f"Registering {name}.", name
                self.state = AWAITING_NAME
                self._asked_at = self._clock()
                return True, PROMPT_NAME, None
            # Neither yes nor no while we are holding the floor: ask once more rather than
            # enrolling on an ambiguous answer.
            self._asked_at = self._clock()
            return True, PROMPT_OFFER, None

        if self.state == AWAITING_NAME:
            if is_negative(text):
                self._declined_until = self._clock() + DECLINE_COOLDOWN_S
                self._declined_encounter = self._encounter_id   # FACE-05
                self._reset()
                return True, REPLY_CANCELLED, None
            name = extract_name(text)
            if not name:
                self._asked_at = self._clock()
                return True, REPLY_NOT_UNDERSTOOD, None
            self._reset(keep_frame=True)
            return True, f"Registering {name}.", name

        return False, "", None

    # -- bookkeeping ---------------------------------------------------------------------

    def enrolment_done(self, name: str, ok: bool) -> str:
        self.pending_frame_jpeg = None
        return f"Registered {name}." if ok else f"Sorry, I could not register {name}."

    def _reset(self, keep_frame: bool = False) -> None:
        self.state = IDLE
        self._present_since = None
        self._asked_at = 0.0
        if not keep_frame:
            self.pending_frame_jpeg = None
