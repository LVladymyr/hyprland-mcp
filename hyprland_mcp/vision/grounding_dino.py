"""GroundingDINO vision provider — open-vocabulary UI element detection."""

from __future__ import annotations

import io
import os

from . import DetectedElement, FindTextMixin


class GroundingDINOProvider(FindTextMixin):
    """Vision provider using GroundingDINO for open-vocabulary object detection.

    Requires: torch, transformers, groundingdino-py
    Install: pip install hyprland-mcp[grounding-dino]

    Configure model via GROUNDING_DINO_MODEL env var
    (default: IDEA-Research/grounding-dino-base).
    """

    name = "grounding_dino"

    # Default text prompt for UI element detection
    _DEFAULT_PROMPT = "button . text field . input . icon . link . checkbox . menu . label"

    def __init__(self) -> None:
        try:
            import torch  # noqa: F401
            from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor
        except ImportError as e:
            raise ImportError(
                "GroundingDINO requires torch and transformers. "
                "Install with: pip install hyprland-mcp[grounding-dino]"
            ) from e

        model_id = os.environ.get(
            "GROUNDING_DINO_MODEL", "IDEA-Research/grounding-dino-base"
        )
        self._processor = AutoProcessor.from_pretrained(model_id)
        self._model = AutoModelForZeroShotObjectDetection.from_pretrained(model_id)

    def extract_text(self, image_bytes: bytes) -> str:
        elements = self.detect_elements(image_bytes)
        return "\n".join(e.text for e in elements if e.text)

    def detect_elements(
        self,
        image_bytes: bytes,
        *,
        scale: float = 1.0,
        prompt: str | None = None,
        box_threshold: float = 0.25,
        text_threshold: float = 0.25,
    ) -> list[DetectedElement]:
        import torch
        from PIL import Image as PILImage

        img = PILImage.open(io.BytesIO(image_bytes))
        text_prompt = prompt or self._DEFAULT_PROMPT

        inputs = self._processor(
            images=img, text=text_prompt, return_tensors="pt"
        )
        with torch.no_grad():
            outputs = self._model(**inputs)

        results = self._processor.post_process_grounded_object_detection(
            outputs,
            inputs["input_ids"],
            box_threshold=box_threshold,
            text_threshold=text_threshold,
            target_sizes=[img.size[::-1]],
        )[0]

        inv_scale = 1.0 / scale if scale != 1.0 else 1.0
        img_w, img_h = img.size
        elements = []

        for box, score, label in zip(
            results["boxes"], results["scores"], results["labels"]
        ):
            x1, y1, x2, y2 = box.tolist()
            x1 = max(0, int(x1))
            y1 = max(0, int(y1))
            x2 = min(img_w, int(x2))
            y2 = min(img_h, int(y2))

            role = label.strip().rstrip(".")
            text = self._ocr_region(img, x1, y1, x2, y2)

            elements.append(
                DetectedElement(
                    text=text,
                    x=int(x1 * inv_scale),
                    y=int(y1 * inv_scale),
                    w=int((x2 - x1) * inv_scale),
                    h=int((y2 - y1) * inv_scale),
                    conf=int(score.item() * 100),
                    role=role,
                )
            )

        return elements

    @staticmethod
    def _ocr_region(
        img: "PILImage.Image", x1: int, y1: int, x2: int, y2: int
    ) -> str:
        """Run Tesseract OCR on a cropped region."""
        import pytesseract

        region = img.crop((x1, y1, x2, y2))
        return pytesseract.image_to_string(region).strip()
