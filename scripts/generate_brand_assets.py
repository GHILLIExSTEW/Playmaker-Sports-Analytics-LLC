"""Regenerate the website's link-preview image and icons from the transparent logo.

Run from the repository root: python scripts/generate_brand_assets.py

Files keep extensions on Amplify's SPA-rewrite allow-list (png, jpg, ico, json) so the
recommended rewrite rule never swallows them.
"""
import struct
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

PUBLIC = Path(__file__).resolve().parent.parent / "web" / "public"
LOGO = PUBLIC / "playmaker-arch-transparent.webp"
PAPER = (7, 7, 15)  # --paper in web/src/App.css
VIOLET = (156, 54, 217)
LIME = (166, 255, 0)
# The round "P" badge at the top of the artwork, in LOGO pixels.
BADGE_CENTER = (505, 153)
BADGE_RADIUS = 58
LANCZOS = Image.Resampling.LANCZOS


def fit(image: Image.Image, width: int, height: int) -> Image.Image:
    scale = min(width / image.width, height / image.height)
    return image.resize((round(image.width * scale), round(image.height * scale)), LANCZOS)


def glow(size: tuple[int, int], center: tuple[int, int], radius: int, color: tuple[int, int, int], alpha: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    x, y = center
    ImageDraw.Draw(mask).ellipse((x - radius, y - radius, x + radius, y + radius), fill=alpha)
    layer = Image.new("RGBA", size, color + (0,))
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(radius * 0.6)))
    return layer


def background(width: int, height: int, grid: int = 0) -> Image.Image:
    canvas = Image.new("RGBA", (width, height), PAPER + (255,))
    canvas.alpha_composite(glow(canvas.size, (round(width * 0.28), round(height * 0.38)), round(height * 0.42), VIOLET, 80))
    canvas.alpha_composite(glow(canvas.size, (round(width * 0.76), round(height * 0.68)), round(height * 0.38), LIME, 42))
    if grid:
        lines = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(lines)
        for x in range(0, width, grid):
            draw.line((x, 0, x, height), fill=(255, 255, 255, 10))
        for y in range(0, height, grid):
            draw.line((0, y, width, y), fill=(255, 255, 255, 10))
        canvas.alpha_composite(lines)
    return canvas


def centered(canvas: Image.Image, art: Image.Image) -> Image.Image:
    canvas.alpha_composite(art, ((canvas.width - art.width) // 2, (canvas.height - art.height) // 2))
    return canvas


def social_card(logo: Image.Image) -> Image.Image:
    # The artwork stays inside the central 630px square so square crops keep the whole logo.
    return centered(background(1200, 630, grid=48), fit(logo, 1200, 590)).convert("RGB")


def app_icon(logo: Image.Image, size: int, logo_share: float) -> Image.Image:
    box = round(size * logo_share)
    return centered(background(size, size), fit(logo, box, box)).convert("RGB")


def badge(logo: Image.Image, size: int) -> Image.Image:
    x, y = BADGE_CENTER
    crop = logo.crop((x - BADGE_RADIUS, y - BADGE_RADIUS, x + BADGE_RADIUS, y + BADGE_RADIUS))
    supersample = 8
    mask = Image.new("L", (crop.width * supersample, crop.height * supersample), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, mask.width - 1, mask.height - 1), fill=255)
    cutout = Image.new("RGBA", crop.size, (0, 0, 0, 0))
    cutout.paste(crop, mask=mask.resize(crop.size, LANCZOS))
    return cutout.resize((size, size), LANCZOS)


def ico_bytes(images: list[Image.Image]) -> bytes:
    blobs = []
    for image in images:
        buffer = BytesIO()
        image.save(buffer, "PNG", optimize=True)
        blobs.append(buffer.getvalue())
    offset = 6 + 16 * len(blobs)
    entries = b""
    for image, blob in zip(images, blobs):
        entries += struct.pack("<BBBBHHII", image.width, image.height, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    return struct.pack("<HHH", 0, 1, len(blobs)) + entries + b"".join(blobs)


def main() -> None:
    logo = Image.open(LOGO).convert("RGBA")
    # Baseline JPEG: the most widely accepted format for Open Graph / Twitter card images.
    social_card(logo).save(PUBLIC / "og-image.jpg", "JPEG", quality=90, subsampling=0, optimize=True)
    # iOS fills transparency with black, so touch and Android icons are opaque.
    app_icon(logo, 180, 0.88).save(PUBLIC / "apple-touch-icon.png", "PNG", optimize=True)
    app_icon(logo, 192, 0.88).save(PUBLIC / "android-chrome-192x192.png", "PNG", optimize=True)
    app_icon(logo, 512, 0.88).save(PUBLIC / "android-chrome-512x512.png", "PNG", optimize=True)
    # Maskable icons are cropped to a circle of 80% diameter, so the art needs a wide margin.
    app_icon(logo, 512, 0.70).save(PUBLIC / "maskable-icon-512x512.png", "PNG", optimize=True)
    (PUBLIC / "favicon.ico").write_bytes(ico_bytes([badge(logo, size) for size in (16, 32, 48)]))


if __name__ == "__main__":
    main()
