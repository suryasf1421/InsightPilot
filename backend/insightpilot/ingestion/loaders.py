"""Document loaders with section/page provenance (FR-K01)."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

SUPPORTED = {".pdf": "PDF", ".md": "MD", ".markdown": "MD", ".html": "HTML", ".htm": "HTML", ".txt": "TXT"}


class LoadError(ValueError):
    """Per-file parse failure (scanned/encrypted/unreadable/empty)."""


@dataclass
class Section:
    section: str
    page: int  # 1-indexed for PDFs, 0 for unpaged
    text: str


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    lines = [ln.strip() for ln in text.split("\n")]
    out, blank = [], 0
    for ln in lines:
        if ln:
            out.append(re.sub(r"[ \t]+", " ", ln))
            blank = 0
        else:
            blank += 1
            if blank == 1:
                out.append("")
    return "\n".join(out).strip()


_NUMBERED = re.compile(r"^\d+(\.\d+)*\.?\s+[A-Z][^.]{0,58}$")


def _is_pdf_title(line: str) -> bool:
    return 0 < len(line) <= 60 and not line.rstrip().endswith((".", ",", ";", ":")) and line[:1].isalpha() and line[:1].isupper()


def load_pdf(path: Path) -> list[Section]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
    except Exception as e:  # noqa: BLE001
        raise LoadError(f"unreadable PDF: {e.__class__.__name__}") from e
    if reader.is_encrypted:
        raise LoadError("encrypted PDF is not supported")
    sections: list[Section] = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            raw = page.extract_text() or ""
        except Exception as e:  # noqa: BLE001
            raise LoadError(f"cannot extract text from page {i}: {e.__class__.__name__}") from e
        text = normalize(raw)
        if not text:
            continue
        lines = [ln for ln in text.split("\n") if ln]
        # drop running footer produced by generator/most exporters (last line containing ' - Type:')
        if lines and " - Type: " in lines[-1]:
            lines = lines[:-1]
        title = None
        if lines and (_is_pdf_title(lines[0]) or _NUMBERED.match(lines[0])):
            title = lines[0]
            lines = lines[1:]
        body = normalize(" ".join(lines))
        if not body:
            continue
        sections.append(Section(title or f"Page {i}", i, body))
    if not sections:
        raise LoadError("no extractable text (scanned or image-only PDF)")
    return sections


def load_markdown(path: Path) -> list[Section]:
    text = normalize(path.read_text(encoding="utf-8"))
    sections: list[Section] = []
    current, buf = None, []
    for ln in text.split("\n"):
        m = re.match(r"^(#{1,6})\s+(.*)$", ln)
        if m:
            if buf and "".join(buf).strip():
                sections.append(Section(current or "Document", 0, normalize("\n".join(buf))))
            current, buf = m.group(2).strip(), []
        else:
            buf.append(ln)
    if buf and "".join(buf).strip():
        sections.append(Section(current or "Document", 0, normalize("\n".join(buf))))
    return sections


def load_html(path: Path) -> list[Section]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(path.read_bytes(), "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "noscript", "template", "iframe"]):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    sections: list[Section] = []
    current, buf = None, []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "td"]):
        txt = el.get_text(" ", strip=True)
        if not txt:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            if buf:
                sections.append(Section(current or "Document", 0, normalize("\n\n".join(buf))))
            current, buf = txt, []
        else:
            buf.append(txt)
    if buf:
        sections.append(Section(current or "Document", 0, normalize("\n\n".join(buf))))
    return sections


def load_text(path: Path) -> list[Section]:
    text = normalize(path.read_text(encoding="utf-8"))
    lines = text.split("\n")
    sections: list[Section] = []
    current: str | None = lines[0] if len(lines) > 1 and len(lines[0]) <= 80 else None
    start = 1 if current else 0
    buf: list[str] = []
    for ln in lines[start:]:
        m = re.match(r"^==+\s*(.+?)\s*==+$", ln) or re.match(r"^#+\s+(.+)$", ln)
        if m:
            if buf and "".join(buf).strip():
                sections.append(Section(current or "Document", 0, normalize("\n".join(buf))))
            current, buf = m.group(1), []
        else:
            buf.append(ln)
    if buf and "".join(buf).strip():
        sections.append(Section(current or "Document", 0, normalize("\n".join(buf))))
    return sections


def load_document(path: Path) -> list[Section]:
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise LoadError(f"unsupported extension {ext}")
    try:
        if ext == ".pdf":
            secs = load_pdf(path)
        elif ext in (".md", ".markdown"):
            secs = load_markdown(path)
        elif ext in (".html", ".htm"):
            secs = load_html(path)
        else:
            secs = load_text(path)
    except UnicodeDecodeError as e:
        raise LoadError("file is not valid UTF-8 text") from e
    secs = [s for s in secs if s.text.strip()]
    if not secs:
        raise LoadError("document has no extractable text")
    return secs


def sniff_content(data: bytes, ext: str) -> str | None:
    """Return an error string if bytes do not match the declared format."""
    ext = ext.lower()
    if ext == ".pdf":
        return None if data.startswith(b"%PDF-") else "content is not a PDF"
    if b"\x00" in data:
        return "binary content in text document"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "text document is not UTF-8"
    return None
