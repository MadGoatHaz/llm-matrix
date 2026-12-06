"""GPU name normalization + fuzzy matching (P2 Enhancement 1).

The single PYTHON source of truth for the GPU matching semantics that
``js/gpu-lookup.js`` (the GPU quick-lookup page) and ``js/rigs.js`` (the
rigs gallery search) mirror client-side — one semantics, two surfaces
(the same arrangement the verdict bands share between
``tools/site/curation.py`` and ``js/recommend.js``).
``tests/test_gpu_lookup.py`` pins the Python/JS parity on a shared
corpus, so the two surfaces can never drift.

The most common forum question is "what runs well on 4x R9700?" — the
lookup has to survive real-world spelling:

* ``4090`` matches ``RTX 4090`` (the series number alone);
* ``R9700`` matches ``RX 9700`` (AMD's RX prefix and the R-series share
  numbers — the ``rx<N>`` -> ``r<N>`` canon alias);
* ``M4`` matches ``M4 Max`` (a chip-family prefix matches its bins);
* an ``R9700`` query matches a ``2 x R9700`` haystack (multiplier noise).

Vendor words are NOT stripped (``canon("AMD R9700")`` is ``amdr9700``):
matching still reaches across — ``r9700`` is a substring of
``amdr9700`` — but the popularity chips keep the dataset's own model
strings ("AMD R9700" and "R9700" stay separate chips).

Semantics (documented; the JS mirrors them exactly):

* :func:`canon` — lowercase, drop every non-alphanumeric, then apply the
  RX/R alias (``rx9700`` -> ``r9700``).
* :func:`gpu_match` — True when the canonicalized query (length >= 2) is
  a substring of the canonicalized haystack, OR every query token of
  length >= 2 canonicalizes into the canonicalized haystack (the token
  path rescues queries carrying multiplier noise the whole-string path
  cannot: ``2x r9700``). An empty/meaningless query (canon shorter than
  2, no token of length >= 2) never matches — no wildcard behavior.
* Substring semantics give PRECISION over recall on family queries:
  ``M4`` matches ``M4 Max`` / ``M4 Pro`` / ``M4``, but ``M4 Max`` does
  NOT match an ``M4`` rig (a Max is a specific bin, not a family).
"""

from __future__ import annotations

import re

#: Alphanumeric tokens (the tokenizer for both the query and haystack).
_TOKEN_RE = re.compile(r"[a-z0-9]+")

#: Everything that is not a letter or digit (the squasher).
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

#: AMD's RX prefix and the R-series share numbers ("RX 9700" == "R9700").
_RX_ALIAS_RE = re.compile(r"rx(\d)")

#: The shortest meaningful query/canon (a 1-char query — "x", "5" — is
#: noise, never a GPU name; it must not wildcard-match).
MIN_QUERY_LEN = 2


def canon(text: object) -> str:
    """The canonical comparison form: lowercased, every non-alphanumeric
    dropped, then the RX/R alias applied (``rx9700`` -> ``r9700``)."""
    s = _NON_ALNUM_RE.sub("", str(text or "").lower())
    return _RX_ALIAS_RE.sub(r"r\1", s)


def gpu_tokens(text: object) -> list[str]:
    """The canonicalized alphanumeric tokens of ``text`` (``"RTX 4090"``
    -> ``["rtx", "4090"]``; the RX/R alias applies per token — ``"rx"``
    alone carries no digit and stays). Tokens are for display/counts;
    :func:`canon` is the matcher's currency."""
    return [canon(t) for t in _TOKEN_RE.findall(str(text or "").lower())]


def gpu_match(query: object, haystack: object) -> bool:
    """True when ``query`` fuzzy-matches ``haystack`` (a GPU name vs a
    GPU-bearing string — see the module docstring for the exact
    semantics). Both sides may be ``None``/empty; an empty haystack
    never matches (nothing to match against)."""
    q = canon(query)
    h = canon(haystack)
    if not h:
        return False
    if len(q) >= MIN_QUERY_LEN and q in h:
        return True
    tokens = [t for t in _TOKEN_RE.findall(str(query or "").lower())
              if len(t) >= MIN_QUERY_LEN]
    if not tokens:
        return False
    return all(canon(t) in h for t in tokens)


def gpu_popularity(rigs: list[dict], n: int = 8) -> list[tuple[str, int]]:
    """The ``n`` most-documented GPU models, as ``(model, count)`` —
    the lookup page's "Popular GPUs" chips.

    Counted over the RIG dataset only: its ``gpu.model`` values are the
    site's one structured GPU vocabulary (submission hardware lines are
    free text — "1x RX 6800 XT 16GB + Ryzen 7 7700X…" — and make poor
    chip labels). Records collapse onto chips via :func:`canon` ("R9700"
    + "r9700" -> one chip; canon does NOT strip vendor words, so
    "AMD R9700" stays its own chip — matching still reaches across,
    "r9700" being a substring of "amdr9700"). The chip's label is the
    most frequent raw form for that canon (alphabetical, then insertion
    order, as tie-break). Order: count desc, then label asc —
    deterministic."""
    counts: dict[str, int] = {}
    forms: dict[str, dict[str, int]] = {}

    for rig in rigs:
        model = str((rig.get("gpu") or {}).get("model") or "").strip()
        if not model:
            continue
        key = canon(model)
        if not key:
            continue
        counts[key] = counts.get(key, 0) + 1
        bucket = forms.setdefault(key, {})
        bucket[model] = bucket.get(model, 0) + 1

    def label_of(key: str) -> str:
        bucket = forms[key]
        return min(bucket, key=lambda m: (-bucket[m], m.lower()))

    ordered = sorted(counts, key=lambda k: (-counts[k], label_of(k).lower()))
    return [(label_of(k), counts[k]) for k in ordered[:n]]