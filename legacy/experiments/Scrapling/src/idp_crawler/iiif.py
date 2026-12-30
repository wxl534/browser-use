from __future__ import annotations

from typing import Any

from .identity import image_identity
from .models import ResolvedImage


def _value(obj: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def _service_url(service: Any) -> str | None:
    if isinstance(service, list):
        for entry in service:
            value = _service_url(entry)
            if value:
                return value
        return None
    if not isinstance(service, dict):
        return None
    return _value(service, "id", "@id") if _value(service, "type", "@type") in (None, "ImageService", "iiif:Image") else None


def _image_url(body: dict[str, Any]) -> str | None:
    direct = _value(body, "id", "@id")
    if isinstance(direct, str) and direct.startswith("http") and "/full/" in direct:
        return direct
    service = _service_url(_value(body, "service", "services"))
    if service:
        return service.rstrip("/") + "/full/max/0/default.jpg"
    return direct if isinstance(direct, str) and direct.startswith("http") else None


def parse_manifest(document: dict[str, Any], *, source_url: str = "") -> list[ResolvedImage]:
    """Parse Presentation v2/v3 without treating thumbnails or logos as images."""
    canvases = document.get("items") or document.get("sequences", [{}])[0].get("canvases", [])
    resolved: list[ResolvedImage] = []
    for index, canvas in enumerate(canvases):
        if not isinstance(canvas, dict):
            continue
        canvas_id = _value(canvas, "id", "@id")
        bodies: list[dict[str, Any]] = []
        for annotation_page in canvas.get("items", []) or []:
            if isinstance(annotation_page, dict):
                bodies.extend(a for a in annotation_page.get("items", []) or [] if isinstance(a, dict))
        if not bodies:
            for annotation in canvas.get("images", []) or []:
                if isinstance(annotation, dict):
                    body = annotation.get("resource", annotation)
                    if isinstance(body, dict):
                        bodies.append(body)
        for body in bodies:
            body_obj = body.get("body", body)
            if not isinstance(body_obj, dict):
                continue
            url = _image_url(body_obj)
            if not url or url.lower().endswith((".svg", ".png")) and "logo" in url.lower():
                continue
            width = _value(body_obj, "width") or _value(canvas, "width")
            height = _value(body_obj, "height") or _value(canvas, "height")
            resolved.append(ResolvedImage(image_id=image_identity(url), url=url, canvas_id=str(canvas_id) if canvas_id else None,
                                          image_index=index, width=int(width) if width else None, height=int(height) if height else None,
                                          provenance="manifest:" + source_url if source_url else "manifest"))
    return resolved
