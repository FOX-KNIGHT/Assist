import math
import os
import threading
import time
import json
from dotenv import load_dotenv
import chromadb
from datetime import datetime

try:
    from sentence_transformers import SentenceTransformer
    HAS_SENTENCE_TRANSFORMERS = True
except ImportError:
    HAS_SENTENCE_TRANSFORMERS = False

try:
    from langchain.prompts import PromptTemplate
    HAS_LANGCHAIN = True
except ImportError:
    HAS_LANGCHAIN = False

load_dotenv()

try:
    # Subclassing gives us `embed_query` and Chroma's own validation wrapper around `__call__`.
    # A bare duck-typed class is accepted by `get_or_create_collection` and then fails at query
    # time with AttributeError, so inherit rather than imitate.
    from chromadb.api.types import EmbeddingFunction as _ChromaEmbeddingFunction
except ImportError:  # pragma: no cover - older/newer chromadb layouts
    _ChromaEmbeddingFunction = object


class LexicalEmbeddingFunction(_ChromaEmbeddingFunction):
    """Offline, download-free embedding fallback for ChromaDB.

    GAP-7: without `sentence-transformers` installed, this module passed no embedding function to
    ChromaDB, so every `.query(query_texts=...)` fell through to Chroma's *default* embedder —
    which downloads a 79 MB ONNX MiniLM from the network on first use. On a device with a weak or
    absent connection (i.e. the field conditions this product is built for) the very first voice
    query blocked the request thread for hours with no error and no timeout. An assistive system
    that hangs is worse than one that says it cannot help.

    This replaces that with a hashed bag-of-words projection: deterministic, offline, ~microseconds,
    no weights. It is genuinely weaker than a learned embedding — it captures term overlap, not
    meaning, so "where did I leave my keys" will not match "the keyring was on the shelf". That is
    a real recall loss and `SEMANTIC_QUALITY` names it, so callers can tell the user the memory
    search is running degraded rather than implying a semantic match that did not happen.

    Install `sentence-transformers` to get the real embeddings; this exists so the absence of that
    package degrades loudly and instantly instead of hanging.
    """

    DIMENSIONS = 384          # matches all-MiniLM-L6-v2 so an existing store stays loadable
    SEMANTIC_QUALITY = "lexical-hashing (term overlap only, not semantic similarity)"

    def __init__(self, dimensions: int | None = None):
        # Chroma 1.5 warns that an embedding function without __init__ will stop being accepted.
        self.DIMENSIONS = int(dimensions or LexicalEmbeddingFunction.DIMENSIONS)

    def __call__(self, input):
        import hashlib
        import re as _re

        vectors = []
        for document in input:
            vec = [0.0] * self.DIMENSIONS
            tokens = _re.findall(r"[\w]+", str(document).lower())
            for token in tokens:
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                index = int.from_bytes(digest[:4], "big") % self.DIMENSIONS
                # Signed hashing keeps unrelated collisions from always reinforcing each other.
                sign = 1.0 if digest[4] & 1 else -1.0
                vec[index] += sign
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0.0:
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors

    @staticmethod
    def name() -> str:
        return "blind-assistant-lexical-hashing"

    def get_config(self) -> dict:
        return {"dimensions": self.DIMENSIONS}

    @staticmethod
    def build_from_config(config):
        return LexicalEmbeddingFunction((config or {}).get("dimensions"))


