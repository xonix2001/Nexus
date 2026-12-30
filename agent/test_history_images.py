"""Offline checks for image-only and mixed remote history. Requires Pillow."""
import asyncio
import base64
import io
import json
from pathlib import Path
import tempfile

from PIL import Image
from agy_backend import _append_history_update, prepare_history_images
from nexus import Agent, safe_detail


class Phone:
    def __init__(self):
        self.frames = []

    async def send(self, message):
        self.frames.append(json.loads(message))


def jpeg(color):
    buf = io.BytesIO()
    Image.new("RGB", (16, 24), color).save(buf, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def test():
    red, blue = jpeg("red"), jpeg("blue")
    with tempfile.TemporaryDirectory() as base:
        root = Path(base) / "project"
        root.mkdir()
        for path in (root / "in.png", root.parent / "out.png"):
            Image.new("RGB", (360, 240), "green").save(path)
        phone = Phone()
        agent = Agent(None, phone)
        agent.threads["chat"] = {"cwd": str(root)}
        items = [
            [dict(type="image", url=red)],
            [dict(type="text", text="正文"), dict(type="image", url=blue),
             dict(type="image", url=red), dict(type="skill", name="test")],
            [dict(type="localImage", path="in.png")],
            [dict(type="localImage", path="../out.png")],
            [dict(type="image", url="https://example.invalid/photo.jpg"),
             dict(type="image", url="data:image/jpeg;base64,broken")],
        ]
        history = dict(data=[dict(id="t", items=[dict(type="userMessage", content=c) for c in items])])
        await agent.history(("chat", None, None), history)
        rows = json.loads("".join(frame["chunk"] for frame in phone.frames))
        assert rows[0]["image"] == red and rows[0]["text"] == ""
        assert rows[1]["image"] == [blue, red] and rows[1]["text"] == "正文"
        assert rows[1]["skills"] == [{"name": "test"}]
        assert rows[2]["image"].startswith("data:image/jpeg;base64,")
        assert all("image" not in r and "无法预览" in r["text"] for r in rows[3:])
        assert "_images" not in str(rows) and "out.png" not in str(rows)
        version = phone.frames[0]["version"]
        await agent.history(("chat", None, version), history)
        assert phone.frames[-1]["type"] == "unchanged"
        items[0][0]["url"] = blue
        await agent.history(("chat", None, version), history)
        assert phone.frames[-1]["version"] != version
        print("PASS Codex single, batch, skills, local boundaries, malformed images and version checks")

    rows, state = [], {"last": None, "turn": 0}
    for block in (dict(type="image", mimeType="image/jpeg", data=blue.split(",")[1]),
                  dict(type="text", text="说明"),
                  dict(type="image", mimeType="image/jpeg", data=red.split(",")[1])):
        _append_history_update(rows, dict(sessionUpdate="user_message_chunk", content=block), safe_detail, state)
    prepare_history_images(rows)
    assert rows == [dict(role="user", text="说明", turn="t1", image=[blue, red])]
    print("PASS Antigravity image chunks grouped with text in order")

    buf = io.BytesIO()
    Image.effect_noise((800, 800), 80).save(buf, "PNG")
    png = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    rows = [dict(text="", _images=[red, png, blue, png]) for _ in range(6)]
    prepare_history_images(rows)
    assert "image" not in rows[0] and "无法预览" in rows[0]["text"]
    assert all(len(r["image"]) == 4 and r["image"][::2] == [red, blue] for r in rows[1:])
    assert sum(len(photo) for r in rows[1:] for photo in r["image"]) <= 720000
    print("PASS bounded five-turn previews with large PNGs and original image order")


if __name__ == "__main__":
    asyncio.run(test())
