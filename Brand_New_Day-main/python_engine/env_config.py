"""env_config.py — tolerant parsing of tunables out of the environment (CFG-01).

Why this exists
---------------
Settings added in the 2026-09-01 passes were read as `float(os.environ.get("KEY", "default"))`.
That is a crash at module import for two entirely ordinary `.env` contents:

  * **an inline comment.** `python-dotenv` keeps everything after the `=` verbatim, so
    `ROUTINE_RECONFIRM_S=0      # 0 = never repeat` yields the *string*
    `'0      # 0 = never repeat'`, and `float()` raises `ValueError`. Observed live — it took the
    whole orchestrator down at `from main import app`, before anything could log a reason. The
    rest of this repo's `.env` has always put comments on their own lines, so nothing had hit it.
  * **a deliberately blank value.** `LLAMA_THREADS=` is the natural way to write "use the
    default", and `int('')` raises too.

A malformed tunable must not be able to stop a safety system from starting. The convention in
this repo is "degrade loudly, never crash" (see the vision-engine fallback chain, the Julia
circuit breaker, `MockBlindVision`), and these helpers extend it to configuration: an unparseable
value logs what it saw, what it is using instead, and carries on.

They also strip inline comments rather than merely surviving them, because `KEY=1  # note` is
what everyone writes and silently treating the comment as part of the value is its own trap.
"""

import os


def _raw(name: str) -> "str | None":
    """The value with any inline comment and surrounding quotes removed, or None if unusable.

    A blank value means "not set" rather than "empty string": `LLAMA_THREADS=` is how a `.env`
    expresses "let the code decide", and returning '' from here would defeat every default below.
    """
    value = os.environ.get(name)
    if value is None:
        return None
    # Everything from the first '#' is a comment. Values that legitimately contain '#' are not a
    # thing among these tunables, and the alternative — requiring quotes — is the trap this exists
    # to remove.
    value = value.split("#", 1)[0].strip().strip('"').strip("'").strip()
    return value or None


def env_float(name: str, default: float) -> float:
    raw = _raw(name)
    if raw is None:
        return float(default)
    try:
        return float(raw)
    except ValueError:
        print(f"[CONFIG] {name}={os.environ.get(name)!r} is not a number. "
              f"Using {default}.", flush=True)
        return float(default)


def env_int(name: str, default: int) -> int:
    raw = _raw(name)
    if raw is None:
        return int(default)
    try:
        return int(raw)
    except ValueError:
        # Accept "2.0" for an int setting rather than dying on it: it is obviously intended.
        try:
            return int(float(raw))
        except ValueError:
            print(f"[CONFIG] {name}={os.environ.get(name)!r} is not an integer. "
                  f"Using {default}.", flush=True)
            return int(default)


def env_bool(name: str, default: bool) -> bool:
    raw = _raw(name)
    if raw is None:
        return bool(default)
    lowered = raw.lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    print(f"[CONFIG] {name}={os.environ.get(name)!r} is not a boolean. Using {default}.",
          flush=True)
    return bool(default)


def env_str(name: str, default: str) -> str:
    raw = _raw(name)
    return default if raw is None else raw
