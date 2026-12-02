"""DX Store on the plant Wi-Fi — a small door on port 5770 (30 Nov 2026).

The owner: "mera wifi se mera dashboard access ho jaye ... port 5770 pe hi open
ho ... wifi + PORT of server". The server already runs DX Store (backend +
built frontend, one process, usually on 127.0.0.1:5001 behind the Cloudflare
tunnel). This door listens on 0.0.0.0:5770 and passes every request to that
same running app, so phones and PCs on the server's Wi-Fi open
http://<server wifi ip>:5770 — no second copy of the app (no second ERP poller,
mail engine or backup worker).

Per request it adds X-Forwarded-For / X-Forwarded-Proto / X-Forwarded-Host
(the app trusts these from loopback only, and this door talks to it over
loopback), so each Wi-Fi user keeps their own login-attempt count and the app
sees plain HTTP (the login cookie is then sent without Secure, as on the LAN).
Each request gets its own upstream connection (Connection: close), which keeps
long-lived live-update streams (SSE) working.

Run:   python3 tools/wifi-door/wifi_door.py
Env:   WIFI_DOOR_PORT (5770), WIFI_DOOR_BIND (0.0.0.0),
       DX_TARGET_HOST (127.0.0.1), DX_TARGET_PORT (PORT from backend/.env, else 5001)
Standard library only.
"""
import asyncio
import logging
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MAX_HEAD = 64 * 1024
log = logging.getLogger("wifi_door")


def _env_port_from_backend():
    """PORT from backend/.env, read without printing anything else of it."""
    path = os.path.join(ROOT, "backend", ".env")
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"\s*PORT\s*=\s*(\d+)\s*$", line)
                if m:
                    return int(m.group(1))
    except OSError:
        pass
    return None


BIND = os.getenv("WIFI_DOOR_BIND", "0.0.0.0")
PORT = int(os.getenv("WIFI_DOOR_PORT", "5770"))
TARGET_HOST = os.getenv("DX_TARGET_HOST", "127.0.0.1")
TARGET_PORT = int(os.getenv("DX_TARGET_PORT") or _env_port_from_backend() or 5001)

_DROP = {b"connection", b"keep-alive", b"proxy-connection", b"x-forwarded-for",
         b"x-forwarded-proto", b"x-forwarded-host", b"x-real-ip"}


async def _pipe(reader, writer):
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def _handle(client_r, client_w):
    peer = client_w.get_extra_info("peername") or ("?", 0)
    try:
        head = await asyncio.wait_for(client_r.readuntil(b"\r\n\r\n"), timeout=30)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        client_w.close()
        return
    lines = head[:-4].split(b"\r\n")
    request_line, fields = lines[0], lines[1:]
    host = b""
    kept = []
    for f in fields:
        name, _, value = f.partition(b":")
        key = name.strip().lower()
        if key == b"host":
            host = value.strip()
        if key in _DROP:
            continue
        kept.append(f)
    kept += [b"X-Forwarded-For: " + str(peer[0]).encode(),
             b"X-Forwarded-Proto: http",
             b"X-Forwarded-Host: " + host,
             b"Connection: close"]
    try:
        up_r, up_w = await asyncio.wait_for(asyncio.open_connection(TARGET_HOST, TARGET_PORT), timeout=10)
    except Exception as exc:
        log.warning("DX Store not reachable on %s:%s - %s", TARGET_HOST, TARGET_PORT, exc)
        body = b"DX Store is not running on the server right now."
        try:                                     # the phone may have gone already
            client_w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain\r\nContent-Length: "
                           + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            await client_w.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            client_w.close()
        return
    up_w.write(request_line + b"\r\n" + b"\r\n".join(kept) + b"\r\n\r\n")
    await up_w.drain()
    # Request body (and anything else the client sends) up; the reply down.
    await asyncio.gather(_pipe(client_r, up_w), _pipe(up_r, client_w))


async def main():
    server = await asyncio.start_server(_handle, BIND, PORT, limit=MAX_HEAD)
    log.info("DX Store Wi-Fi door on %s:%s -> %s:%s", BIND, PORT, TARGET_HOST, TARGET_PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
