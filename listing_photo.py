import base64
import binascii
from io import BytesIO

from fastapi import HTTPException
from PIL import Image, ImageOps

MAX_PHOTO = 2 * 1024 * 1024
MAX_LISTING_BODY = 4 * ((MAX_PHOTO + 2) // 3) + 16 * 1024


def encode_photo(encoded):
    if not isinstance(encoded, str):
        raise ValueError("写真の入力形式を確認してください。")
    if len(encoded) > 4 * ((MAX_PHOTO + 2) // 3):
        raise HTTPException(413, "写真は2 MB以内にしてください。")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("写真の入力形式を確認してください。") from None
    if len(raw) > MAX_PHOTO:
        raise HTTPException(413, "写真は2 MB以内にしてください。")

    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as source:
            if source.width * source.height > 24_000_000:
                raise HTTPException(413, "写真は2400万画素以内にしてください。")
            if getattr(source, "is_animated", False):
                raise ValueError("静止画を選んでください。")
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1200, 1200))
            rgba = image.convert("RGBA")
            clean = Image.new("RGB", rgba.size, "white")
            clean.paste(rgba, mask=rgba.getchannel("A"))
            output = BytesIO()
            clean.save(output, "JPEG", quality=80)
            return output.getvalue()
    except Image.DecompressionBombError:
        raise HTTPException(413, "写真は2400万画素以内にしてください。") from None
    except (OSError, SyntaxError, OverflowError):
        raise ValueError("JPEG・PNG・WebPの静止画を選んでください。") from None
