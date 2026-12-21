from __future__ import annotations

import io
import unittest
import zipfile
from unittest import mock

from backend.ai import attachments


def make_docx(body_xml: str) -> bytes:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def make_image_docx(images: list[tuple[str, bytes]], text: str = "See the embedded figure.") -> bytes:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<w:body>{para(text)}"
        + "".join(
            f'<w:p><w:r><w:drawing><a:blip r:embed="rId{index}"/></w:drawing></w:r></w:p>'
            for index in range(1, len(images) + 1)
        )
        + "</w:body></w:document>"
    )
    relationships = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{index}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="media/{name}"/>'
            for index, (name, _) in enumerate(images, 1)
        )
        + "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr("word/_rels/document.xml.rels", relationships)
        for name, raw in images:
            archive.writestr(f"word/media/{name}", raw)
    return buffer.getvalue()


def png_image(size: tuple[int, int] = (80, 60), color: tuple[int, int, int] = (20, 80, 140)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def make_image_pdf(images: list[bytes]) -> bytes:
    from PIL import Image

    pictures = [Image.open(io.BytesIO(raw)).convert("RGB") for raw in images]
    buffer = io.BytesIO()
    pictures[0].save(buffer, "PDF", save_all=len(pictures) > 1, append_images=pictures[1:])
    return buffer.getvalue()


def para(text: str, style: str = "") -> str:
    properties = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{properties}<w:r><w:t>{text}</w:t></w:r></w:p>"


def make_pdf(text: str) -> bytes:
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


class AttachmentExtractionTests(unittest.TestCase):
    def test_extracts_markdown_text_and_html(self) -> None:
        markdown = attachments.extract_attachment("notes.md", "# Heading\n\nUse **hold**.".encode())
        self.assertEqual((markdown["ok"], markdown["format"], markdown["truncated"]), (True, "Markdown", False))
        self.assertEqual(markdown["content"], "# Heading\n\nUse **hold**.")

        text = attachments.extract_attachment("notes.txt", "\ufeffLine 1\r\nLine 2\r\n".encode("utf-8"))
        self.assertTrue(text["ok"], text["error"])
        self.assertEqual(text["format"], "Text")
        self.assertEqual(text["content"], "Line 1\nLine 2")

        html = attachments.extract_attachment(
            "page.html",
            b"<html><head><title>T</title><script>evil()</script></head>"
            b"<body><h1>Issue</h1><p>Position &amp; jumps.</p></body></html>",
        )
        self.assertTrue(html["ok"], html["error"])
        self.assertEqual(html["format"], "HTML")
        self.assertIn("Issue", html["content"])
        self.assertIn("Position & jumps.", html["content"])
        self.assertNotIn("evil", html["content"])

    def test_extracts_word_paragraphs_and_tables(self) -> None:
        table = (
            "<w:tbl><w:tr>"
            "<w:tc><w:p><w:r><w:t>Field</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>Value</w:t></w:r></w:p></w:tc>"
            "</w:tr><w:tr>"
            "<w:tc><w:p><w:r><w:t>HDOP</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>9.5</w:t></w:r></w:p></w:tc>"
            "</w:tr></w:tbl>"
        )
        result = attachments.extract_attachment(
            "notes.docx", make_docx(para("Release notes", "Heading1") + para("Check HDOP.") + table),
        )
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["format"], "Word")
        self.assertIn("# Release notes", result["content"])
        self.assertIn("Check HDOP.", result["content"])
        self.assertIn("HDOP | 9.5", result["content"])

    def test_extracts_pdf_text(self) -> None:
        result = attachments.extract_attachment("manual.pdf", make_pdf("Attached PDF context"))
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["format"], "PDF")
        self.assertIn("Attached PDF context", result["content"])

    def test_extracts_docx_images_and_deduplicates_them(self) -> None:
        if attachments.Image is None:
            self.skipTest("Pillow is not installed")
        raw = png_image()
        result = attachments.extract_attachment(
            "with-image.docx", make_image_docx([("image1.png", raw), ("image2.png", raw)]),
        )
        self.assertTrue(result["ok"], result["error"])
        self.assertIn("See the embedded figure.", result["content"])
        self.assertFalse(result["images_truncated"])
        self.assertEqual(len(result["images"]), 1)
        image = result["images"][0]
        self.assertEqual((image["name"], image["width"], image["height"]), ("image1.png", 80, 60))
        self.assertTrue(image["data_url"].startswith("data:image/png;base64,"))

    def test_limits_images_per_document(self) -> None:
        if attachments.Image is None:
            self.skipTest("Pillow is not installed")
        raws = [png_image(color=(index * 50, 20, 40)) for index in range(5)]
        result = attachments.extract_attachment(
            "gallery.docx", make_image_docx([(f"image{index}.png", raw) for index, raw in enumerate(raws)]),
        )
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(len(result["images"]), attachments.MAX_ATTACHMENT_IMAGES)
        self.assertTrue(result["images_truncated"])

    def test_extracts_images_from_pdf_including_image_only_pages(self) -> None:
        if attachments.Image is None:
            self.skipTest("Pillow is not installed")
        result = attachments.extract_attachment(
            "scan.pdf", make_image_pdf([png_image(size=(200, 120), color=(30, 90, 150))]),
        )
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["content"], "")
        self.assertEqual(len(result["images"]), 1)
        self.assertTrue(result["images"][0]["data_url"].startswith("data:image/"))
        self.assertEqual((result["images"][0]["width"], result["images"][0]["height"]), (200, 120))
        self.assertFalse(result["images_truncated"])

        many = attachments.extract_attachment(
            "many.pdf", make_image_pdf([png_image(color=(index * 40, 30, 20)) for index in range(5)]),
        )
        self.assertTrue(many["ok"], many["error"])
        self.assertEqual(len(many["images"]), attachments.MAX_ATTACHMENT_IMAGES)
        self.assertTrue(many["images_truncated"])

    def test_large_embedded_image_is_downscaled(self) -> None:
        if attachments.Image is None:
            self.skipTest("Pillow is not installed")
        result = attachments.extract_attachment(
            "wide.docx", make_image_docx([("wide.png", png_image(size=(2400, 120)))]),
        )
        self.assertTrue(result["ok"], result["error"])
        image = result["images"][0]
        self.assertEqual(image["width"], attachments.MAX_IMAGE_DIMENSION)
        self.assertLessEqual(len(image["data_url"]), attachments.MAX_IMAGE_DATA_CHARS)

    def test_rejects_bad_or_unsupported_files(self) -> None:
        legacy = attachments.extract_attachment("old.doc", b"anything")
        self.assertFalse(legacy["ok"])
        self.assertIn(".doc", legacy["error"])

        unsupported = attachments.extract_attachment("archive.zip", b"PK\x03\x04")
        self.assertFalse(unsupported["ok"])
        self.assertIn("Unsupported", unsupported["error"])

        self.assertFalse(attachments.extract_attachment("empty.txt", b"")["ok"])
        self.assertFalse(attachments.extract_attachment("fake.txt", b"\x00\x01\x02binary")["ok"])
        self.assertFalse(attachments.extract_attachment("broken.pdf", b"%PDF-1.4\nnot a pdf")["ok"])
        self.assertFalse(attachments.extract_attachment("broken.docx", b"not a zip")["ok"])

        with mock.patch.object(attachments, "MAX_ATTACHMENT_BYTES", 10):
            oversized = attachments.extract_attachment("big.txt", b"a" * 11)
        self.assertFalse(oversized["ok"])
        self.assertIn("larger", oversized["error"])

        with mock.patch.object(attachments, "_decode_text", side_effect=RuntimeError("boom")), \
                mock.patch.object(attachments.logger, "exception"):
            broken = attachments.extract_attachment("boom.txt", b"text")
        self.assertFalse(broken["ok"])
        self.assertIn("could not be read", broken["error"])

    def test_long_document_is_truncated_to_limit(self) -> None:
        result = attachments.extract_attachment("long.txt", b"word " * 500, limit=120)
        self.assertTrue(result["ok"])
        self.assertTrue(result["truncated"])
        self.assertLessEqual(result["chars"], 120)
        self.assertEqual(result["chars"], len(result["content"]))
        self.assertTrue(result["content"].endswith("[Content truncated]"))

    def test_clean_filename_drops_directories_and_controls(self) -> None:
        self.assertEqual(attachments.clean_filename("C:\\temp\\report.pdf"), "report.pdf")
        self.assertEqual(attachments.clean_filename("../../notes.md"), "notes.md")
        self.assertEqual(attachments.clean_filename("\x00"), "document")


if __name__ == "__main__":
    unittest.main()
