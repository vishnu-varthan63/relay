"""Hybrid TF-IDF + lexical overlap runbook retriever."""

import re
from dataclasses import dataclass

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from relay.models import RunbookHit, RunbookORM

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


@dataclass(frozen=True)
class IndexedRunbook:
    id: str
    domain: str
    title: str
    content: str
    recommended_action: str
    tokens: frozenset[str]


class HybridRunbookRetriever:
    """Combines TF-IDF cosine similarity with exact-token Jaccard overlap."""

    def __init__(self, runbooks: list[RunbookORM]) -> None:
        self._items = [
            IndexedRunbook(
                id=rb.id,
                domain=rb.domain,
                title=rb.title,
                content=rb.content,
                recommended_action=rb.recommended_action,
                tokens=frozenset(_tokenize(f"{rb.title} {rb.domain} {rb.content}")),
            )
            for rb in runbooks
        ]
        self._vectorizer = TfidfVectorizer(ngram_range=(1, 2), stop_words="english")
        corpus = [f"{item.title}. {item.domain}. {item.content}" for item in self._items]
        self._matrix = self._vectorizer.fit_transform(corpus) if corpus else None

    def search(self, query: str, top_k: int = 3) -> list[RunbookHit]:
        """Rank runbooks using blended semantic TF-IDF (0.7) and lexical overlap (0.3)."""
        if not self._items or self._matrix is None:
            return []

        q_vec = self._vectorizer.transform([query])
        dense_scores = cosine_similarity(q_vec, self._matrix).ravel()
        q_tokens = _tokenize(query)

        scored: list[tuple[float, IndexedRunbook]] = []
        for idx, item in enumerate(self._items):
            overlap = (
                len(q_tokens & item.tokens) / max(len(q_tokens | item.tokens), 1)
                if q_tokens
                else 0.0
            )
            blended = float(np.clip(0.70 * dense_scores[idx] + 0.30 * overlap, 0.0, 1.0))
            scored.append((blended, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            RunbookHit(
                runbook_id=item.id,
                title=item.title,
                domain=item.domain,
                score=round(score, 4),
                recommended_action=item.recommended_action,
            )
            for score, item in scored[:top_k]
            if score > 0.02
        ]
