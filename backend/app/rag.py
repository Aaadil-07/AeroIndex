"""
Retrieval over the project's PUBLIC documentation (kb/*.md).

What it does
- Chunks markdown by heading. A heading ending in "?" is an FAQ entry (kept whole);
  any other heading is a documentation/glossary section.
- Hybrid search: embedding similarity (Ollama) + keyword score (idf-weighted term
  coverage plus a heading-match bonus). If embeddings are unavailable, it falls back to
  keyword-only search automatically and retries embeddings later.
- Follow-up aware: search() accepts an extra query (previous message + short follow-up)
  and keeps the best score per chunk.
- FAQ direct answers: when one FAQ clearly wins, direct_answer() returns its stored
  answer so the chatbot can reply without calling the LLM (fast, consistent, no drift).
- Hot reload: edited/added/removed .md files are picked up within a few seconds.
- Quality tools: lint_kb() checks the docs, record_miss() logs unanswered questions,
  status() is a health summary. rag_eval.py runs a retrieval test set.

Fare data is NOT stored here. Fares always come from the database tools.

Safety: only put public, user-facing text in kb/. Chunks that mention internal names
(tool names, scraping, workers, fallback, prompts...) are skipped at indexing time and
reported by lint_kb().
"""
import asyncio
import hashlib
import json
import logging
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

CHUNK_MAX_CHARS = 700
EMBED_BATCH = 16
DEFAULT_TOP_K = 3
DEFAULT_MIN_SCORE = 0.5
DEFAULT_DIRECT_MIN_SCORE = 0.8
KEYWORD_MIN_SCORE = 0.4          # relevance bar when running keyword-only (scores sit on a lower scale)
KEYWORD_DIRECT_MIN_SCORE = 0.92  # stricter direct-answer bar when running keyword-only
DIRECT_MARGIN = 0.05          # an FAQ must beat the next FAQ by this much to be answered directly
EMBED_WEIGHT = 0.6            # hybrid score = 0.6 * cosine + 0.4 * keyword
EMBED_RETRY_SECONDS = 60
RELOAD_CHECK_SECONDS = 5
SHORT_QUERY_WORDS = 6

_BLOCKED_RE = re.compile(
    r"(get_latest_fares|get_fare_analysis|refresh_live_fares|get_airfare_index|"
    r"system\s*prompt|ollama|orchestrator|scrap\w*|workers?|fallback|"
    r"api[_\s-]?key|password)",
    re.I,
)

_STOPWORDS = frozenset(
    "a an the of to in on for and or is are was were be been am do does did can could will "
    "would should i you your my me we it its this that these those what why how when where "
    "which who whom with at by from as about into than then so if not no yes please tell "
    "show give get there here".split()
)


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def _stem(token: str) -> str:
    if len(token) > 5 and token.endswith("ing"):
        token = token[:-3]
    elif len(token) > 5 and token.endswith("ed"):
        token = token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    return token


def tokenize(text: str) -> list:
    """Lowercase content words, stopwords removed, lightly stemmed."""
    words = re.findall(r"\w+", (text or "").lower())
    return [_stem(w) for w in words if len(w) > 1 and w not in _STOPWORDS]


def chunk_markdown(text: str) -> list:
    """
    Split markdown into chunks. Each chunk is a dict:
      heading, kind ("faq" if the heading ends with "?", else "doc"), answer, text
    FAQ entries are kept whole so a stored answer is never cut in half.
    """
    sections = []
    heading = ""
    buf = []

    for line in text.splitlines():
        if re.match(r"^#{1,6}\s", line):
            if buf:
                sections.append((heading, "\n".join(buf).strip()))
            heading = line.lstrip("#").strip()
            buf = []
        else:
            buf.append(line)

    if buf:
        sections.append((heading, "\n".join(buf).strip()))

    def make(h, body):
        return {
            "heading": h,
            "kind": "faq" if h.endswith("?") else "doc",
            "answer": body,
            "text": f"{h}\n{body}" if h else body,
        }

    chunks = []

    for heading, body in sections:
        if not body:
            continue

        if heading.endswith("?"):
            chunks.append(make(heading, body))
            continue

        current = ""

        for para in re.split(r"\n\s*\n", body):
            para = para.strip()
            if not para:
                continue

            if current and len(current) + len(para) + 2 > CHUNK_MAX_CHARS:
                chunks.append(make(heading, current))
                current = para
            else:
                current = f"{current}\n\n{para}" if current else para

        if current:
            chunks.append(make(heading, current))

    return chunks


