"""Pictures pasted into a conversation."""
import os

DAYS = max(1, int(os.environ.get("IMAGE_DAYS") or 30))  # then the file is deleted
MAX_COUNT = 5  # in one message
MAX_BYTES = 10_000_000  # each
TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
NO_TEXT = "（貼上圖片）"


def kind(data: bytes) -> str | None:
    """By what is in the file, not by its name."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None
