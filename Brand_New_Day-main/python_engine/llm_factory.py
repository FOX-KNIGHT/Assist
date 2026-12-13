import os

def get_llm(temperature=0.5):
    use_google = bool(os.getenv("GOOGLE_API_KEY"))
    if use_google:
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
            print("[LLM FACTORY] Using Google Gemini.")
            # Deep-scan fix: this was "gemini-1.5-flash". Verified against Google's current
            # model/deprecation pages (searched during this pass, Aug 2026) — the entire Gemini
            # 1.5 family is already fully shut down; every call returns HTTP 404. Because
            # ChatGoogleGenerativeAI doesn't validate the model name at construction, get_llm()
            # was still returning what looked like a working LLM — the failure only surfaced on
            # the first real query, at whichever call site's try/except caught it, silently
            # discarding the whole point of setting GOOGLE_API_KEY. gemini-3.5-flash is a current
            # stable model with no announced shutdown date as of this fix; Gemini model strings
            # are reassigned periodically, so this is worth re-checking against
            # https://ai.google.dev/gemini-api/docs/deprecations if Gemini calls ever start
            # failing again.
            return ChatGoogleGenerativeAI(model="gemini-3.5-flash", temperature=temperature)
        except ImportError:
            print("[LLM FACTORY] Google GenAI library missing. Falling back to Ollama.")
            pass
            
    # Local Fallback
    try:
        from langchain_community.chat_models import ChatOllama
        print("[LLM FACTORY] Using Local Ollama (llama3) Fallback.")
        return ChatOllama(model="llama3", temperature=temperature)
    except ImportError as e:
        print(f"[LLM FACTORY] Ollama fallback failed: {e}")
        return None
