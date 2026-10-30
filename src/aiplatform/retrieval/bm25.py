"""In-process BM25 (dev adapter lexical search).

Statistics are computed ONLY over the candidates passed in, i.e. chunks the caller is already
allowed to see, so scores cannot leak information about restricted documents.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from aiplatform.textutil import tokenize

__all__ = ["bm25_scores", "tokenize"]


def bm25_scores(
    query: str, docs: Sequence[str], *, k1: float = 1.5, b: float = 0.75
) -> list[float]:
    """Return one BM25 score per document (0.0 when no query term matches)."""
    q_terms = list(dict.fromkeys(tokenize(query)))
    tokenized = [tokenize(d) for d in docs]
    n = len(tokenized)
    if n == 0 or not q_terms:
        return [0.0] * n
    avg_len = sum(len(t) for t in tokenized) / n or 1.0
    df = Counter(term for toks in tokenized for term in set(toks))
    scores: list[float] = []
    for toks in tokenized:
        tf = Counter(toks)
        score = 0.0
        for term in q_terms:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            freq = tf[term]
            score += idf * freq * (k1 + 1) / (freq + k1 * (1 - b + b * len(toks) / avg_len))
        scores.append(score)
    return scores
