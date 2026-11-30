"""A small locked box for values the admin may need to read back (30 Nov 2026:
"admin dekh sake uska password") - never kept as plain text in the database.

Standard library only: a SHA-256 keystream (key, random nonce, counter) XORed
with the value, and an HMAC-SHA256 tag over nonce + cipher text, so a changed
or foreign value is refused instead of read as garbage. The key comes from the
app's SECRET_KEY, so a box sealed on one machine opens only on a machine with
the same SECRET_KEY.
Stored as "enc1:" + base64(nonce 16 | tag 16 | cipher text).
"""
import base64
import hashlib
import hmac
import os

PREFIX = "enc1:"


def _keys(secret):
    base = hashlib.sha256(b"dx-store/secretbox/v1|" + str(secret).encode()).digest()
    return (hashlib.sha256(base + b"|enc").digest(), hashlib.sha256(base + b"|mac").digest())


def _stream(key, nonce, n):
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        counter += 1
    return bytes(out[:n])


def seal(text, secret):
    enc, mac = _keys(secret)
    data = str(text).encode("utf-8")
    nonce = os.urandom(16)
    cipher = bytes(a ^ b for a, b in zip(data, _stream(enc, nonce, len(data))))
    tag = hmac.new(mac, nonce + cipher, hashlib.sha256).digest()[:16]
    return PREFIX + base64.urlsafe_b64encode(nonce + tag + cipher).decode()


def is_sealed(value):
    return isinstance(value, str) and value.startswith(PREFIX)


def open_box(value, secret):
    """The text, or None when it is not a box or was sealed with another key."""
    if not is_sealed(value):
        return None
    try:
        raw = base64.urlsafe_b64decode(value[len(PREFIX):].encode())
    except Exception:
        return None
    if len(raw) < 32:
        return None
    nonce, tag, cipher = raw[:16], raw[16:32], raw[32:]
    enc, mac = _keys(secret)
    if not hmac.compare_digest(tag, hmac.new(mac, nonce + cipher, hashlib.sha256).digest()[:16]):
        return None
    return bytes(a ^ b for a, b in zip(cipher, _stream(enc, nonce, len(cipher)))).decode("utf-8", "replace")
