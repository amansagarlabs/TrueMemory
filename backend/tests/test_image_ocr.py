from io import BytesIO

import pytest
from PIL import Image

from services import image_ocr


def _png_bytes() -> bytes:
    image = Image.new("RGB", (80, 40), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_auto_uses_lightweight_provider_when_paddle_is_unavailable(monkeypatch):
    expected = image_ocr.OcrResult(
        text="Readable text",
        markdown="Readable text",
        provider="tesseract",
        model="Tesseract OCR",
    )
    monkeypatch.setattr(image_ocr, "_paddle_is_available", lambda: False)
    monkeypatch.setattr(image_ocr, "_extract_with_tesseract", lambda *args, **kwargs: expected)

    result = image_ocr.extract_image_text(
        _png_bytes(),
        filename="clipboard.png",
        provider="auto",
    )

    assert result == expected


def test_rejects_non_image_extension_before_running_provider():
    with pytest.raises(image_ocr.OcrInputError, match="PNG, JPG"):
        image_ocr.extract_image_text(
            _png_bytes(),
            filename="clipboard.txt",
            provider="tesseract",
        )


def test_rejects_unsupported_provider():
    with pytest.raises(image_ocr.OcrInputError, match="OCR_PROVIDER"):
        image_ocr.extract_image_text(
            _png_bytes(),
            filename="clipboard.png",
            provider="unknown",
        )


def test_validation_does_not_require_an_ocr_provider():
    assert image_ocr.validate_image_input(_png_bytes(), "visual-only.png") is None


def test_successful_upload_returns_result_with_real_audit_logging(monkeypatch, caplog):
    import asyncio
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from fastapi import UploadFile
    from app.auth_middleware import AuthContext
    from app.routes import ocr

    settings = SimpleNamespace(
        environment="production", uploads_dir="uploads", ocr_provider="tesseract",
        ocr_language="eng", tesseract_cmd="", paddleocr_device="cpu",
        paddleocr_pipeline_version="v1",
    )
    monkeypatch.setattr(ocr, "get_settings", lambda: settings)
    monkeypatch.setattr(ocr, "postgres_enabled", lambda _: True)
    monkeypatch.setattr(ocr, "resolve_user_id", lambda *a: "user-id")
    monkeypatch.setattr(ocr, "save_artifact", Mock())
    monkeypatch.setattr(ocr, "save_pdf_upload", AsyncMock(return_value=SimpleNamespace(
        doc_id="image-id", filename="clipboard.png", stored_path="test.png",
        size_bytes=100, checksum_sha256="checksum",
    )))
    monkeypatch.setattr(ocr, "extract_image_text", lambda *a, **kw: image_ocr.OcrResult(
        text="Readable text", markdown="Readable text", provider="tesseract", model="Tesseract OCR",
    ))
    # Keep the actual audit logger enabled: reserved extra fields crash only
    # when INFO logging is active, as it is in production.
    with caplog.at_level(logging.INFO):
        result = asyncio.run(ocr.ocr_image(
            file=UploadFile(filename="clipboard.png", file=BytesIO(_png_bytes())),
            auth=AuthContext(authenticated=True, user={"id": "user-id"}),
        ))
    assert result["artifact_id"] == "image-id"
    assert result["text"] == "Readable text"
    record = next(record for record in caplog.records if record.msg == "operation")
    assert record.upload_filename == "clipboard.png"
    assert record.filename != "clipboard.png"
