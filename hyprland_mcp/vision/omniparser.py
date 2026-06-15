"""OmniParser vision provider — Microsoft YOLO-based UI element detection + OCR."""

from __future__ import annotations

import io
import os

from . import DetectedElement, FindTextMixin

# YOLO class index → semantic role
_YOLO_CLASS_ROLES = {
    0: "icon",
    1: "text",
    2: "button",
    3: "input",
    4: "link",
    5: "image",
    6: "checkbox",
    7: "radio",
    8: "dropdown",
    9: "toggle",
}


class OmniParserProvider(FindTextMixin):
    """Vision provider using Microsoft OmniParser (YOLO + OCR).

    Requires: torch, ultralytics, pytesseract
    Install: pip install hyprland-mcp[omniparser]

    Configure model path via OMNIPARSER_MODEL_PATH env var
    (default: ~/.cache/omniparser/weights/best.pt).
    """

    name = "omniparser"

    def __init__(self) -> None:
        try:
            import torch  # noqa: F401
            from ultralytics import YOLO
        except ImportError as e:
            raise ImportError(
                "OmniParser requires torch and ultralytics. "
                "Install with: pip install hyprland-mcp[omniparser]"
            ) from e

        model_path = os.environ.get(
            "OMNIPARSER_MODEL_PATH",
            os.path.expanduser("~/.cache/omniparser/weights/best.pt"),
        )
        if not os.path.exists(model_path):
            raise FileNotFoundError(
                f"OmniParser model not found at {model_path}. "
                f"Download weights from https://github.com/microsoft/OmniParser "
                f"or set OMNIPARSER_MODEL_PATH."
            )
        self._model = YOLO(model_path)

    def extract_text(self, image_bytes: bytes) -> str:
        elements = self.detect_elements(image_bytes)
        return "\n".join(e.text for e in elements if e.text)

    def detect_elements(
        self,
        image_bytes: bytes,
        *,
        scale: float = 1.0,
    ) -> list[DetectedElement]:
        from PIL import Image as PILImage

        img = PILImage.open(io.BytesIO(image_bytes))
        results = self._model(img, verbose=False)

        inv_scale = 1.0 / scale if scale != 1.0 else 1.0
        elements = []

        for result in results:
            for box in result.boxes:
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                conf = int(box.conf[0].item() * 100)
                cls_id = int(box.cls[0].item())
                role = _YOLO_CLASS_ROLES.get(cls_id, "unknown")

                x = int(x1 * inv_scale)
                y = int(y1 * inv_scale)
                w = int((x2 - x1) * inv_scale)
                h = int((y2 - y1) * inv_scale)

                # Extract text from the detected region via OCR
                text = self._ocr_region(img, int(x1), int(y1), int(x2), int(y2))

                elements.append(
                    DetectedElement(
                        text=text,
                        x=x,
                        y=y,
                        w=w,
                        h=h,
                        conf=conf,
                        role=role,
                    )
                )

        return elements

    @staticmethod
    def _ocr_region(
        img: "PILImage.Image", x1: int, y1: int, x2: int, y2: int
    ) -> str:
        """Run Tesseract OCR on a cropped region of the image."""
        import pytesseract

        region = img.crop((x1, y1, x2, y2))
        text = pytesseract.image_to_string(region).strip()
        return text
