from __future__ import annotations

from io import BytesIO

from PIL import Image, UnidentifiedImageError

MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_SHARED_PHOTO_BYTES = 50 * 1024 * 1024
MAX_PHOTO_PIXELS = 16_000_000


def accepted_photo(attachment, *, max_bytes: int = MAX_PHOTO_BYTES) -> bool:
    return (
        (attachment.content_type or "").lower() in {"image/jpeg", "image/png", "image/webp"}
        and 0 < attachment.size <= max_bytes
    )


def sanitize_photo(data: bytes) -> bytes:
    return _sanitize_photo(data, MAX_PHOTO_BYTES, MAX_PHOTO_BYTES, resize=False)


def sanitize_shared_photo(data: bytes, max_output_bytes: int = MAX_PHOTO_BYTES) -> bytes:
    return _sanitize_photo(data, MAX_SHARED_PHOTO_BYTES, min(MAX_PHOTO_BYTES, max_output_bytes), resize=True)


def _sanitize_photo(data: bytes, max_input_bytes: int, max_output_bytes: int, *, resize: bool) -> bytes:
    if not data or len(data) > max_input_bytes:
        raise ValueError(f"The photo must be no larger than {max_input_bytes // (1024 * 1024)} MB.")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"} or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Upload a static JPEG, PNG, or WebP photo.")
            if image.width * image.height > MAX_PHOTO_PIXELS:
                raise ValueError("The photo is too large. Use an image under 16 megapixels.")
            image.load()
            normalized = image.convert("RGB")
            normalized.info.clear()
            min_width, min_height = min(normalized.width, 800), min(normalized.height, 800)
            while True:
                output = BytesIO()
                normalized.save(output, format="PNG", optimize=resize)
                result = output.getvalue()
                if len(result) <= max_output_bytes:
                    return result
                width, height = round(normalized.width * 0.8), round(normalized.height * 0.8)
                if not resize or width < min_width or height < min_height:
                    raise ValueError("The photo is too large after processing. Upload a smaller screenshot.")
                normalized = normalized.resize((width, height), Image.Resampling.LANCZOS)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The attachment is not a readable photo.") from exc