def followup_query(text: str, previous_user: str = ""):
    """
    For short follow-ups ("and what about volatility?") return the previous user message
    plus this one, to be searched in addition to the message itself. None otherwise.
    """
    text = (text or "").strip()
    previous_user = (previous_user or "").strip()

    if previous_user and len(text.split()) <= SHORT_QUERY_WORDS:
        return f"{previous_user} {text}"[:500]

    return None


def lint_kb(kb_dir) -> list:
    """Return a list of problems found in the knowledge base docs (empty list = clean)."""
    kb_dir = Path(kb_dir)
    problems = []
    files = sorted(kb_dir.glob("*.md")) if kb_dir.is_dir() else []

    if not files:
        return [f"no .md files found in {kb_dir}"]

    seen_questions = {}

    for f in files:
        for chunk in chunk_markdown(f.read_text(encoding="utf-8")):
            label = f"{f.name} :: {chunk['heading'] or '(no heading)'}"

            if _BLOCKED_RE.search(chunk["text"]):
                problems.append(f"{label}: mentions internal terms (will be skipped)")

            if not chunk["heading"]:
                problems.append(f"{label}: text before the first heading")

            if chunk["kind"] == "faq":
                if len(chunk["answer"].strip()) < 20:
                    problems.append(f"{label}: answer is too short")

                key = chunk["heading"].strip().lower()
                if key in seen_questions:
                    problems.append(
                        f"{label}: duplicate question (also in {seen_questions[key]})"
                    )
                seen_questions[key] = f.name

            if len(chunk["text"]) > CHUNK_MAX_CHARS * 2:
                problems.append(f"{label}: chunk is very long; split it")

    return problems


def _normalize(vec) -> list:
    vec = [float(x) for x in vec]
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


# ---------------------------------------------------------------------------
# Knowledge base
# ---------------------------------------------------------------------------

