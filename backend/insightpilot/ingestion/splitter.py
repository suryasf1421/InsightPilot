"""Section-aware splitter (FR-K03): <=1000 chars, 150 overlap, paragraph > sentence > whitespace."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .loaders import Section

CHUNK_SIZE = 1000
OVERLAP = 150


@dataclass
class Chunk:
    chunk_id: str
    ordinal: int
    section: str
    page: int
    text: str
    text_hash: str


def _units(text: str) -> list[str]:
    """Break text into atomic units (paragraphs, else sentences, else words) each <= CHUNK_SIZE."""
    units: list[str] = []
    for para in [p.strip() for p in text.split("\n\n") if p.strip()]:
        para = " ".join(para.split())
        if len(para) <= CHUNK_SIZE:
            units.append(para)
            continue
        for sent in re.split(r"(?<=[.!?])\s+", para):
            if len(sent) <= CHUNK_SIZE:
                units.append(sent)
                continue
            buf = ""
            for w in sent.split(" "):
                while len(w) > CHUNK_SIZE:  # hard split only if needed
                    if buf:
                        units.append(buf)
                        buf = ""
                    units.append(w[:CHUNK_SIZE])
                    w = w[CHUNK_SIZE:]
                if len(buf) + len(w) + 1 > CHUNK_SIZE:
                    units.append(buf)
                    buf = w
                else:
                    buf = f"{buf} {w}".strip()
            if buf:
                units.append(buf)
    return units


def _tail_overlap(text: str) -> str:
    if len(text) <= OVERLAP:
        return text
    tail = text[-OVERLAP:]
    m = re.search(r"(?<=[.!?])\s+", tail)
    if m:
        return tail[m.end():]
    sp = tail.find(" ")
    return tail[sp + 1:] if sp >= 0 else tail


def split_section(sec: Section) -> list[str]:
    units = _units(sec.text)
    chunks: list[str] = []
    cur = ""
    for u in units:
        sep = "\n\n" if cur else ""
        if len(cur) + len(sep) + len(u) <= CHUNK_SIZE:
            cur = cur + sep + u
        else:
            if cur:
                chunks.append(cur)
                ov = _tail_overlap(cur)
                cur = (ov + "\n\n" + u) if ov and len(ov) + 2 + len(u) <= CHUNK_SIZE else u
            else:
                cur = u
    if cur.strip():
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def split_document(doc_id: str, sections: list[Section]) -> list[Chunk]:
    out: list[Chunk] = []
    n = 0
    for sec in sections:
        for text in split_section(sec):
            n += 1
            out.append(Chunk(f"{doc_id}::{n:04d}", n, sec.section, sec.page, text, hashlib.sha256(text.encode()).hexdigest()))
    return out
