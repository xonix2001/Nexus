import asyncio
import json


class Phone:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.log = []

    async def send(self, raw):
        data = json.loads(raw)
        self.log.append(data)
        self.outgoing.put_nowait(data)

    async def __aiter__(self):
        while True:
            data = await self.incoming.get()
            if data is None:
                break
            yield json.dumps(data)

    def submit(self, op, **fields):
        self.incoming.put_nowait(dict(op=op, **fields))

    async def until(self, kind, slot="usb", timeout=10):
        async def read():
            while True:
                m = await self.outgoing.get()
                if m["type"] == kind and m["_phone"] == slot:
                    return m
                if m["type"] in ("done", "toolError", "catalogError"):
                    raise AssertionError((kind, m))
        try:
            return await asyncio.wait_for(read(), timeout)
        except asyncio.TimeoutError:
            raise AssertionError((kind, [m["type"] for m in self.log[-18:]])) from None