class KnowledgeBase:
    def __init__(
        self,
        client_factory,
        embed_model: str,
        kb_dir,
        top_k: int = DEFAULT_TOP_K,
        min_score: float = DEFAULT_MIN_SCORE,
        direct_min_score: float = DEFAULT_DIRECT_MIN_SCORE,
        miss_log_path=None,
    ):
        # client_factory=None means keyword-only search (no embeddings at all).
        self._client_factory = client_factory
        self.embed_model = embed_model
        self.kb_dir = Path(kb_dir)
        self.cache_path = self.kb_dir / ".index_cache.json"
        self.top_k = top_k
        self.min_score = min_score
        self.direct_min_score = direct_min_score
        self.miss_log_path = Path(miss_log_path) if miss_log_path else None

        # nomic-embed-text works better with task prefixes
        is_nomic = "nomic" in embed_model.lower()
        self._doc_prefix = "search_document: " if is_nomic else ""
        self._query_prefix = "search_query: " if is_nomic else ""

        self._chunks = []
        self._token_sets = []
        self._heading_sets = []
        self._df = {}
        self._vecs = None
        self._built = False
        self._state_key = None
        self._last_check = 0.0
        self._embed_failed_at = None
        self._lock = asyncio.Lock()

    # -- indexing ----------------------------------------------------------

    def reload(self):
        """Force a rebuild on the next search (edits are also detected automatically)."""
        self._built = False

    def _files_state(self) -> tuple:
        if not self.kb_dir.is_dir():
            return ()

        out = []
        for f in sorted(self.kb_dir.glob("*.md")):
            try:
                st = f.stat()
                out.append((f.name, st.st_mtime_ns, st.st_size))
            except OSError:
                pass
        return tuple(out)

    def _build(self, state: tuple):
        chunks = []
        files = sorted(self.kb_dir.glob("*.md")) if self.kb_dir.is_dir() else []

        for f in files:
            try:
                text = f.read_text(encoding="utf-8")
            except OSError as exc:
                log.warning("kb: cannot read %s: %s", f.name, exc)
                continue

            for chunk in chunk_markdown(text):
                if _BLOCKED_RE.search(chunk["text"]):
                    log.warning(
                        "kb: skipped '%s' in %s because it mentions internal terms",
                        chunk["heading"], f.name,
                    )
                    continue
                chunks.append(chunk)

        df = {}
        token_sets = [set(tokenize(c["text"])) for c in chunks]
        for tokens in token_sets:
            for t in tokens:
                df[t] = df.get(t, 0) + 1

        self._chunks = chunks
        self._token_sets = token_sets
        self._heading_sets = [set(tokenize(c["heading"])) for c in chunks]
        self._df = df
        self._vecs = None
        self._embed_failed_at = None
        self._state_key = state
        self._built = True

    def _signature(self) -> str:
        parts = [self.embed_model, self._doc_prefix] + [c["text"] for c in self._chunks]
        return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()

    def _load_cache(self, signature: str):
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if data.get("signature") == signature:
                return data["vecs"]
        except (OSError, ValueError, KeyError):
            pass
        return None

    def _save_cache(self, signature: str, vecs: list):
        try:
            self.cache_path.write_text(
                json.dumps({"signature": signature, "vecs": vecs}),
                encoding="utf-8",
            )
        except OSError as exc:
            log.warning("kb: could not write cache: %s", exc)

    async def _embed(self, texts: list) -> list:
        client = self._client_factory()
        out = []

        for i in range(0, len(texts), EMBED_BATCH):
            resp = await client.embed(
                model=self.embed_model,
                input=texts[i:i + EMBED_BATCH],
            )
            vecs = getattr(resp, "embeddings", None)
            if vecs is None:
                vecs = resp["embeddings"]
            out.extend(_normalize(v) for v in vecs)

        return out

    async def _ensure_vectors(self):
        if self._vecs is not None or not self._chunks or self._client_factory is None:
            return

        if (
            self._embed_failed_at is not None
            and time.monotonic() - self._embed_failed_at < EMBED_RETRY_SECONDS
        ):
            return

        signature = self._signature()
        cached = self._load_cache(signature)

        if cached is not None and len(cached) == len(self._chunks):
            self._vecs = cached
            return

        try:
            vecs = await self._embed([self._doc_prefix + c["text"] for c in self._chunks])
        except Exception as exc:
            log.warning("kb: embeddings unavailable, using keyword search only: %s", exc)
            self._embed_failed_at = time.monotonic()
            return

        self._vecs = vecs
        self._save_cache(signature, vecs)

    async def _ensure(self):
        async with self._lock:
            now = time.monotonic()

            if not self._built or now - self._last_check >= RELOAD_CHECK_SECONDS:
                self._last_check = now
                state = self._files_state()

                if not self._built or state != self._state_key:
                    self._build(state)

            await self._ensure_vectors()

    async def warm_up(self):
        """Build (or load) the index ahead of the first question."""
        await self._ensure()

    def status(self) -> dict:
        """Small health summary for a /health endpoint."""
        return {
            "chunks": len(self._chunks),
            "faq_entries": sum(1 for c in self._chunks if c["kind"] == "faq"),
            "embeddings": self._vecs is not None,
            "mode": "hybrid" if self._vecs is not None else "keyword-only",
        }

    # -- scoring -----------------------------------------------------------

    def _idf(self, token: str) -> float:
        n = len(self._chunks)
        df = self._df.get(token, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def _lexical(self, qtokens: set) -> list:
        """idf-weighted share of query terms found in each chunk, plus a heading-match bonus."""
        if not qtokens:
            return [0.0] * len(self._chunks)

        weights = {t: self._idf(t) for t in qtokens}
        total = sum(weights.values()) or 1.0
        out = []

        for tokens, heads in zip(self._token_sets, self._heading_sets):
            coverage = sum(w for t, w in weights.items() if t in tokens) / total

            if heads:
                inter = sum(w for t, w in weights.items() if t in heads)
                union = total + sum(self._idf(t) for t in heads if t not in weights)
                jaccard = inter / union if union else 0.0
            else:
                jaccard = 0.0

            out.append(0.6 * coverage + 0.4 * jaccard)

        return out

    async def search(
        self,
        query: str,
        extra_query: str = None,
        top_k: int = None,
        apply_threshold: bool = True,
    ) -> list:
        """
        Return hits (best first). Each hit is a dict:
          heading, kind, answer, text, score, cos (None if keyword-only), lex
        Hits below min_score are dropped unless apply_threshold=False.
        """
        await self._ensure()

        queries = [q.strip() for q in (query, extra_query) if q and q.strip()]

        if not self._chunks or not queries:
            return []

        n = len(self._chunks)

        lex = [0.0] * n
        for q in queries:
            lex = [max(a, b) for a, b in zip(lex, self._lexical(set(tokenize(q))))]

        cos = None

        if self._vecs is not None:
            try:
                qvecs = await self._embed([self._query_prefix + q for q in queries])
                cos = [0.0] * n
                for qv in qvecs:
                    sims = [
                        max(0.0, sum(a * b for a, b in zip(qv, v)))
                        for v in self._vecs
                    ]
                    cos = [max(a, b) for a, b in zip(cos, sims)]
            except Exception as exc:
                log.warning("kb: query embedding failed, keyword-only for this query: %s", exc)
                cos = None

        hits = []

        for i, chunk in enumerate(self._chunks):
            if cos is not None:
                score = EMBED_WEIGHT * cos[i] + (1 - EMBED_WEIGHT) * lex[i]
            else:
                score = lex[i]

            hits.append({
                "heading": chunk["heading"],
                "kind": chunk["kind"],
                "answer": chunk["answer"],
                "text": chunk["text"],
                "score": round(score, 4),
                "cos": None if cos is None else round(cos[i], 4),
                "lex": round(lex[i], 4),
            })

        hits.sort(key=lambda h: h["score"], reverse=True)

        if apply_threshold:
            hits = [h for h in hits if self.passes(h)]

        return hits[: (top_k or self.top_k)]

    def passes(self, hit: dict) -> bool:
        """Does this hit clear the relevance bar for the mode it was scored in?"""
        bar = self.min_score if hit["cos"] is not None else min(self.min_score, KEYWORD_MIN_SCORE)
        return hit["score"] >= bar

    def direct_answer(self, hits: list):
        """
        Stored answer of the top hit if it is a clear FAQ winner, else None.
        Clear = FAQ entry, score >= direct_min_score, and ahead of any other FAQ hit.
        """
        if not hits:
            return None

        top = hits[0]

        # Keyword-only scores (embeddings down) are less reliable, so demand a near-exact match.
        needed = self.direct_min_score
        if top["cos"] is None:
            needed = max(needed, KEYWORD_DIRECT_MIN_SCORE)

        if top["kind"] != "faq" or top["score"] < needed:
            return None

        for other in hits[1:]:
            if other["kind"] == "faq" and top["score"] - other["score"] < DIRECT_MARGIN:
                return None

        return top["answer"]

    def record_miss(self, query: str):
        """Log a question the docs could not answer, so you know what to document next."""
        query = (query or "").strip()[:300]
        log.info("kb miss: %d chars, no matching documentation", len(query))

        if self.miss_log_path is None or not query:
            return

        try:
            with self.miss_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "q": query,
                }, ensure_ascii=False) + "\n")
        except OSError as exc:
            log.warning("kb: could not write miss log: %s", exc)
