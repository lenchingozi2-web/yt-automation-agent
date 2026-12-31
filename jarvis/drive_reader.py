"""Keyless, read-only Google Drive reader and text-only extractor for LenxiQ_MB_Courses."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .state_machine import (
    COURSES,
    DRIVE_FOLDER_ID,
    SafetyViolation,
    assert_drive_read_only,
)

DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

GOOGLE_DOC_MIME = "application/vnd.google-apps.document"
GOOGLE_SLIDES_MIME = "application/vnd.google-apps.presentation"
GOOGLE_FOLDER_MIME = "application/vnd.google-apps.folder"
GOOGLE_SHEET_MIME = "application/vnd.google-apps.spreadsheet"

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({
    ".txt",
    ".md",
    ".csv",
    ".docx",
    ".pptx",
    ".pdf",
    ".doc",
})

# Strict aliases per canonical course — ambiguous folders are flagged, never guessed.
COURSE_ALIASES: dict[str, tuple[str, ...]] = {
    "Anatomical Pathology": (
        "anatomical pathology",
        "anatomic pathology",
        "anat path",
        "ap",
        "histopathology",
        "morbid anatomy",
    ),
    "Chemical Pathology": (
        "chemical pathology",
        "chem path",
        "cp",
        "clinical chemistry",
        "clinical biochemistry",
    ),
    "Haematology/Immuno": (
        "haematology/immuno",
        "haematology immuno",
        "hematology/immuno",
        "hematology immuno",
        "haematology and immunology",
        "hematology and immunology",
        "haematology",
        "hematology",
        "immunology",
        "haem",
        "hm",
    ),
    "Microbiology": (
        "microbiology",
        "medical microbiology",
        "micro",
        "mm",
        "bacteriology",
        "virology",
        "parasitology",
        "mycology",
    ),
    "Pharmacology": (
        "pharmacology",
        "clinical pharmacology",
        "pharm",
        "ph",
        "therapeutics",
    ),
}

_EXAM_MARKER_RE = re.compile(
    r"(?:\bMCQ\b|\bmultiple\s+choice\b|\bquestion\s*\d+|\bQ\s*\d+[\.\):]|"
    r"\btheory\b|\bessay\b|\bpractical\b|\bospe\b|\bosce\b|\bviva\b|\bshort\s+note|"
    r"\b(?:A|B|C|D|E)\)\s+\S|\banswer\s*[:\-]|\bcorrect\s+option)",
    re.IGNORECASE,
)


def _normalize_label(raw: str) -> str:
    cleaned = re.sub(r"^\s*\d+[\.\-_\s]+", "", raw.strip().lower())
    cleaned = re.sub(r"[_&]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip(" -/")


def map_course_folder(folder_name: str) -> str | None:
    """Strictly map a Drive subfolder name to one of the 5 canonical MB courses.

    Returns None if unmapped or ambiguous (never guesses).
    """
    norm = _normalize_label(folder_name)
    if not norm:
        return None
    if re.search(r"\b(?:combined|mixed|general|misc|miscellaneous|all\s+courses)\b", norm):
        return None
    matches: set[str] = set()
    for course, aliases in COURSE_ALIASES.items():
        if norm == _normalize_label(course):
            return course
        for alias in aliases:
            a_norm = _normalize_label(alias)
            if norm == a_norm:
                matches.add(course)
            elif len(a_norm) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(a_norm)}(?![a-z0-9])", norm):
                matches.add(course)
    if len(matches) == 1:
        matched = next(iter(matches))
        # Reject ambiguous cross-course names like "Pathology and Pharmacology".
        if matched == "Pharmacology" and re.search(r"\b(?:pathology|micro|haem|hematol|immunol)\b", norm):
            return None
        return matched
    return None


def _reject_json_key_env() -> None:
    """Warn/guard against accidental Service Account JSON key usage."""
    creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if creds_path and Path(creds_path).is_file():
        try:
            payload = json.loads(Path(creds_path).read_text(encoding="utf-8"))
        except Exception:
            return
        if isinstance(payload, dict) and payload.get("type") == "service_account" and payload.get("private_key"):
            raise SafetyViolation(
                "Blocked by Auth Policy: Service Account JSON private keys are prohibited. "
                "Use keyless GitHub Actions OIDC / Workload Identity Federation (google-github-actions/auth)."
            )


def get_keyless_access_token() -> str:
    """Obtain a read-only Drive OAuth token via keyless WIF/ADC or pre-minted token."""
    _reject_json_key_env()
    direct = os.getenv("GOOGLE_OAUTH_ACCESS_TOKEN", "").strip() or os.getenv("GDRIVE_ACCESS_TOKEN", "").strip()
    if direct:
        return direct
    try:
        import google.auth
        from google.auth.transport.requests import Request as GoogleAuthRequest
    except ImportError as exc:
        raise RuntimeError(
            "google-auth is not installed locally. Run via GitHub Actions (WIF/OIDC) or set GOOGLE_OAUTH_ACCESS_TOKEN."
        ) from exc
    creds, _ = google.auth.default(scopes=[DRIVE_READONLY_SCOPE])
    creds.refresh(GoogleAuthRequest())
    if not creds.token:
        raise RuntimeError("Could not obtain keyless Google Drive access token from WIF/ADC.")
    return str(creds.token)


def _xml_text_fragments(xml_bytes: bytes) -> str:
    root = ET.fromstring(xml_bytes)
    parts: list[str] = []
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag in {"t", "instrText"} and elem.text:
            parts.append(elem.text)
        elif tag in {"p", "br", "cr", "tr"}:
            parts.append("\n")
        elif tag == "tab":
            parts.append("\t")
    text = "".join(parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_text_from_docx_bytes(data: bytes) -> str:
    """Extract text strictly from DOCX XML, ignoring all embedded images (word/media/*)."""
    chunks: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml_names = [
            name for name in sorted(zf.namelist())
            if name == "word/document.xml"
            or (name.startswith("word/header") and name.endswith(".xml"))
            or (name.startswith("word/footer") and name.endswith(".xml"))
            or name in {"word/footnotes.xml", "word/endnotes.xml"}
        ]
        for name in xml_names:
            text = _xml_text_fragments(zf.read(name))
            if text:
                chunks.append(text)
    return "\n\n".join(chunks).strip()


def extract_text_from_pptx_bytes(data: bytes) -> str:
    """Extract slide + speaker-note text strictly from PPTX XML, skipping ppt/media/* images."""
    chunks: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        slide_names = sorted(
            [n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)],
            key=lambda n: int(re.search(r"slide(\d+)\.xml", n).group(1)),  # type: ignore[union-attr]
        )
        note_names = {
            int(re.search(r"notesSlide(\d+)\.xml", n).group(1)): n  # type: ignore[union-attr]
            for n in zf.namelist()
            if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)
        }
        for name in slide_names:
            slide_num = int(re.search(r"slide(\d+)\.xml", name).group(1))  # type: ignore[union-attr]
            slide_text = _xml_text_fragments(zf.read(name))
            if slide_text:
                chunks.append(f"[Slide {slide_num}]\n{slide_text}")
            if slide_num in note_names:
                note_text = _xml_text_fragments(zf.read(note_names[slide_num]))
                if note_text:
                    chunks.append(f"[Slide {slide_num} Notes]\n{note_text}")
    return "\n\n".join(chunks).strip()


def extract_text_from_pdf_bytes(data: bytes) -> str:
    """Extract text only from PDFs using pypdf (if available); skips embedded images."""
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore[no-redef]
        except ImportError:
            raise RuntimeError("PDF text extraction requires 'pypdf' (installed automatically in GitHub Actions).")
    reader = PdfReader(io.BytesIO(data))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append(f"[Page {idx}]\n{txt}")
    return "\n\n".join(pages).strip()


def extract_text_from_doc_bytes(data: bytes) -> str:
    """Extract text from legacy binary .doc files via antiword/catdoc when available."""
    tool = shutil.which("antiword") or shutil.which("catdoc")
    if not tool:
        raise RuntimeError("Legacy .doc extraction requires antiword or catdoc.")
    with tempfile.NamedTemporaryFile(suffix=".doc", delete=True) as tmp:
        tmp.write(data)
        tmp.flush()
        proc = subprocess.run([tool, tmp.name], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(f"{Path(tool).name} failed on .doc file (rc={proc.returncode}).")
        return proc.stdout.strip()


def extract_text_from_bytes(filename: str, data: bytes, mime_type: str = "") -> str:
    """Dispatch text-only extraction by extension/mime type. Never extracts images."""
    ext = Path(filename).suffix.lower()
    if mime_type in {GOOGLE_DOC_MIME, GOOGLE_SLIDES_MIME, GOOGLE_SHEET_MIME} or ext in {".txt", ".md", ".csv"}:
        return data.decode("utf-8", errors="replace").strip()
    if ext == ".docx" or mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return extract_text_from_docx_bytes(data)
    if ext == ".pptx" or mime_type == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        return extract_text_from_pptx_bytes(data)
    if ext == ".pdf" or mime_type == "application/pdf":
        return extract_text_from_pdf_bytes(data)
    if ext == ".doc" or mime_type == "application/msword":
        return extract_text_from_doc_bytes(data)
    raise ValueError(f"Unsupported file type for text extraction: {filename} ({mime_type})")


def prioritize_high_yield_exam_text(text: str, max_chars: int = 18000) -> str:
    """Keep MCQs, theory, and practical question blocks at the front, bounded for synthesis."""
    blocks = [b.strip() for b in re.split(r"\n{2,}", text) if b.strip()]
    if not blocks:
        return ""
    high_yield = [b for b in blocks if _EXAM_MARKER_RE.search(b)]
    remainder = [b for b in blocks if not _EXAM_MARKER_RE.search(b)]
    ordered = high_yield + remainder
    selected: list[str] = []
    total = 0
    for block in ordered:
        cost = len(block) + 2
        if total + cost > max_chars and selected:
            break
        selected.append(block[: max(200, max_chars - total)])
        total += cost
    return "\n\n".join(selected).strip()


class ReadOnlyDriveClient:
    """Minimal stdlib Google Drive v3 client strictly locked to GET requests."""

    def __init__(self, access_token: str, *, root_folder_id: str = DRIVE_FOLDER_ID) -> None:
        self.access_token = access_token
        self.root_folder_id = root_folder_id

    def _get(self, path: str, params: dict[str, Any] | None = None, *, raw: bool = False) -> Any:
        assert_drive_read_only("GET")
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{DRIVE_API_BASE}{path}{query}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "User-Agent": "LenxiQ-Jarvis/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            payload = resp.read()
            return payload if raw else json.loads(payload.decode("utf-8"))

    def list_children(self, folder_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,parents)",
                "pageSize": 200,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            data = self._get("/files", params)
            items.extend(data.get("files") or [])
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return items

    def download_text(self, file_meta: dict[str, Any]) -> str:
        file_id = str(file_meta["id"])
        name = str(file_meta.get("name") or file_id)
        mime = str(file_meta.get("mimeType") or "")
        if mime in {GOOGLE_DOC_MIME, GOOGLE_SLIDES_MIME}:
            raw = self._get(f"/files/{file_id}/export", {"mimeType": "text/plain"}, raw=True)
            return extract_text_from_bytes(name, raw, mime)
        if mime == GOOGLE_SHEET_MIME:
            raw = self._get(f"/files/{file_id}/export", {"mimeType": "text/csv"}, raw=True)
            return extract_text_from_bytes(name, raw, mime)
        raw = self._get(f"/files/{file_id}", {"alt": "media", "supportsAllDrives": "true"}, raw=True)
        return extract_text_from_bytes(name, raw, mime)

    def scan_course_files(self) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
        """Recursively catalog files strictly into the 5 MB courses; flag unmapped files."""
        mapped: dict[str, list[dict[str, Any]]] = {course: [] for course in COURSES}
        unmapped: list[dict[str, Any]] = []

        def walk(folder_id: str, course: str | None, path_prefix: str) -> None:
            for item in self.list_children(folder_id):
                name = str(item.get("name") or "")
                mime = str(item.get("mimeType") or "")
                rel_path = f"{path_prefix}/{name}" if path_prefix else name
                if mime == GOOGLE_FOLDER_MIME:
                    resolved = course or map_course_folder(name)
                    if resolved is None:
                        unmapped.append({
                            "id": item["id"],
                            "name": name,
                            "path": rel_path,
                            "reason": "Unmapped or ambiguous course subfolder",
                        })
                    walk(str(item["id"]), resolved, rel_path)
                    continue
                ext = Path(name).suffix.lower()
                is_google_doc = mime in {GOOGLE_DOC_MIME, GOOGLE_SLIDES_MIME, GOOGLE_SHEET_MIME}
                if not is_google_doc and ext not in SUPPORTED_EXTENSIONS:
                    # Skip embedded image exports or non-text files cleanly.
                    continue
                entry = {
                    "id": str(item["id"]),
                    "name": name,
                    "path": rel_path,
                    "mimeType": mime,
                    "size": int(item.get("size") or 0),
                    "modifiedTime": item.get("modifiedTime"),
                    "course": course,
                }
                if course is None:
                    unmapped.append({
                        **entry,
                        "reason": "File sits outside any mapped 5-course subfolder",
                    })
                else:
                    mapped[course].append(entry)

        walk(self.root_folder_id, None, "")
        return mapped, unmapped
