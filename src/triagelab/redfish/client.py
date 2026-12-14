"""Hand one HTTP request to the Redfish app and get the response back.

No sockets: the request goes straight into the app as an ASGI call. This is
what `curl` on the BMC uses, and what the tests use.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from triagelab.core.store import Store


@dataclass
class Response:
    status: int
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""

    def header(self, name: str) -> str | None:
        name = name.lower()
        return next((v for k, v in self.headers if k.lower() == name), None)


async def _call(app, method: str, target: str, headers: list[tuple[str, str]], body: bytes):
    path, _, query = target.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 443),
    }
    out = Response(500)
    chunks: list[bytes] = []
    sent = False
    hang = asyncio.Event()

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await hang.wait()  # the client never goes away mid-response
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out.status = message["status"]
            out.headers = [(k.decode(), v.decode()) for k, v in message.get("headers", [])]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    out.body = b"".join(chunks)
    return out


_APPS: dict[str, object] = {}


def app_for(store: Store):
    # building the app registers ~60 routes, so do it once per database
    from triagelab.redfish.app import create_app

    key = str(store.path)
    if key not in _APPS:
        _APPS[key] = create_app(store)
    return _APPS[key]


def request(
    store: Store,
    method: str,
    target: str,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
) -> Response:
    """target is the path plus query, e.g. /redfish/v1/Systems/1?$top=5"""
    hdrs = list(headers or [])
    if body and not any(k.lower() == "content-length" for k, _ in hdrs):
        hdrs.append(("Content-Length", str(len(body))))
    return asyncio.run(_call(app_for(store), method, target, hdrs, body))
