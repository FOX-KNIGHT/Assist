import os
import urllib.error
import urllib.request

from env_config import env_bool, env_float, env_str

_PLACEHOLDER_KEYS = frozenset({
    "",
    "your_gemini_api_key_here",
    "your_api_key_here",
    "changeme",
    "replace_me",
    "placeholder",
    "none",
    "null",
})


def is_valid_api_key(key: str | None) -> bool:
    """Return True only when an API key looks populated (not an .env.example placeholder)."""
    if not key:
        return False
    stripped = key.strip()
    if len(stripped) < 12:
        return False
    low = stripped.lower()
    if low in _PLACEHOLDER_KEYS or low.startswith("your_") or (low.startswith("<") and low.endswith(">")):
        return False
    return True


def _ollama_reachable(base_url: str, timeout_s: float = 0.35) -> bool:
    """Quick local HTTP probe so offline hosts don't treat an absent Ollama daemon as active."""
    url = base_url.rstrip("/") + "/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return 200 <= getattr(resp, "status", 0) < 300
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


_RUNTIME_PRIVACY_PROVIDER = None


def register_privacy_provider(fn) -> None:
    """Register a callable returning live runtime privacy mode (e.g. main.g_privacy_mode)."""
    global _RUNTIME_PRIVACY_PROVIDER
    _RUNTIME_PRIVACY_PROVIDER = fn


def is_privacy_mode(privacy_mode: bool | None = None) -> bool:
    if privacy_mode is not None:
        return bool(privacy_mode)
    if env_bool("LOCAL_ONLY_PRIVACY_MODE", False):
        return True
    if callable(_RUNTIME_PRIVACY_PROVIDER):
        try:
            return bool(_RUNTIME_PRIVACY_PROVIDER())
        except Exception:
            return False
    return False


def get_llm(temperature: float = 0.5, *, privacy_mode: bool | None = None):
    """Return a configured bounded-timeout LLM client, or None when unavailable/private."""
    privacy_mode = is_privacy_mode(privacy_mode)

    api_key = os.getenv("GOOGLE_API_KEY")
    if not privacy_mode and is_valid_api_key(api_key):
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
            print("[LLM FACTORY] Using Google Gemini.")
            return ChatGoogleGenerativeAI(
                model=env_str("GEMINI_MODEL", "gemini-3.5-flash"),
                temperature=temperature,
                timeout=env_float("LLM_TIMEOUT_S", 12.0),
                max_retries=1,
            )
        except Exception as e:
            print(f"[LLM FACTORY] Google GenAI unavailable ({type(e).__name__}); checking local Ollama.")

    base_url = env_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    if _ollama_reachable(base_url):
        try:
            from langchain_community.chat_models import ChatOllama
            model = env_str("OLLAMA_MODEL", "llama3")
            print(f"[LLM FACTORY] Using Local Ollama ({model}) Fallback.")
            return ChatOllama(
                model=model,
                base_url=base_url,
                temperature=temperature,
                timeout=env_float("LLM_TIMEOUT_S", 15.0),
            )
        except Exception as e:
            print(f"[LLM FACTORY] Ollama fallback failed ({type(e).__name__}): {e}")
    else:
        print("[LLM FACTORY] Offline / no reachable LLM provider; running without LLM enrichment.")
    return None
