"""SAL AI Intelligence Suite – Persistent Long-Term Memory (Langzeitgedächtnis)."""
from __future__ import annotations

import math
import re
import uuid
from collections import Counter

from .. import db
from . import storage

_STOPWORDS = {
    "der", "die", "das", "ein", "eine", "und", "oder", "ich", "du", "er", "sie", "wir", "ihr",
    "ist", "sind", "war", "mit", "für", "auf", "von", "zu", "in", "im", "am", "an", "es", "den",
    "dem", "des", "nicht", "auch", "noch", "wie", "was", "wer", "wo", "bitte", "mir", "mich",
    "the", "and", "for", "with", "that", "this", "you", "are", "from", "have", "can", "will",
}

_MEMORY_PATTERNS = [
    re.compile(r"(?:merke dir|vergiss nicht|merk dir|remember that|note that)\s*:?\s*(.+)", re.IGNORECASE),
    re.compile(r"(?:ich heiße|mein name ist|ich bin künstler|mein künstlername ist)\s+(.{2,90})", re.IGNORECASE),
    re.compile(r"(?:mein musikstil ist|ich mache meistens|ich bevorzuge|ich arbeite an)\s+(.{3,140})", re.IGNORECASE),
]


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[a-zäöüß0-9]{3,}", (text or "").lower())
    return [w for w in words if w not in _STOPWORDS]


def list_memories(owner: str, q: str = "") -> list[dict]:
    if q.strip():
        return db.query(
            "SELECT * FROM ai_memories WHERE owner=? AND (content LIKE ? OR category LIKE ?) ORDER BY importance DESC, updated_at DESC LIMIT 200",
            (owner, f"%{q.strip()}%", f"%{q.strip()}%"),
        )
    return db.query(
        "SELECT * FROM ai_memories WHERE owner=? ORDER BY importance DESC, updated_at DESC LIMIT 200",
        (owner,),
    )


def add_memory(owner: str, content: str, category: str = "general", importance: int = 6, source_conversation_id: str | None = None) -> dict:
    clean = re.sub(r"\s+", " ", content).strip()[:400]
    if not clean:
        return {}
    # Duplikate vermeiden
    existing = db.one("SELECT * FROM ai_memories WHERE owner=? AND LOWER(content)=LOWER(?)", (owner, clean))
    if existing:
        return existing
    mid = uuid.uuid4().hex[:14]
    ts = storage.now()
    db.execute(
        "INSERT INTO ai_memories(id, owner, category, content, source_conversation_id, importance, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (mid, owner, (category or "general")[:40], clean, source_conversation_id, int(max(1, min(10, importance))), ts, ts),
    )
    return db.one("SELECT * FROM ai_memories WHERE id=?", (mid,)) or {}


def delete_memory(owner: str, mid: str) -> dict:
    db.execute("DELETE FROM ai_memories WHERE id=? AND owner=?", (mid, owner))
    return {"deleted": True}


def maybe_extract_memory(owner: str, user_message: str, conversation_id: str | None = None) -> list[dict]:
    """Erkennt explizite Erinnerungen ('Merke dir ...', Künstlername, Stilvorlieben) und speichert sie im Langzeitgedächtnis."""
    if not storage.get_llm_settings().get("auto_memory_extract", True):
        return []
    saved: list[dict] = []
    for pat in _MEMORY_PATTERNS:
        m = pat.search(user_message.strip())
        if m:
            fact = m.group(0).strip() if "ich " in m.group(0).lower() else m.group(1).strip()
            fact = fact.rstrip(".!? ")[:280]
            if len(fact) >= 4:
                cat = "preference" if any(k in fact.lower() for k in ("stil", "musik", "genre", "bevorzuge")) else "fact"
                item = add_memory(owner, fact, category=cat, importance=8, source_conversation_id=conversation_id)
                if item:
                    saved.append(item)
    return saved


def retrieve_relevant_memories(owner: str, query: str, limit: int = 6) -> list[dict]:
    """Findet die relevantesten Langzeit-Erinnerungen für die aktuelle Anfrage (BM25-ähnliches Scoring + Wichtigkeit)."""
    if not storage.get_llm_settings().get("memory_enabled", True):
        return []
    all_mems = db.query("SELECT * FROM ai_memories WHERE owner=? ORDER BY importance DESC, updated_at DESC LIMIT 250", (owner,))
    if not all_mems:
        return []

    q_toks = set(_tokens(query))
    scored: list[tuple[float, dict]] = []
    for m in all_mems:
        m_toks = Counter(_tokens(m["content"] + " " + (m.get("category") or "")))
        overlap = sum(1.0 + math.log1p(m_toks[t]) for t in q_toks if t in m_toks)
        imp_bonus = float(m.get("importance") or 5) * 0.25
        score = overlap * 2.0 + imp_bonus
        if overlap > 0 or int(m.get("importance") or 0) >= 8:
            scored.append((score, m))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [m for _, m in scored[:limit]]
