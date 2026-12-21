"""Text and image extraction for local files attached to an AI Insight request.

Files are read on the server, bounded in size and converted to plain text,
Markdown and downscaled PNG/JPEG images so the model receives readable context
instead of binary data. Nothing is persisted: the extracted content is returned
to the caller and is only sent to the model when the user starts the analysis.
"""
from __future__ import annotations

import base64
import codecs
import hashlib
import io
import logging
import math
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .web import to_text

MAX_ATTACHMENTS = 8
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_ATTACHMENT_CHARS = 30_000
MAX_ATTACHMENT_IMAGES = 4
MAX_ATTACHMENT_IMAGES_TOTAL = 12
MAX_IMAGE_DATA_CHARS = 800_000
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_DOCX_XML_BYTES = 16 * 1024 * 1024
MAX_PDF_PAGES = 600
MAX_IMAGE_DIMENSION = 1600
MAX_IMAGE_PIXELS = 2_500_000
MAX_IMAGE_SOURCE_PIXELS = 40_000_000
MIN_IMAGE_DIMENSION = 32

FORMATS = {
    ".md": "Markdown",
    ".markdown": "Markdown",
    ".txt": "Text",
    ".text": "Text",
    ".html": "HTML",
    ".htm": "HTML",
    ".docx": "Word",
    ".pdf": "PDF",
}
_EXTENSION_HINTS = "Markdown, Word (.docx), PDF, TXT or HTML"
_TRUNCATED = "\n\n[Content truncated]"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LABEL_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_V = "urn:schemas-microsoft-com:vml"
_W = f"{{{_NS_W}}}"
_A_BLIP = f"{{{_NS_A}}}blip"
_V_IMAGEDATA = f"{{{_NS_V}}}imagedata"
_R_EMBED = f"{{{_NS_R}}}embed"
_R_LINK = f"{{{_NS_R}}}link"
_R_ID = f"{{{_NS_R}}}id"

logger = logging.getLogger(__name__)

try:
    from pypdf import PdfReader
except ImportError:  # The error is reported per file when a PDF is attached.
    PdfReader = None

try:
    from PIL import Image, ImageOps
except ImportError:  # Images are skipped when Pillow is unavailable.
    Image = ImageOps = None


def clean_filename(name: str) -> str:
    """Keep only the base name and remove control characters."""
    name = name.replace("\\", "/").split("/")[-1]
    name = _CONTROL.sub("", name).strip()
    return name[:200] or "document"


def _format_for(name: str) -> str:
    ext = Path(name).suffix.lower()
    return FORMATS.get(ext, ext.lstrip(".").upper() or "File")


def _label(value: str, fallback: str) -> str:
    value = _LABEL_CONTROL.sub(" ", value).strip()
    return value[:160] or fallback


def _error(name: str, size: int, message: str) -> dict[str, Any]:
    return {
        "name": name, "format": _format_for(name), "size_bytes": size,
        "chars": 0, "truncated": False, "ok": False, "content": "", "error": message,
        "images": [], "images_truncated": False,
    }


