"""Index inline raster previews without retaining or publishing image bytes in the snapshot."""

import base64
import hashlib
import os
import stat
import struct

IMAGE_KINDS = ("input_image", "image", "output_image", "image_url")
MAX_BYTES = 20 * 1024 * 1024
SIGNATURES = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
    "image/gif": b"GIF8",
    "image/webp": b"RIFF",
}


def inline_data(block):
    url = block.get("image_url")
    if isinstance(url, dict):
        url = url.get("url")
    if isinstance(url, str) and url.startswith("data:"):
        mime, _, data = url[5:].partition(";base64,")
    else:
        source = block.get("source")
        source = source if isinstance(source, dict) else block
        mime = source.get("mimeType") or source.get("media_type")
        data = source.get("data")
    if not isinstance(mime, str) or mime not in SIGNATURES or not isinstance(data, str):
        return None
    if not data or len(data) > 4 * ((MAX_BYTES + 2) // 3) or not data.isascii():
        return None
    try:
        header = base64.b64decode(data[:32], validate=True)
    except ValueError:
        return None
    if not header.startswith(SIGNATURES[mime]) or (mime == "image/webp" and header[8:12] != b"WEBP"):
        return None
    return mime, data.encode("ascii"), header


def image_id(offset, mime, data):
    digest = hashlib.sha256(f"{offset}:{mime}:".encode())
    digest.update(data)
    return "image:" + digest.hexdigest()


class ImageSources:
    def __init__(self, path):
        self.path = path
        self.record = None
        self.pending = []
        self.steps = {}
        self.locations = {}

    def add(self, item, blocks, tool):
        if self.record is None:  # Parent prefixes contribute accounting only.
            return
        line, offset, cursor = self.record
        if item.get("type") in ("function_call_output", "custom_tool_call_output"):
            source = "Tool · " + tool if tool else "Tool"
        elif item.get("type") == "agent_message":
            source = "Agent"
        else:
            source = {"user": "User", "assistant": "Assistant", "developer": "Developer",
                      "system": "System"}.get(item.get("role"), "Message")
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") not in IMAGE_KINDS:
                continue
            row = {"source": source, "id": None}
            location = None
            preview = inline_data(block)
            if preview:
                mime, data, header = preview
                if mime == "image/png" and len(header) >= 24 and header[12:16] == b"IHDR":
                    row["width"], row["height"] = struct.unpack(">II", header[16:24])
                # Codex writes base64 verbatim. Keep only the byte range and a digest.
                start = line.find(data, cursor)
                if start >= 0:
                    row["id"] = image_id(offset + start, mime, data)
                    location = (offset + start, len(data), mime)
                    cursor = start + len(data)
            self.pending.append((row, location))
        self.record = line, offset, cursor

    def freeze(self):
        # New tool output may arrive before usage, or a duplicate may have no input to publish.
        return self.pending, len(self.pending)

    def publish(self, index, frozen):
        pending, count = frozen
        if count:
            self.steps[index] = []
            for row, location in pending[:count]:
                self.steps[index].append(row)
                if location:
                    self.locations[row["id"]] = location
            del pending[:count]

    def forget(self, index):
        for row in self.steps.pop(index, []):
            self.locations.pop(row["id"], None)

    def preview(self, identifier):
        unavailable = {"status": "unavailable"}
        if not isinstance(identifier, str) or identifier not in self.locations:
            return unavailable
        offset, length, mime = self.locations[identifier]
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        try:
            with open(self.path, "rb", opener=lambda path, _: os.open(path, flags)) as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return unavailable
                stream.seek(offset)
                data = stream.read(length)
            if image_id(offset, mime, data) != identifier or len(base64.b64decode(data, validate=True)) > MAX_BYTES:
                return unavailable
            return {"status": "ok", "dataUrl": f"data:{mime};base64," + data.decode("ascii")}
        except (OSError, ValueError):
            return unavailable
