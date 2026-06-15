"""Vision provider abstraction — optional pluggable backends for CV / OCR.

No backend is required by default. The LLM uses its own vision on screenshots.
To enable server-side text detection, set HYPRLAND_MCP_VISION_BACKEND env var:
    tesseract      — Tesseract OCR (pip install hyprland-mcp[tesseract])
    omniparser     — Microsoft OmniParser YOLO + OCR (pip install hyprland-mcp[omniparser])
    grounding_dino — GroundingDINO open-vocabulary detection (pip install hyprland-mcp[grounding-dino])
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol, runtime_checkable


@dataclass(slots=True)
class DetectedElement:
    """A detected text region or UI element."""

    text: str
    x: int
    y: int
    w: int
    h: int
    conf: int = 0
    role: str = "text"
    metadata: dict = field(default_factory=dict)

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2


class FindTextMixin:
    """Default find_text implementation for any provider."""

    def find_text(
        self,
        elements: list[DetectedElement],
        target: str,
        *,
        case_sensitive: bool = False,
    ) -> list[DetectedElement]:
        target_words = target.split()
        if not case_sensitive:
            target_words = [w.lower() for w in target_words]

        if len(target_words) == 1:
            matches = []
            for el in elements:
                text = el.text if case_sensitive else el.text.lower()
                if target_words[0] in text:
                    matches.append(el)
            matches.sort(key=lambda e: e.conf, reverse=True)
            return matches

        # Multi-word — consecutive elements on the same line
        matches = []
        for i in range(len(elements) - len(target_words) + 1):
            span = elements[i : i + len(target_words)]
            texts = [
                e.text if case_sensitive else e.text.lower() for e in span
            ]
            if texts != target_words:
                continue
            y_values = [e.y for e in span]
            if max(y_values) - min(y_values) >= span[0].h * 1.5:
                continue
            x = span[0].x
            y = min(e.y for e in span)
            right = max(e.x + e.w for e in span)
            bottom = max(e.y + e.h for e in span)
            avg_conf = sum(e.conf for e in span) // len(span)
            matches.append(
                DetectedElement(
                    text=" ".join(e.text for e in span),
                    x=x,
                    y=y,
                    w=right - x,
                    h=bottom - y,
                    conf=avg_conf,
                )
            )

        matches.sort(key=lambda e: e.conf, reverse=True)
        return matches


@runtime_checkable
class VisionProvider(Protocol):
    """Interface that all vision backends must implement."""

    name: str

    def extract_text(self, image_bytes: bytes) -> str: ...

    def detect_elements(
        self,
        image_bytes: bytes,
        *,
        scale: float = 1.0,
    ) -> list[DetectedElement]: ...

    def find_text(
        self,
        elements: list[DetectedElement],
        target: str,
        *,
        case_sensitive: bool = False,
    ) -> list[DetectedElement]: ...


# backend name → pip extra that provides it
KNOWN_BACKENDS = {
    "tesseract": "tesseract",
    "omniparser": "omniparser",
    "grounding_dino": "grounding-dino",
}


def validate_backend_config() -> str | None:
    """Cheap startup check of HYPRLAND_MCP_VISION_BACKEND (no heavy imports).

    Returns None if the config is fine (unset or a known name), or an error
    message string describing the misconfiguration. Does not import the backend
    — that (and any missing-dependency error) is deferred to get_provider().
    """
    backend = os.environ.get("HYPRLAND_MCP_VISION_BACKEND", "")
    if not backend or backend in KNOWN_BACKENDS:
        return None
    return (
        f"Unknown HYPRLAND_MCP_VISION_BACKEND={backend!r}. "
        f"Valid: {', '.join(sorted(KNOWN_BACKENDS))} (or unset for LLM vision)."
    )


@lru_cache(maxsize=1)
def get_provider() -> VisionProvider | None:
    """Get the configured vision provider (cached singleton).

    Returns None if no backend is configured (default).
    """
    backend = os.environ.get("HYPRLAND_MCP_VISION_BACKEND", "")

    if not backend:
        return None

    if backend not in KNOWN_BACKENDS:
        raise ValueError(
            f"Unknown vision backend: {backend!r}. "
            f"Valid: {', '.join(sorted(KNOWN_BACKENDS))}"
        )

    try:
        if backend == "tesseract":
            from .tesseract import TesseractProvider
            return TesseractProvider()
        elif backend == "omniparser":
            from .omniparser import OmniParserProvider
            return OmniParserProvider()
        else:  # grounding_dino
            from .grounding_dino import GroundingDINOProvider
            return GroundingDINOProvider()
    except ImportError as e:
        extra = KNOWN_BACKENDS[backend]
        raise ImportError(
            f"Vision backend {backend!r} is configured but its dependencies are "
            f"missing: {e}. Install them with: pip install 'hyprland-mcp[{extra}]'."
        ) from e


# ── Convenience functions ──────────────────────────────────────────────


def extract_text(image_bytes: bytes) -> str:
    provider = get_provider()
    if provider is None:
        raise ValueError("No CV backend configured (set HYPRLAND_MCP_VISION_BACKEND)")
    return provider.extract_text(image_bytes)


def detect_elements(
    image_bytes: bytes, *, scale: float = 1.0
) -> list[DetectedElement]:
    provider = get_provider()
    if provider is None:
        raise ValueError("No CV backend configured (set HYPRLAND_MCP_VISION_BACKEND)")
    return provider.detect_elements(image_bytes, scale=scale)


def find_text(
    elements: list[DetectedElement],
    target: str,
    *,
    case_sensitive: bool = False,
) -> list[DetectedElement]:
    provider = get_provider()
    if provider is None:
        raise ValueError("No CV backend configured (set HYPRLAND_MCP_VISION_BACKEND)")
    return provider.find_text(elements, target, case_sensitive=case_sensitive)