class RAGOrchestrator:
    def __init__(self):
        # Initialize persistent ChromaDB local storage.
        # BUG-12 fix: the path was relative ("./chroma_db"), so the vector store landed in
        # whatever directory the process happened to be launched from — running via
        # Boot-System.bat from the repo root and running `python main.py` from python_engine/
        # produced two different, silently diverging memories. Anchored to this file instead.
        # CHROMA_DB_PATH still allows an explicit override (e.g. a mounted volume in Docker).
        from env_config import env_str
        default_db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chroma_db")
        db_path = env_str("CHROMA_DB_PATH", default_db_path)
        settings = chromadb.Settings(anonymized_telemetry=False)
        if db_path == ":memory:":
            self.chroma_client = chromadb.EphemeralClient(settings=settings)
        else:
            self.chroma_client = chromadb.PersistentClient(
                path=db_path,
                settings=settings,
            )

        self.embedding_function = None
        self.semantic_search_available = False
        self._embed_dim = LexicalEmbeddingFunction.DIMENSIONS
        self._chroma_lock = threading.RLock()
        self._collection_names: dict[str, str] = {}
        self._last_scene_sig: tuple | None = None
        self._last_scene_ts: float = 0.0
        if HAS_SENTENCE_TRANSFORMERS:
            print("[RAG] Initializing local SentenceTransformer embeddings...")
            try:
                local_only = os.environ.get("RAG_ONLINE_MODEL_DOWNLOAD", "0").strip().lower() not in ("1", "true", "yes")
                self.embedding_function = SentenceTransformer(
                    "BAAI/bge-large-en-v1.5",
                    local_files_only=local_only,
                )
                dim_fn = getattr(self.embedding_function, "get_sentence_embedding_dimension", None)
                dim = dim_fn() if callable(dim_fn) else None
                self._embed_dim = int(dim) if dim else 1024
                self.semantic_search_available = True
            except Exception as e:
                print(
                    f"[RAG] SentenceTransformer unavailable locally ({type(e).__name__}: {e}) — "
                    "falling back to DEGRADED lexical mode (no network download)."
                )
                self.embedding_function = None
                self.semantic_search_available = False
                self._embed_dim = LexicalEmbeddingFunction.DIMENSIONS
        else:
            # GAP-7: see LexicalEmbeddingFunction.
            print("[RAG] sentence-transformers not installed — memory search is running in "
                  "DEGRADED lexical mode (term overlap only, no semantic matching).")

        # GAP-7: pin a download-free embedding function whenever semantic model is inactive,
        # so no Chroma call can reach the network or trigger the default S3 downloader.
        self._chroma_ef = None if self.semantic_search_available else LexicalEmbeddingFunction(self._embed_dim)

        self.memory_collection = self._get_collection("episodic_memory")
        self.spatial_collection = self._get_collection("spatial_memory")
        self.floor_plan_collection = self._get_collection("floor_plans")
        
        # Initialize the low-latency LLM via factory
        if HAS_LANGCHAIN:
            try:
                from llm_factory import get_llm
                self.llm = get_llm(temperature=0.2)
            except Exception as e:
                self.llm = None
        else:
            self.llm = None
            
        if self.llm is None:
            import logging
            logger = logging.getLogger("BlindAssistant")
            logger.warning("[RAG] WARNING: No LLM available — CoT reasoning, proactive queries, and memory summarization are disabled.")
        else:
            print(f"[RAG] Active LLM: {self.llm.__class__.__name__} - CoT reasoning and proactive queries enabled.")

    def _get_collection(self, name: str):
        """GAP-7: obtain a Chroma collection with download-free fallback & dimension safety."""
        with self._chroma_lock:
            col_name = name
            ef = self._chroma_ef
            if ef is not None:
                col = self.chroma_client.get_or_create_collection(name=col_name, embedding_function=ef)
            else:
                col = self.chroma_client.get_or_create_collection(name=col_name)
            try:
                if col.count() > 0:
                    peeked = col.peek(limit=1)
                    embs = (peeked or {}).get("embeddings") or []
                    if embs and embs[0] is not None and len(embs[0]) != self._embed_dim:
                        scoped = f"{name}_d{self._embed_dim}"
                        col = (
                            self.chroma_client.get_or_create_collection(name=scoped)
                            if ef is None
                            else self.chroma_client.get_or_create_collection(name=scoped, embedding_function=ef)
                        )
                        col_name = scoped
            except Exception:
                pass
            self._collection_names[name] = col_name
            return col

    def _safe_collection_add(self, attr_name: str, base_name: str, **kwargs):
        with self._chroma_lock:
            col = getattr(self, attr_name)
            try:
                col.add(**kwargs)
            except Exception as e:
                if "dimension" in str(e).lower():
                    scoped = self._get_collection(f"{base_name}_d{self._embed_dim}")
                    setattr(self, attr_name, scoped)
                    scoped.add(**kwargs)
                else:
                    raise

    def _safe_collection_query(self, attr_name: str, base_name: str, **kwargs):
        with self._chroma_lock:
            col = getattr(self, attr_name)
            try:
                return col.query(**kwargs)
            except Exception as e:
                if "dimension" in str(e).lower():
                    scoped = self._get_collection(f"{base_name}_d{self._embed_dim}")
                    setattr(self, attr_name, scoped)
                    return scoped.query(**kwargs)
                raise

    def _embed_documents(self, documents: list[str]) -> list[list[float]] | None:
        """Helper to generate local embeddings."""
        if self.embedding_function:
            try:
                embeddings = self.embedding_function.encode(documents)
                return [embedding.tolist() for embedding in embeddings]
            except Exception as e:
                print(f"[RAG Embed Error] {e}")
        return None

    def _embed_query(self, query: str) -> list[float] | None:
        if self.embedding_function:
            try:
                # BGE models require a prefix for asymmetric retrieval queries
                bge_query = f"Represent this sentence: {query}"
                embedding = self.embedding_function.encode(bge_query)
                return embedding.tolist()
            except Exception as e:
                print(f"[RAG Embed Error] {e}")
        return None

    # Fraction of `limit` to keep after a sweep. Evicting only the overflow made this thrash: at
    # count == limit + 1 it deleted exactly one row, so the NEXT write was over the cap again and
    # paid the whole sweep afresh. Measured live at the 1000-row cap, that sweep is 75.6 ms of
    # which 28.4 ms is `collection.get()` pulling every document and its embedding into Python —
    # on every single write, forever, once the collection first fills. Evicting down to 90% turns
    # that into one sweep per ~100 writes and leaves the amortised cost near zero. The headroom is
    # the entire point; don't "tighten" it back to the exact overflow.
    CAPACITY_EVICT_TO = 0.90

    def _enforce_capacity(self, collection, limit=1000):
        """Strict capacity limits: remove oldest entries if limit exceeded."""
        count = collection.count()
        if count > limit:
            # Evict to CAPACITY_EVICT_TO * limit rather than back to exactly `limit`.
            limit = int(limit * self.CAPACITY_EVICT_TO)
            # Simplistic strategy: delete the oldest
            # In Chroma we can get all, sort by metadata/id, and delete
            items = collection.get()
            if items and items['ids']:
                # Deep-scan fix: this crashed with ValueError on any collection whose ids don't
                # end in a numeric timestamp. Every *current* caller uses timestamp-suffixed ids
                # (obj_<ts>, scene_<ts>, cot_<ts>), so it happens to be safe today — but
                # floor_plan_collection's ids are `fp_{building_name}_{node_id}`, where node_id is
                # a semantic string like "kitchen", not a number, and nothing stops a future
                # caller from enforcing capacity on it the same way. A malformed/non-numeric
                # suffix now falls back to insertion order (still oldest-first, just without
                # timestamp precision) instead of raising out of a routine capacity sweep.
                def _sort_key(x):
                    if '_' in x:
                        try:
                            return float(x.split('_')[-1])
                        except ValueError:
                            return 0.0
                    return 0.0
                sorted_ids = sorted(items['ids'], key=_sort_key)
                to_delete = sorted_ids[:(count - limit)]
                collection.delete(ids=to_delete)
                print(f"[RAG] Enforced capacity limit on {collection.name}. Deleted {len(to_delete)} oldest items.")

    # Feature 90: Syntactic Chunking
    @staticmethod
    def syntactic_chunk(text: str, max_chars: int = 480) -> list[str]:
        """Feature 90: chunks by sentence boundary, never mid-thought.

        Fixed-token chunking routinely severs "the drain is open" from "on the left", and the
        retriever then returns half a hazard. Splitting on sentence terminators keeps each chunk
        semantically whole; over-long sentences fall back to clause boundaries, and only a clause
        that is still too long is hard-split — at which point the split is at least deliberate.

        Used by `ingest_document` so every document entering the store is chunked this way.
        """
        if not text or not text.strip():
            return []

        import re
        # Terminator followed by whitespace + capital/quote — avoids splitting "Dr. Rao" or "3.5 m".
        sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z"‘“(])', text.strip())

        chunks: list[str] = []
        current = ""
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) > max_chars:
                if current:
                    chunks.append(current.strip())
                    current = ""
                for clause in re.split(r'(?<=[;:,])\s+', sentence):
                    while len(clause) > max_chars:
                        chunks.append(clause[:max_chars].strip())
                        clause = clause[max_chars:]
                    if clause.strip():
                        chunks.append(clause.strip())
                continue
            if len(current) + len(sentence) + 1 > max_chars:
                if current:
                    chunks.append(current.strip())
                current = sentence
            else:
                current = f"{current} {sentence}".strip()

        if current.strip():
            chunks.append(current.strip())
        return chunks

    def ingest_document(self, doc_id_prefix: str, text: str, metadata: dict | None = None) -> int:
        """Ingests free text into episodic memory using Feature 90 chunking. Returns chunk count."""
        chunks = self.syntactic_chunk(text)
        if not chunks:
            return 0

        base_meta = dict(metadata or {})
        ids, metas = [], []
        for i, _ in enumerate(chunks):
            ids.append(f"{doc_id_prefix}_{datetime.now().timestamp()}_{i}")
            meta = dict(base_meta)
            meta["chunk_index"] = i
            meta["time"] = str(datetime.now())
            metas.append(meta)

        kwargs = {"documents": chunks, "metadatas": metas, "ids": ids}
        embeddings = self._embed_documents(chunks)
        if embeddings:
            kwargs["embeddings"] = embeddings
        self.memory_collection.add(**kwargs)
        return len(chunks)

    # Feature 86: Interactive Voice Manual
    def interactive_voice_manual(self, question: str) -> str:
        """Feature 86: the system explains itself, out of its own documentation.

        Indexes README.md / MVP_SCOPE.md / docs/ on first use, then answers spoken questions from
        them. This is the one RAG surface where a wrong answer is cheap and a missing answer is
        expensive, so it retrieves and quotes rather than generating — the user hears what the
        documentation actually says, attributed to the file it came from.
        """
        if not question or not question.strip():
            return "Ask me a question about how I work, and I will read you the answer."

        if not getattr(self, "_manual_indexed", False):
            indexed = self._index_manual()
            self._manual_indexed = True
            if indexed == 0:
                return ("[MANUAL UNAVAILABLE] I could not find my documentation files on this "
                        "device, so I cannot answer questions about myself.")

        try:
            kwargs = {"query_texts": [question], "n_results": 5}
            embedding = self._embed_query(question)
            if embedding:
                kwargs["query_embeddings"] = [embedding]
                del kwargs["query_texts"]
            results = self.manual_collection.query(**kwargs)
        except Exception as e:
            return f"[MANUAL UNAVAILABLE] Could not search my documentation: {e}"

        docs = (results.get("documents") or [[]])[0]
        metas = (results.get("metadatas") or [[]])[0]
        if not docs:
            return "I could not find anything about that in my manual."

        # Relevance floor. In lexical mode the nearest neighbour is always *some* chunk, so
        # without this the manual confidently reads out whichever fragment happened to be closest
        # — including a row of table pipes. Requiring real term overlap with the question means an
        # unanswerable question gets "I don't know", which is the useful answer.
        import re as _re
        stop = {"what", "when", "where", "which", "does", "do", "is", "are", "the", "a", "an",
                "how", "why", "of", "to", "in", "on", "for", "and", "or", "you", "i", "my", "it"}
        q_terms = {t for t in _re.findall(r"[a-z0-9_]+", question.lower())
                   if len(t) > 2 and t not in stop}
        if not q_terms:
            return "I could not find anything about that in my manual."

        best, best_score, best_meta = None, 0.0, {}
        for doc, meta in zip(docs, list(metas) + [{}] * len(docs)):
            terms = set(_re.findall(r"[a-z0-9_]+", str(doc).lower()))
            score = len(q_terms & terms) / len(q_terms)
            if score > best_score:
                best, best_score, best_meta = doc, score, meta or {}

        if best is None or best_score < 0.34:
            return ("I could not find that in my manual. Try asking about the boot order, "
                    "the ports I use, privacy mode, or the emergency SOS.")

        source = best_meta.get("source", "documentation")
        answer = " ".join(str(best).split())
        if len(answer) > 400:
            answer = answer[:400].rsplit(" ", 1)[0] + "…"
        return f"From {source}: {answer}"

    def _index_manual(self) -> int:
        """Indexes the repo's own documentation into a dedicated collection. Returns chunk count."""
        # GAP-7: must go through the same helper as the other three collections. Creating this one
        # bare re-armed exactly the failure that helper exists to prevent — Chroma falls back to
        # its default embedder and downloads 79 MB on the first `add`, so asking "how do you work"
        # on an offline device hung the request instead of answering it.
        self.manual_collection = self._get_collection("voice_manual")
        if self.manual_collection.count() > 0:
            return self.manual_collection.count()

        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidates = [
            os.path.join(base_dir, "README.md"),
            os.path.join(base_dir, "MVP_SCOPE.md"),
        ]
        docs_dir = os.path.join(base_dir, "docs")
        if os.path.isdir(docs_dir):
            candidates.extend(
                os.path.join(docs_dir, f) for f in sorted(os.listdir(docs_dir))
                if f.endswith(".md")
            )

        total = 0
        for path in candidates:
            if not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except OSError:
                continue

            chunks = [c for c in self.syntactic_chunk(self._strip_markdown(content), max_chars=700)
                      if self._is_readable_prose(c)]
            if not chunks:
                continue
            name = os.path.basename(path)
            ids = [f"manual_{name}_{i}" for i in range(len(chunks))]
            metas = [{"source": name, "chunk_index": i} for i in range(len(chunks))]
            kwargs = {"documents": chunks, "metadatas": metas, "ids": ids}
            embeddings = self._embed_documents(chunks)
            if embeddings:
                kwargs["embeddings"] = embeddings
            try:
                self.manual_collection.add(**kwargs)
                total += len(chunks)
            except Exception as e:
                print(f"[RAG] Manual indexing failed for {name}: {e}")

        print(f"[RAG] Voice manual indexed: {total} chunks.")
        return total

    @staticmethod
    def _strip_markdown(text: str) -> str:
        """Feature 86 support: reduce Markdown to speakable prose.

        The docs are dense with fenced code, ASCII diagrams and pipe tables. Read aloud, a table
        row is a stream of punctuation, and that is what the manual was returning. Strip the
        constructs that have no spoken form and keep the sentences.
        """
        import re as _re
        text = _re.sub(r"```.*?```", " ", text, flags=_re.DOTALL)   # fenced code
        text = _re.sub(r"^\s*\|.*$", " ", text, flags=_re.MULTILINE)  # table rows
        text = _re.sub(r"^\s*[-=*_]{3,}\s*$", " ", text, flags=_re.MULTILINE)  # rules
        text = _re.sub(r"^#{1,6}\s*", "", text, flags=_re.MULTILINE)  # heading markers
        text = _re.sub(r"`([^`]*)`", r"\1", text)                     # inline code
        text = _re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)         # links -> link text
        text = _re.sub(r"[*_]{1,3}([^*_]+)[*_]{1,3}", r"\1", text)    # emphasis
        return _re.sub(r"[ \t]+", " ", text)

    @staticmethod
    def _is_readable_prose(chunk: str) -> bool:
        """Feature 86 support: reject chunks that would be nonsense spoken aloud."""
        import re as _re
        stripped = chunk.strip()
        if len(stripped) < 60:
            return False
        letters = len(_re.findall(r"[A-Za-z]", stripped))
        # Prose is majority letters. A diagram, a checksum or a leftover table is not.
        if letters / len(stripped) < 0.65:
            return False
        return len(stripped.split()) >= 10

    # Feature 88: Federated Cross-Lingual RAG
    def cross_lingual_query(self, query: str, source_lang: str = "auto") -> dict:
        """Feature 88: the user asks in Hindi, the store is in English, the answer comes back in Hindi.

        Three stages, each of which degrades independently and says so: detect the query language,
        translate into the store's language, retrieve, translate the hit back. Translation runs
        through the LLM when one is configured; without an LLM we still *retrieve* — multilingual
        embeddings put a Hindi query near its English neighbours — and return the English text
        with an explicit note that it was not translated. A silently-untranslated answer would be
        indistinguishable from a failed retrieval, which is why the note is not optional.
        """
        result = {"query": query, "detected_lang": source_lang, "translated_query": query,
                  "answer": "", "answer_lang": "en", "translated": False, "note": ""}
        if not query or not query.strip():
            result["answer"] = "Empty query."
            return result

        detected = self.detect_language(query) if source_lang == "auto" else source_lang
        result["detected_lang"] = detected

        search_text = query
        if detected != "en" and self.llm:
            translated = self._llm_translate(query, "English")
            if translated:
                search_text = translated
                result["translated_query"] = translated

        try:
            kwargs = {"query_texts": [search_text], "n_results": 1}
            embedding = self._embed_query(search_text)
            if embedding:
                kwargs["query_embeddings"] = [embedding]
                del kwargs["query_texts"]
            hits = self.memory_collection.query(**kwargs)
        except Exception as e:
            result["answer"] = f"[RAG UNAVAILABLE] Retrieval failed: {e}"
            return result

        docs = hits.get("documents") or []
        if not docs or not docs[0]:
            result["answer"] = "I have no memory matching that."
            return result

        answer = docs[0][0]
        if detected != "en":
            if self.llm:
                back = self._llm_translate(answer, self.LANGUAGE_NAMES.get(detected, detected))
                if back:
                    result.update({"answer": back, "answer_lang": detected, "translated": True})
                    return result
            result["note"] = (f"[NOT TRANSLATED] No translation model available; "
                              f"answering in English despite a {detected} query.")

        result["answer"] = answer
        return result

    LANGUAGE_NAMES = {
        "hi": "Hindi", "bn": "Bengali", "ta": "Tamil", "te": "Telugu", "mr": "Marathi",
        "gu": "Gujarati", "kn": "Kannada", "ml": "Malayalam", "pa": "Punjabi",
        "or": "Odia", "ur": "Urdu", "en": "English",
    }

    # Unicode block starts for the Indic scripts we can identify without a dependency.
    SCRIPT_RANGES = [
        ((0x0900, 0x097F), "hi"), ((0x0980, 0x09FF), "bn"), ((0x0A00, 0x0A7F), "pa"),
        ((0x0A80, 0x0AFF), "gu"), ((0x0B00, 0x0B7F), "or"), ((0x0B80, 0x0BFF), "ta"),
        ((0x0C00, 0x0C7F), "te"), ((0x0C80, 0x0CFF), "kn"), ((0x0D00, 0x0D7F), "ml"),
        ((0x0600, 0x06FF), "ur"),
    ]

    @classmethod
    def detect_language(cls, text: str) -> str:
        """Feature 88 support: script-based language detection.

        Script detection, not language detection — it cannot separate Hindi from Marathi, which
        share Devanagari. That is a real limit and the reason this returns a best-effort code the
        caller may override; it is still enough to decide *whether* translation is needed.
        """
        if not text:
            return "en"
        counts: dict[str, int] = {}
        for ch in text:
            code = ord(ch)
            for (lo, hi), lang in cls.SCRIPT_RANGES:
                if lo <= code <= hi:
                    counts[lang] = counts.get(lang, 0) + 1
                    break
        if not counts:
            return "en"
        return max(counts.items(), key=lambda kv: kv[1])[0]

    def _llm_translate(self, text: str, target_language: str) -> str:
        if not self.llm or not HAS_LANGCHAIN:
            return ""
        try:
            prompt = PromptTemplate.from_template(
                "Translate the following into {target}. Output only the translation, "
                "no commentary.\n\n{text}"
            )
            chain = prompt | self.llm
            return chain.invoke({"target": target_language, "text": text}).content.strip()
        except Exception as e:
            print(f"[RAG] Translation failed: {e}")
            return ""

    # Feature 89: Temporal Knowledge Graphs
    def record_temporal_observation(self, entity: str, location: str,
                                    state: str = "present", timestamp: float | None = None) -> None:
        """Feature 89: tracks how the environment changes week to week.

        Episodic memory answers "what did I see"; the temporal graph answers "what changed".
        Each observation is an (entity, location, state, time) edge, and `describe_change` reads
        the sequence back as a trend — construction that appeared, a bench that vanished, a
        crossing whose signal has been broken for a fortnight. That is the layer that lets the
        system warn about a hazard *before* the camera sees it again.
        """
        if not hasattr(self, "_temporal_graph"):
            self._temporal_graph: dict[str, list[dict]] = {}
        key = f"{str(entity).lower()}@{str(location).lower()}"
        self._temporal_graph.setdefault(key, []).append({
            "entity": entity,
            "location": location,
            "state": state,
            "time": time.time() if timestamp is None else float(timestamp),
        })
        # Bound the history so a long-running device does not grow without limit.
        if len(self._temporal_graph[key]) > 200:
            self._temporal_graph[key] = self._temporal_graph[key][-200:]

    def describe_change(self, entity: str, location: str, window_days: float = 14.0) -> str:
        """Feature 89: reports what changed about an entity at a place inside the window."""
        graph = getattr(self, "_temporal_graph", {})
        key = f"{str(entity).lower()}@{str(location).lower()}"
        observations = graph.get(key, [])
        if not observations:
            return f"I have no history for {entity} at {location}."

        cutoff = time.time() - (window_days * 86400.0)
        recent = [o for o in observations if o["time"] >= cutoff]
        if not recent:
            return f"I have not seen {entity} at {location} in the last {int(window_days)} days."

        states = [o["state"] for o in recent]
        first, last = states[0], states[-1]

        if first == last:
            return (f"{entity} at {location} has been consistently {last} "
                    f"across {len(recent)} observations.")

        transitions = sum(1 for a, b in zip(states, states[1:]) if a != b)
        if transitions == 1:
            return f"{entity} at {location} changed from {first} to {last}."
        return (f"{entity} at {location} has been unstable — {transitions} changes in "
                f"{len(recent)} observations, currently {last}.")

    def temporal_summary(self, window_days: float = 14.0) -> list:
        """Feature 89: everything that changed recently, for the caregiver dashboard."""
        graph = getattr(self, "_temporal_graph", {})
        cutoff = time.time() - (window_days * 86400.0)
        changes = []
        for observations in graph.values():
            recent = [o for o in observations if o["time"] >= cutoff]
            if len(recent) < 2:
                continue
            if recent[0]["state"] != recent[-1]["state"]:
                changes.append({
                    "entity": recent[-1]["entity"],
                    "location": recent[-1]["location"],
                    "from": recent[0]["state"],
                    "to": recent[-1]["state"],
                    "observations": len(recent),
                })
        return changes

    # Feature 91: Emotional Vector Alignment
    MOOD_LEXICON = {
        "calm": ["quiet", "peaceful", "still", "gentle", "easy", "familiar"],
        "stressed": ["crowded", "loud", "traffic", "rush", "noisy", "chaotic", "horn"],
        "afraid": ["danger", "threat", "close call", "nearly", "startled", "sudden"],
        "confident": ["managed", "found", "reached", "smooth", "clear", "no problem"],
    }

    def emotionally_aligned_recall(self, current_mood: str, n_results: int = 3) -> dict:
        """Feature 91: retrieves memories that match the user's current emotional state.

        The use is specific and not decorative: when someone is frightened, the memory worth
        surfacing is the last time they were frightened *here* and what actually happened, because
        that is the memory that recalibrates the fear. When they are calm, the same retrieval
        would be intrusive.

        Alignment is lexical rather than learned — a mood lexicon scored against stored text.
        A learned affective embedding would be better and needs labelled data we do not have, so
        `method` names the approximation instead of hiding it.
        """
        mood = str(current_mood or "").strip().lower()
        result = {"mood": mood, "memories": [], "method": "lexical mood scoring (not a learned affect model)"}

        if mood not in self.MOOD_LEXICON:
            result["note"] = (f"Unknown mood '{current_mood}'. "
                              f"Known moods: {', '.join(sorted(self.MOOD_LEXICON))}.")
            return result

        try:
            stored = self.memory_collection.get()
        except Exception as e:
            result["note"] = f"[RAG UNAVAILABLE] {e}"
            return result

        documents = stored.get("documents") or []
        if not documents:
            result["note"] = "No memories stored yet."
            return result

        lexicon = self.MOOD_LEXICON[mood]
        scored = []
        for doc in documents:
            text = str(doc).lower()
            score = sum(1 for word in lexicon if word in text)
            if score > 0:
                scored.append((score, doc))

        if not scored:
            result["note"] = f"No memories align with a {mood} state."
            return result

        scored.sort(key=lambda s: -s[0])
        result["memories"] = [doc for _, doc in scored[:n_results]]
        return result

    # Feature 83: Spatial Memory & Object Logging
    def log_object(self, object_name: str, location: str):
        """Logs the location of a stationary object into spatial memory."""
        doc_id = f"obj_{datetime.now().timestamp()}"
        doc_text = f"The {object_name} was seen at {location}."
        
        embeddings = self._embed_documents([doc_text])
        kwargs = {
            "documents": [doc_text],
            "metadatas": [{"object": object_name, "time": str(datetime.now())}],
            "ids": [doc_id]
        }
        if embeddings: kwargs["embeddings"] = embeddings
        
        self.spatial_collection.add(**kwargs)
        self._enforce_capacity(self.spatial_collection, limit=500)
        print(f"[RAG] Spatial Memory Logged: {object_name} at {location}")

    def query_object(self, object_name: str) -> str:
        """Finds where an object was last seen."""
        query_text = f"Where is the {object_name}?"
        embeddings = self._embed_query(query_text)
        
        kwargs = {"query_texts": [query_text], "n_results": 1}
        if embeddings: 
            kwargs["query_embeddings"] = [embeddings]
            del kwargs["query_texts"] # Often chroma requires only one of text or embedding
            
        results = self.spatial_collection.query(**kwargs)
        
        if results['documents'] and results['documents'][0]:
            return results['documents'][0][0]
        return f"I don't remember seeing a {object_name} recently."

    SCENE_DEDUP_INTERVAL_S = 2.0

    def process_scene(self, visual_tags: list, location: str):
        """Core Episodic Memory Loop: Logs the scene and checks for proactive alerts."""
        if not visual_tags:
            return

        now_mono = time.monotonic()
        sig = (tuple(sorted(str(t) for t in visual_tags)), str(location))
        if sig == self._last_scene_sig and (now_mono - self._last_scene_ts) < self.SCENE_DEDUP_INTERVAL_S:
            return
        self._last_scene_sig = sig
        self._last_scene_ts = now_mono

        scene_desc = f"At {location}, I see: {', '.join(visual_tags)}."
        doc_id = f"scene_{datetime.now().timestamp()}"
        
        def write_task():
            embeddings = self._embed_documents([scene_desc])
            kwargs = {
                "documents": [scene_desc],
                "metadatas": [{"location": location, "time": str(datetime.now())}],
                "ids": [doc_id]
            }
            if embeddings: kwargs["embeddings"] = embeddings
            
            try:
                self._safe_collection_add("memory_collection", "episodic_memory", **kwargs)
                with self._chroma_lock:
                    self._enforce_capacity(self.memory_collection, limit=1000)

                # Feed temporal knowledge graph for long-horizon environment tracking
                for tag in visual_tags:
                    self.record_temporal_observation(str(tag), location, state="present")

                # Log critical objects to spatial memory
                if any(tag in ["keys", "wallet", "phone"] for tag in visual_tags):
                    for tag in visual_tags:
                        if tag in ["keys", "wallet", "phone"]:
                            self.log_object(tag, location)
                            
                # Check proactive RAG
                proactive_msg = self.proactive_self_querying_rag(visual_tags)
                if proactive_msg:
                    print(proactive_msg)
            except Exception as e:
                print(f"[RAG] Async write error: {e}")

        threading.Thread(target=write_task, daemon=True).start()

    # --- Phase 3 Features ---
    
    def load_floor_plan(self, building_name: str, floor_plan_data: list):
        """Feature 84: Contextual Scene Navigation."""
        print(f"[RAG] Ingesting floor plan for '{building_name}'...")
        docs, metas, ids = [], [], []
        for node in floor_plan_data:
            doc_id = f"fp_{building_name}_{node['node_id']}"
            content = f"Location: {node['name']}. {node['description']}. Connected to: {', '.join(node['connections'])}."
            docs.append(content)
            metas.append({"building": building_name, "node_id": node['node_id'], "name": node['name']})
            ids.append(doc_id)
            
        embeddings = self._embed_documents(docs)
        kwargs = {"documents": docs, "metadatas": metas, "ids": ids}
        if embeddings: kwargs["embeddings"] = embeddings
        
        self.floor_plan_collection.add(**kwargs)
        print(f"[RAG] Floor plan for '{building_name}' successfully embedded.")

    def localize_via_ocr(self, ocr_text: str, building_name: str) -> str:
        """Feature 85: OCR + RAG."""
        if not ocr_text:
            return "No text detected."
            
        print(f"[RAG] Querying floor plan for '{building_name}' using OCR text: '{ocr_text}'")
        embeddings = self._embed_query(ocr_text)
        kwargs = {"query_texts": [ocr_text], "where": {"building": building_name}, "n_results": 1}
        if embeddings:
            kwargs["query_embeddings"] = [embeddings]
            del kwargs["query_texts"]
            
        results = self.floor_plan_collection.query(**kwargs)
        
        if results['documents'] and results['documents'][0]:
            doc_content = results['documents'][0][0]
            metadata = results['metadatas'][0][0]
            return f"Localized! You are near {metadata['name']}. Context: {doc_content}"
            
        return "Could not localize based on that text."

    def temporal_consistency_monitor(self, current_tags: list, last_seen_tags: dict | None = None) -> list:
        """Feature 102: Temporal Consistency Monitor.

        BUG-10 fix: main.py calls this with a single argument on every processed frame, but
        `last_seen_tags` was a required parameter. That raised TypeError inside
        process_video_frame — which has no guard at that point — killing the /ws/stream
        connection on the very first frame. The monitor now owns its own state by default,
        which is what the single-argument call site always assumed.
        """
        if last_seen_tags is None:
            if not hasattr(self, "_last_seen_tags"):
                self._last_seen_tags = {}
            last_seen_tags = self._last_seen_tags

        valid_tags = []
        current_time = datetime.now().timestamp()

        for tag in current_tags:
            if tag in last_seen_tags:
                time_diff = current_time - last_seen_tags[tag]["time"]
                if time_diff < 0.05:
                    print(f"[RAG MONITOR] Vetoed tag '{tag}' due to rapid teleportation.")
                    continue
            last_seen_tags[tag] = {"time": current_time}
            valid_tags.append(tag)

        return valid_tags

    def synthesize(self, docs: list[str], title: str = "Memory Summary") -> str:
        """Compress multiple episodic observations into a single persisted summary."""
        cleaned = [str(d).strip() for d in (docs or []) if str(d).strip()]
        if not cleaned:
            return ""
        if self.llm and HAS_LANGCHAIN:
            try:
                prompt = PromptTemplate.from_template(
                    "Compress the following old memory logs into a concise summary retaining key facts: {logs}"
                )
                chain = prompt | self.llm
                resp = chain.invoke({"logs": json.dumps(cleaned[:20])})
                text = getattr(resp, "content", str(resp)).strip()
                if text:
                    return text
            except Exception as e:
                print(f"[RAG] Synthesize fallback ({e})")
        unique = list(dict.fromkeys(cleaned))
        joined = "; ".join(unique[:8])
        return f"{title} ({len(unique)} items): {joined[:400]}"

    def forgetting_curve_cleanup(self):
        """Feature 87: Forgetting Curve Algorithms with LLM Summarization."""
        print("[RAG] Initiating Forgetting Curve cleanup...")
        try:
            with self._chroma_lock:
                all_docs = self.memory_collection.get()
            if not all_docs or not all_docs.get('ids'):
                print("[RAG] Memory collection is empty. Nothing to clean.")
                return
                
            ids_to_delete = []
            docs_to_summarize = []
            current_time = datetime.now().timestamp()
            
            # Using 7 days threshold (604800 seconds)
            seven_days = 604800 
            
            for doc_id, meta, doc_text in zip(all_docs['ids'], all_docs['metadatas'], all_docs['documents']):
                if any(critical in doc_text.lower() for critical in ["keys", "wallet", "passport"]):
                    continue
                if isinstance(meta, dict) and meta.get("type") == "compressed_summary":
                    continue
                    
                try:
                    timestamp_str = doc_id.split('_')[1]
                    doc_time = float(timestamp_str)
                    if current_time - doc_time > seven_days:
                        ids_to_delete.append(doc_id)
                        docs_to_summarize.append(doc_text)
                except Exception:
                    pass
                    
            if ids_to_delete:
                summary_text = self.synthesize(docs_to_summarize, title="Archived episodic summary")
                if summary_text:
                    print(f"[RAG] Memory Compression Summary: {summary_text}")
                    sum_id = f"summary_{datetime.now().timestamp()}"
                    embs = self._embed_documents([summary_text])
                    sum_kwargs = {
                        "documents": [summary_text],
                        "metadatas": [{"type": "compressed_summary", "count": len(docs_to_summarize), "time": str(datetime.now())}],
                        "ids": [sum_id],
                    }
                    if embs:
                        sum_kwargs["embeddings"] = embs
                    self._safe_collection_add("memory_collection", "episodic_memory", **sum_kwargs)
                    
                with self._chroma_lock:
                    self.memory_collection.delete(ids=ids_to_delete)
                print(f"[RAG] Forgetting Curve applied: Deleted {len(ids_to_delete)} outdated episodic memories.")
            else:
                print("[RAG] Forgetting Curve applied: No memories met deletion criteria.")
                
        except Exception as e:
            print(f"[RAG] Error during Forgetting Curve cleanup: {e}")

    def proactive_self_querying_rag(self, vision_tags: list) -> str:
        """
        Feature 79: Proactive Self-Querying RAG.
        Anticipates needs based on vision context using LLM decision logic.
        """
        if not vision_tags or not self.llm:
            return ""
            
        try:
            prompt = PromptTemplate.from_template(
                """Based on these visual tags a blind user just saw: {tags}
Is there any proactive information they need from their personal knowledge base? 
(e.g., if they are near a 'bus stop', they might need 'transit schedules'. If 'pharmacy', they might need 'prescriptions').
If yes, reply with the EXACT single topic they need to query (e.g., 'transit schedule', 'prescription'). 
If no, reply with 'NONE'."""
            )
            chain = prompt | self.llm
            response = chain.invoke({"tags": ", ".join(vision_tags)}).content.strip()
            
            if response.upper() != 'NONE':
                print(f"[RAG PROACTIVE] Decided to proactively query for: {response}")
                # Now actually query the memory for this topic
                embeddings = self._embed_query(response)
                kwargs = {"query_texts": [response], "n_results": 1}
                if embeddings:
                    kwargs["query_embeddings"] = [embeddings]
                    del kwargs["query_texts"]
                    
                # We can query spatial or episodic memory based on context. Querying episodic for general info.
                res = self.memory_collection.query(**kwargs)
                if res['documents'] and res['documents'][0]:
                    return f"Proactive Info: {res['documents'][0][0]}"
            return ""
        except Exception as e:
            print(f"[RAG] Proactive Self-Query failed: {e}")
            return ""

    def evaluate_and_log_scene(self, scene_data, location: str = "Unknown", note: str = ""):
        """
        Feature 82: Chain-of-Thought (CoT) Threat Logs.
        Generates reasoning for threats and logs to episodic memory.

        BUG-11 fix: main.py dispatches this with three arguments
        (visual_cues, current_loc_string, "High urgency threat detected") but the signature
        accepted only one. Because the call is fired via loop.create_task(asyncio.to_thread(...))
        the resulting TypeError surfaced as an unretrieved-task warning and the CoT threat log
        was silently never written — exactly on the high-urgency frames that needed it most.
        `scene_data` also arrives as a list of tags, so it is normalised to text here.
        """
        raw_entities = [str(s).strip() for s in (scene_data if isinstance(scene_data, (list, tuple, set)) else [scene_data]) if str(s).strip()]
        scene_summary = ", ".join(raw_entities)
        scene_desc = f"{scene_summary} (at {location})" + (f" — {note}" if note else "")

        for ent in raw_entities[:5]:
            self.record_temporal_observation(ent, location, state="threat")

        cot_type = "threat_cot"
        if not self.llm:
            cot_reasoning = f"Detected {scene_desc}. Logged offline without LLM reasoning."
            cot_type = "threat_cot_offline"
            print(f"[RAG CoT] {cot_reasoning}")
        else:
            try:
                prompt = PromptTemplate.from_template(
                    """You are the cognitive safety engine for a visually impaired user. 
A threat was detected: '{scene}'. 
Generate a 1-sentence 'Chain of Thought' reasoning explaining WHY this is dangerous and what action should be taken.
Example: 'Detected a large object moving at high speed; trajectory intersects user in 2s, initiating evasive right-step command.'"""
                )
                chain = prompt | self.llm
                response = chain.invoke({"scene": scene_desc})
                cot_reasoning = response.content.strip()
                print(f"[RAG CoT] Logged threat reasoning: {cot_reasoning}")
            except Exception as e:
                cot_reasoning = f"Detected {scene_desc}. LLM fallback log ({type(e).__name__})."
                cot_type = "threat_cot_offline"
                print(f"[RAG CoT Error] {e}")

        try:
            doc_id = f"cot_{datetime.now().timestamp()}"
            embeddings = self._embed_documents([cot_reasoning])
            kwargs = {
                "documents": [cot_reasoning],
                "metadatas": [{"type": cot_type, "location": str(location), "time": str(datetime.now())}],
                "ids": [doc_id],
            }
            if embeddings:
                kwargs["embeddings"] = embeddings
            self._safe_collection_add("memory_collection", "episodic_memory", **kwargs)
        except Exception as e:
            print(f"[RAG CoT Persistence Error] {e}")


if __name__ == "__main__":
    rag = RAGOrchestrator()
    print("\n--- Testing CoT Threat Logging ---")
    rag.evaluate_and_log_scene("Speeding Autorickshaw approaching from front-left.")
