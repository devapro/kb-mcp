"""Russian + English text normalization for full-text search.

FTS5 tokenizers cannot handle Russian morphology, so text is normalized in Python before it is
indexed and at query time: Cyrillic words become pymorphy3 lemmas, Latin words Snowball
English stems. Tokenization matches FTS5 `unicode61` (letters and digits; `_` and punctuation
separate words) so the normalized text re-tokenizes identically inside SQLite.
"""

from __future__ import annotations

import re
import threading
from difflib import SequenceMatcher
from functools import lru_cache

import snowballstemmer

WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
PHRASE_RE = re.compile(r'"([^"]*)"')
_CYRILLIC_ONLY = re.compile(r"^[а-яё]+$")
_LATIN_ONLY = re.compile(r"^[a-z]+$")

_morph = None
_morph_lock = threading.Lock()
_en = snowballstemmer.stemmer("english")
_en_lock = threading.Lock()


def _morph_analyzer():
    global _morph
    if _morph is None:
        with _morph_lock:
            if _morph is None:
                import pymorphy3

                _morph = pymorphy3.MorphAnalyzer()
    return _morph


@lru_cache(maxsize=200_000)
def norm_word(word: str) -> str:
    w = word.lower().replace("ё", "е")
    if _CYRILLIC_ONLY.match(w):
        return _morph_analyzer().parse(w)[0].normal_form.replace("ё", "е")
    if _LATIN_ONLY.match(w):
        with _en_lock:
            return _en.stemWord(w)
    return w


def words(text: str) -> list[str]:
    return WORD_RE.findall(text)


def normalize(text: str) -> str:
    return " ".join(norm_word(w) for w in words(text))


def norm_set(text: str) -> set[str]:
    return {norm_word(w) for w in words(text)}


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def build_fts_query(query: str) -> str | None:
    """Turn free text into a safe FTS5 expression.

    Words are OR'ed; quoted phrases stay phrases. Normalized terms match the `*_n` columns,
    original words match the original columns as prefixes (partial words, identifiers).
    FTS5 operators typed by the caller are never passed through.
    """
    phrases = [p for p in PHRASE_RE.findall(query) if words(p)]
    rest = PHRASE_RE.sub(" ", query)
    norm_parts: list[str] = []
    orig_parts: list[str] = []
    for phrase in phrases:
        ws = words(phrase)
        norm_parts.append(_quote(" ".join(norm_word(w) for w in ws)))
        orig_parts.append(_quote(" ".join(w.lower() for w in ws)))
    seen: set[str] = set()
    for w in words(rest):
        lw = w.lower()
        if lw in seen:
            continue
        seen.add(lw)
        norm_parts.append(_quote(norm_word(w)))
        orig_parts.append(_quote(lw) + "*")
    if not norm_parts:
        return None
    return (
        "{title_n tags_n summary_n body_n} : (" + " OR ".join(norm_parts) + ") OR "
        "{title tags summary body} : (" + " OR ".join(orig_parts) + ")"
    )


def make_snippet(body: str, query: str, width: int = 180) -> str:
    """A window of the original body around the first word matching the query."""
    qwords = [w.lower() for w in words(query)]
    terms = {norm_word(w) for w in qwords}
    flat = " ".join(body.split())
    for m in WORD_RE.finditer(flat):
        w = m.group(0)
        lw = w.lower()
        if norm_word(w) in terms or any(lw.startswith(p) for p in qwords):
            start = max(0, m.start() - width // 2)
            end = min(len(flat), m.end() + width // 2)
            return ("…" if start > 0 else "") + flat[start:end] + ("…" if end < len(flat) else "")
    return flat[:width] + ("…" if len(flat) > width else "")


def similarity(a: str, b: str) -> float:
    """Similarity of two short texts after normalization (max of token Jaccard and sequence ratio)."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    sa, sb = set(na.split()), set(nb.split())
    jaccard = len(sa & sb) / len(sa | sb)
    return max(jaccard, SequenceMatcher(None, na, nb).ratio())


def token_similarity(a: str, b: str) -> float:
    """Jaccard similarity over normalized word sets (0.0 if either side has no words)."""
    sa, sb = norm_set(a), norm_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)
