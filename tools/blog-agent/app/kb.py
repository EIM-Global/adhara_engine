"""Knowledge base: the built-in document store (BM25 over chunks) plus an optional
external search API. Both return the same result shape so the agent doesn't care."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

import httpx

from .config import Settings
from .store import Store

_WORD = re.compile(r"[a-z0-9]+")
_STOP = set("""a an and are as at be but by for from has have if in into is it its of on or
that the their there these this to was were will with you your we our not can""".split())


def tokenize(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1]


def chunk(text: str, size: int = 1200, overlap: int = 200) -> list[str]:
    """Split on paragraphs, packing them into chunks of roughly `size` characters."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:  # a single huge paragraph
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(p[:size])
            p = p[size - overlap:]
        if len(cur) + len(p) + 2 > size and cur:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n\n" + p if overlap else p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks or [text[:size]]


@dataclass
class Hit:
    id: str
    title: str
    snippet: str
    source: str | None
    score: float

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "snippet": self.snippet,
                "source": self.source, "score": round(self.score, 3)}


class KnowledgeBase:
    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.settings = settings

    # ── built-in ────────────────────────────────────────────────
    def _local_search(self, query: str, limit: int) -> list[Hit]:
        q = tokenize(query)
        if not q:
            return []
        docs = self.store.all_kb_docs()
        units: list[tuple[dict, str, Counter]] = []
        for d in docs:
            for c in chunk(d["text"]):
                units.append((d, c, Counter(tokenize(d["title"] + " " + c))))
        if not units:
            return []
        n = len(units)
        avg = sum(sum(t.values()) for _, _, t in units) / n
        df = Counter()
        for _, _, t in units:
            df.update(set(t))
        k1, b = 1.5, 0.75
        scored: list[Hit] = []
        for d, c, t in units:
            dl = sum(t.values())
            s = 0.0
            for term in q:
                f = t.get(term, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avg))
            if s > 0:
                scored.append(Hit(d["id"], d["title"], c[:700], d.get("source"), s))
        scored.sort(key=lambda h: h.score, reverse=True)
        best: dict[str, Hit] = {}
        for h in scored:  # best chunk per document first, then extra chunks
            best.setdefault(h.id, h)
        ordered = list(best.values()) + [h for h in scored if best.get(h.id) is not h]
        return ordered[:limit]

    # ── external ────────────────────────────────────────────────
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.settings.kb_http_token}"} if self.settings.kb_http_token else {}

    def _remote_search(self, query: str, limit: int) -> list[Hit]:
        r = httpx.get(f"{self.settings.kb_http_url}/search", params={"q": query, "limit": limit},
                      headers=self._headers(), timeout=20)
        r.raise_for_status()
        out = []
        for i, item in enumerate(r.json().get("results", [])):
            out.append(Hit(f"ext:{item.get('id')}", item.get("title") or "Untitled",
                           (item.get("snippet") or item.get("text") or "")[:700],
                           item.get("url") or item.get("source"), float(item.get("score") or limit - i)))
        return out

    # ── public API ──────────────────────────────────────────────
    def search(self, query: str, limit: int = 5) -> list[dict]:
        hits = self._local_search(query, limit)
        errors = []
        if self.settings.kb_http_url:
            try:
                hits += self._remote_search(query, limit)
            except Exception as e:  # an outage shouldn't stop the writer
                errors.append(f"external knowledge base unavailable: {e}")
        results = [h.as_dict() for h in hits[: limit * 2]]
        return results if not errors else results + [{"error": errors[0]}]

    def read(self, doc_id: str, max_chars: int = 12000) -> dict | None:
        if doc_id.startswith("ext:"):
            if not self.settings.kb_http_url:
                return None
            r = httpx.get(f"{self.settings.kb_http_url}/documents/{doc_id[4:]}",
                          headers=self._headers(), timeout=20)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            d = r.json()
            text = d.get("text") or d.get("content") or ""
            return {"id": doc_id, "title": d.get("title"), "source": d.get("url"),
                    "text": text[:max_chars], "truncated": len(text) > max_chars}
        d = self.store.get_kb_doc(doc_id)
        if not d:
            return None
        return {"id": d["id"], "title": d["title"], "source": d["source"],
                "text": d["text"][:max_chars], "truncated": len(d["text"]) > max_chars}
