"""
Turns an image file into the base64 text an API expects inside a JSON request.

    image_to_base64("/app/data/.../cam_1.jpg")                  -> "/9j/4AAQSkZJRg..."
    image_to_base64(path, data_uri=True)                        -> "data:image/jpeg;base64,/9j/4AAQ..."

Read one image at a time, right before sending: base64 is about 1/3 bigger than the file.
"""
import base64
import mimetypes
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024        # refuse files over 10 MB: almost certainly not a plate photo


class ImageError(Exception):
    """The image can't be sent: missing, empty, or too big. Retrying won't help."""


def image_to_base64(path: str, data_uri: bool = False) -> str:
    file = Path(path)
    if not file.is_file():
        raise ImageError(f"Image not found: {path}")
    size = file.stat().st_size
    if size == 0:
        raise ImageError(f"Image is empty (0 bytes): {path}")
    if size > MAX_BYTES:
        raise ImageError(f"Image is {size / 1024 / 1024:.1f} MB, over the {MAX_BYTES // 1024 // 1024} MB limit: {path}")
    encoded = base64.b64encode(file.read_bytes()).decode("ascii")
    if not data_uri:
        return encoded
    mime = mimetypes.guess_type(file.name)[0] or "image/jpeg"
    return f"data:{mime};base64,{encoded}"