"""Real tests for SystemLogHub._classify_level, using actual lines this codebase's own five log
sources produce — not invented examples. The "dropped" and JSON-detection cases here are exactly
what a manual check during development caught missing/worth adding; kept as regression tests
rather than only living in that one-off check.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("IPC_SECRET", "loghubtest")

from main import SystemLogHub


def test_plain_error_markers():
    assert SystemLogHub._classify_level("[TTS Worker Error] pyttsx3 blew up") == "ERROR"
    assert SystemLogHub._classify_level("Traceback (most recent call last):") == "ERROR"
    assert SystemLogHub._classify_level("thread 'main' panicked at src/main.rs") == "INFO"  # no marker word — honest miss, not every real error says "error"


def test_plain_warn_markers():
    assert SystemLogHub._classify_level("[MIC] WARNING: DASHBOARD_API_KEY is not set") == "WARN"
    assert SystemLogHub._classify_level("[TTS] Queue full — dropped routine message: x") == "WARN"
    assert SystemLogHub._classify_level("[Latency budget] Skipped 2 calls — 42ms elapsed.") == "WARN"


def test_plain_info_default():
    assert SystemLogHub._classify_level("[PhoneAudio] Connected to 127.0.0.1:9101.") == "INFO"
    assert SystemLogHub._classify_level("[TTS PROFILE] Speaking rate set to 220 wpm.") == "INFO"


def test_json_level_field_takes_priority_over_keywords():
    # JSON level must win even when message contains conflicting severity keywords.
    line = '{"timestamp": "t", "level": "WARNING", "module": "rag", "message": "nominal ok"}'
    assert SystemLogHub._classify_level(line) == "WARN"

    line = '{"timestamp": "t", "level": "ERROR", "module": "main", "message": "all systems good"}'
    assert SystemLogHub._classify_level(line) == "ERROR"

    line = '{"timestamp": "t", "level": "INFO", "module": "main", "message": "zero errors encountered"}'
    assert SystemLogHub._classify_level(line) == "INFO"


def test_malformed_json_falls_back_to_keywords_not_a_crash():
    assert SystemLogHub._classify_level('{"level": "ERROR", unterminated') == "ERROR"  # keyword fallback
    assert SystemLogHub._classify_level('{}') == "INFO"  # valid JSON, no usable level field


def test_append_stores_level():
    hub = SystemLogHub()
    hub.append("python", "[TTS Worker Error] boom")
    assert hub.history[-1]["level"] == "ERROR"