def _decode_text(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        text = data.decode("utf-8-sig", errors="replace")
    elif data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        text = data.decode("utf-32", errors="replace")
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        sample = data[:4096]
        if b"\x00" in sample:
            even = sample[0::2].count(0)
            odd = sample[1::2].count(0)
            if even > len(sample) // 8:
                text = data.decode("utf-16-le", errors="replace")
            elif odd > len(sample) // 8:
                text = data.decode("utf-16-be", errors="replace")
            else:
                raise ValueError("The file does not look like readable text")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise ValueError("The file does not look like readable text")
    return text


def _normalize(text: str, *, pdf: bool = False) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    if pdf:
        text = _BLANK_LINES.sub("\n\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Embedded images (Word and PDF)
# ---------------------------------------------------------------------------

def _as_data_url(image: Any, fmt: str, quality: int | None = None) -> str:
    buffer = io.BytesIO()
    if fmt == "JPEG":
        image.save(buffer, "JPEG", quality=quality or 85, optimize=True)
        mime = "image/jpeg"
    else:
        image.save(buffer, "PNG", optimize=True)
        mime = "image/png"
    return f"data:{mime};base64,{base64.b64encode(buffer.getvalue()).decode('ascii')}"


def _to_rgb(image: Any) -> Any:
    if image.mode == "RGB":
        return image
    if image.mode == "RGBA":
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.getchannel("A"))
        return background
    return image.convert("RGB")


def _encode_png(image: Any) -> tuple[str, Any] | None:
    data_url = _as_data_url(image, "PNG")
    return (data_url, image) if len(data_url) <= MAX_IMAGE_DATA_CHARS else None


def _encode_jpeg(image: Any) -> tuple[str, Any] | None:
    base = _to_rgb(image)
    current = base
    for factor in (1.0, 0.8, 0.65, 0.5, 0.4):
        if factor < 1.0:
            size = (max(1, round(base.width * factor)), max(1, round(base.height * factor)))
            current = base.resize(size, Image.Resampling.LANCZOS)
        for quality in (85, 75, 65, 55):
            data_url = _as_data_url(current, "JPEG", quality)
            if len(data_url) <= MAX_IMAGE_DATA_CHARS:
                return data_url, current
    return None


def _prepare_image(name: str, data: bytes) -> tuple[dict[str, Any] | None, str]:
    """Return ``(image, reason)``; reason is ``tiny`` for decorative icons."""
    if Image is None:
        return None, "unsupported"
    if len(data) > MAX_IMAGE_BYTES:
        return None, "too_large"
    try:
        with Image.open(io.BytesIO(data)) as source:
            width, height = source.size
            if width < MIN_IMAGE_DIMENSION or height < MIN_IMAGE_DIMENSION:
                return None, "tiny"
            if width * height > MAX_IMAGE_SOURCE_PIXELS:
                return None, "too_large"
            source_format = (source.format or "").upper()
            if source_format in ("JPEG", "MPO"):
                source.draft("RGB", (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION))
            source.seek(0)
            image = ImageOps.exif_transpose(source)
            image.load()
            has_alpha = (
                image.mode in ("RGBA", "LA")
                or (image.mode == "P" and "transparency" in image.info)
            )
            image = image.convert("RGBA" if has_alpha else "RGB")
    except Exception:
        return None, "unsupported"

    try:
        width, height = image.size
        scale = min(
            1.0,
            MAX_IMAGE_DIMENSION / max(width, height),
            math.sqrt(MAX_IMAGE_PIXELS / (width * height)),
        )
        if scale < 1.0:
            size = (max(1, round(width * scale)), max(1, round(height * scale)))
            image = image.resize(size, Image.Resampling.LANCZOS)
        prefer_jpeg = source_format in ("JPEG", "MPO") and not has_alpha
        encoded = _encode_jpeg(image) if prefer_jpeg else _encode_png(image)
        if encoded is None and not prefer_jpeg:
            encoded = _encode_jpeg(image)
        if encoded is None:
            return None, "too_large"
        data_url, final = encoded
        return {
            "name": _label(name, "image"),
            "width": final.width,
            "height": final.height,
            "data_url": data_url,
        }, ""
    except Exception:
        return None, "unsupported"


class _ImageCollector:
    """Collect distinct, bounded images in document order."""

    def __init__(self, limit: int = MAX_ATTACHMENT_IMAGES) -> None:
        self.limit = limit
        self.items: list[dict[str, Any]] = []
        self.truncated = False
        self._seen: set[str] = set()

    def add(self, name: str, data: bytes) -> None:
        digest = hashlib.sha256(data).hexdigest()
        if digest in self._seen:
            return
        self._seen.add(digest)
        if len(self.items) >= self.limit:
            self.truncated = True
            return
        image, reason = _prepare_image(name, data)
        if image is not None:
            self.items.append(image)
        elif reason != "tiny":
            self.truncated = True


# ---------------------------------------------------------------------------
# Word (.docx)
# ---------------------------------------------------------------------------

def _docx_paragraph(paragraph: ET.Element) -> str:
    parts: list[str] = []

    def walk(element: ET.Element) -> None:
        for child in element:
            tag = child.tag
            if tag == f"{_W}t":
                parts.append(child.text or "")
            elif tag == f"{_W}tab":
                parts.append("\t")
            elif tag in (f"{_W}br", f"{_W}cr"):
                parts.append("\n")
            elif tag == f"{_W}noBreakHyphen":
                parts.append("-")
            elif tag in (f"{_W}instrText", f"{_W}drawing", f"{_W}pict", f"{_W}object"):
                continue
            else:
                walk(child)

    walk(paragraph)
    text = "".join(parts).strip()
    if not text:
        return ""
    prefix = ""
    properties = paragraph.find(f"{_W}pPr")
    if properties is not None:
        style = properties.find(f"{_W}pStyle")
        if style is not None:
            value = style.get(f"{_W}val", "")
            match = re.search(r"(\d)$", value)
            if value.lower().startswith("heading") and match:
                prefix = "#" * min(6, int(match.group(1))) + " "
            elif value.lower() == "title":
                prefix = "# "
        if properties.find(f"{_W}numPr") is not None:
            prefix = "- " + prefix
    return prefix + text


def _docx_cell(cell: ET.Element) -> str:
    texts = [_docx_paragraph(paragraph) for paragraph in cell.iter(f"{_W}p")]
    return " ".join(text for text in texts if text).strip()


def _docx_table(table: ET.Element) -> list[str]:
    rows = []
    for row in table.findall(f"{_W}tr"):
        cells = [_docx_cell(cell) for cell in row.findall(f"{_W}tc")]
        if any(cells):
            rows.append(" | ".join(cells))
    return rows


def _docx_blocks(container: ET.Element) -> list[str]:
    blocks: list[str] = []
    for child in container:
        if child.tag == f"{_W}p":
            text = _docx_paragraph(child)
            if text:
                blocks.append(text)
        elif child.tag == f"{_W}tbl":
            rows = _docx_table(child)
            if rows:
                blocks.append("\n".join(rows))
        elif child.tag == f"{_W}sdt":
            content = child.find(f"{_W}sdtContent")
            if content is not None:
                blocks.extend(_docx_blocks(content))
    return blocks


def _docx_relationships(archive: zipfile.ZipFile, names: set[str]) -> dict[str, str]:
    member = "word/_rels/document.xml.rels"
    if member not in names:
        return {}
    try:
        info = archive.getinfo(member)
        if info.file_size > MAX_DOCX_XML_BYTES:
            return {}
        with archive.open(info) as handle:
            raw = handle.read(MAX_DOCX_XML_BYTES + 1)
        if len(raw) > MAX_DOCX_XML_BYTES:
            return {}
        root = ET.fromstring(raw)
    except Exception:
        return {}
    relationships: dict[str, str] = {}
    for element in root:
        if not element.tag.endswith("Relationship"):
            continue
        rid = element.get("Id")
        target = element.get("Target")
        if not rid or not target or (element.get("TargetMode") or "").lower() == "external":
            continue
        target = target.replace("\\", "/")
        if target.startswith("/"):
            resolved = posixpath.normpath(target.lstrip("/"))
        else:
            resolved = posixpath.normpath(posixpath.join("word", target))
        if resolved == ".." or resolved.startswith("../") or resolved not in names:
            continue
        relationships[rid] = resolved
    return relationships


def _docx_extract(data: bytes, collector: _ImageCollector) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Not a valid Word .docx file") from exc
    with archive:
        names = set(archive.namelist())
        try:
            info = archive.getinfo("word/document.xml")
        except KeyError as exc:
            raise ValueError("Not a valid Word .docx file") from exc
        if info.file_size > MAX_DOCX_XML_BYTES:
            raise ValueError("The Word document is too large to read")
        with archive.open(info) as handle:
            xml = handle.read(MAX_DOCX_XML_BYTES + 1)
        if len(xml) > MAX_DOCX_XML_BYTES:
            raise ValueError("The Word document is too large to read")
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as exc:
            raise ValueError("The Word document could not be read") from exc
        body = root.find(f"{_W}body")
        if body is None:
            raise ValueError("Not a valid Word .docx file")
        text = _normalize("\n".join(_docx_blocks(body)))

        relationships = _docx_relationships(archive, names)
        targets: list[str] = []
        for element in root.iter():
            relationship = ""
            if element.tag == _A_BLIP:
                relationship = element.get(_R_EMBED) or element.get(_R_LINK) or ""
            elif element.tag == _V_IMAGEDATA:
                relationship = element.get(_R_ID) or ""
            target = relationships.get(relationship)
            if target and target not in targets:
                targets.append(target)
        if not targets:
            targets = sorted(
                name for name in names
                if name.startswith("word/media/") and not name.endswith("/")
            )
        for member in targets:
            if len(collector.items) >= collector.limit:
                collector.truncated = True
                break
            try:
                media = archive.getinfo(member)
                if media.file_size > MAX_IMAGE_BYTES:
                    collector.truncated = True
                    continue
                with archive.open(media) as handle:
                    raw = handle.read(MAX_IMAGE_BYTES + 1)
            except Exception:
                collector.truncated = True
                continue
            if len(raw) > MAX_IMAGE_BYTES:
                collector.truncated = True
                continue
            collector.add(_label(Path(member).name, "image"), raw)
    return text


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _pdf_extract(
    data: bytes, limit: int, collector: _ImageCollector,
) -> tuple[str, bool]:
    if PdfReader is None:
        raise ValueError("PDF support requires pypdf on the server (install requirements.txt)")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:
                unlocked = 0
            if not unlocked:
                raise ValueError("Password-protected or encrypted PDFs are not supported")
        pages = reader.pages
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("The PDF file could not be read") from exc

    parts: list[str] = []
    size = 0
    truncated = False
    for index, page in enumerate(pages):
        if index >= MAX_PDF_PAGES:
            truncated = True
            break
        if len(collector.items) >= collector.limit:
            # There are more pages after the image limit was reached.
            collector.truncated = True
        else:
            try:
                images = page.images
            except Exception:
                images = []
            for item in images:
                try:
                    raw = item.data
                    image_name = item.name
                except Exception:
                    continue
                if raw:
                    collector.add(f"Page {index + 1} · {image_name}", raw)
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        text = text.strip()
        if not text:
            continue
        parts.append(text)
        size += len(text) + 2
        if size > limit + 512:
            truncated = True
            break
    return _normalize("\n\n".join(parts), pdf=True), truncated


def extract_attachment(name: str, data: bytes, limit: int = MAX_ATTACHMENT_CHARS) -> dict[str, Any]:
    """Convert one uploaded file to bounded text and images, reporting failures per file."""
    clean = clean_filename(name)
    size = len(data)
    if size > MAX_ATTACHMENT_BYTES:
        return _error(clean, size, f"File is larger than {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB")
    ext = Path(clean).suffix.lower()
    if ext == ".doc":
        return _error(clean, size, "Legacy .doc files are not supported; save the document as .docx or PDF")
    if ext not in FORMATS:
        return _error(clean, size, f"Unsupported file type. Attach {_EXTENSION_HINTS} files")
    if not data:
        return _error(clean, size, "The file is empty")
    collector = _ImageCollector()
    try:
        force_truncated = False
        if ext == ".pdf":
            text, force_truncated = _pdf_extract(data, limit, collector)
        elif ext == ".docx":
            text = _docx_extract(data, collector)
        else:
            decoded = _decode_text(data)
            text = _normalize(to_text(decoded, "text/html") if ext in (".html", ".htm") else decoded)
        if not text and not collector.items:
            raise ValueError("No readable text or images were found in the file")
    except ValueError as exc:
        return _error(clean, size, str(exc) or "The file could not be read")
    except Exception:
        logger.exception("Attachment extraction failed for %s", clean)
        return _error(clean, size, "The file could not be read")
    truncated = force_truncated or len(text) > limit
    if truncated:
        keep = max(0, limit - len(_TRUNCATED))
        text = text[:keep].rstrip() + _TRUNCATED
    return {
        "name": clean, "format": _format_for(clean), "size_bytes": size,
        "chars": len(text), "truncated": truncated, "ok": True,
        "content": text, "error": "",
        "images": collector.items, "images_truncated": collector.truncated,
    }
