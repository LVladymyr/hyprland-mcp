"""Tesseract OCR vision provider."""

import io

import pytesseract
from PIL import Image as PILImage, ImageFilter, ImageOps

from ..errors import require_tool
from . import DetectedElement, FindTextMixin


def _preprocess_for_ocr(img: PILImage.Image) -> PILImage.Image:
    """Preprocess image for better OCR accuracy, especially on dark themes."""
    gray = img.convert("L")
    pixels = list(gray.getdata())
    avg_brightness = sum(pixels) / len(pixels)
    if avg_brightness < 128:
        gray = ImageOps.invert(gray)
    gray = gray.filter(ImageFilter.SHARPEN)
    return gray


class TesseractProvider(FindTextMixin):
    """Vision provider using Tesseract OCR."""

    name = "tesseract"

    def __init__(self) -> None:
        require_tool("tesseract")

    def extract_text(self, image_bytes: bytes) -> str:
        img = PILImage.open(io.BytesIO(image_bytes))
        processed = _preprocess_for_ocr(img)
        return pytesseract.image_to_string(processed).strip()

    def detect_elements(
        self,
        image_bytes: bytes,
        *,
        scale: float = 1.0,
    ) -> list[DetectedElement]:
        img = PILImage.open(io.BytesIO(image_bytes))
        processed = _preprocess_for_ocr(img)
        data = pytesseract.image_to_data(
            processed, output_type=pytesseract.Output.DICT
        )

        elements = []
        n = len(data["text"])
        inv_scale = 1.0 / scale if scale != 1.0 else 1.0

        for i in range(n):
            text = data["text"][i].strip()
            conf = int(data["conf"][i])
            if not text or conf < 30:
                continue
            elements.append(
                DetectedElement(
                    text=text,
                    x=int(data["left"][i] * inv_scale),
                    y=int(data["top"][i] * inv_scale),
                    w=int(data["width"][i] * inv_scale),
                    h=int(data["height"][i] * inv_scale),
                    conf=conf,
                )
            )

        return elements
