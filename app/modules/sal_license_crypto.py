# ==============================================================================
# SAL Suite - Cryptographic License Token Module (Ed25519)
# ------------------------------------------------------------------------------
# Provides Ed25519 signing (for the central issuer) and offline verification
# (for SAL Suite instances) of structured license tokens:
#   SAL1.<base64url(canonical_json)>.<base64url(64_byte_ed25519_sig)>
#
# Uses `cryptography` when installed and includes a self-contained RFC 8032
# Ed25519 fallback so offline verification works in minimal environments too.
# ==============================================================================

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import secrets
from typing import Any
from urllib.parse import urlparse

TOKEN_PREFIX = "SAL1"
DEFAULT_GRACE_DAYS = 7

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
    from cryptography.hazmat.primitives import serialization

    _HAS_CRYPTOGRAPHY = True
except Exception:
    _HAS_CRYPTOGRAPHY = False


# ------------------------------------------------------------------------------
# Pure-Python RFC 8032 Ed25519 fallback (used only if `cryptography` is absent)
# ------------------------------------------------------------------------------
_Q = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _ed_inv(x: int) -> int:
    return pow(x, _Q - 2, _Q)


def _ed_xrecover(y: int) -> int:
    xx = (y * y - 1) * _ed_inv(_D * y * y + 1) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * _ed_inv(5)) % _Q
_BX = _ed_xrecover(_BY)
_B = (_BX % _Q, _BY % _Q, 1, (_BX * _BY) % _Q)
_IDENT = (0, 1, 1, 0)


def _ed_add(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _Q
    b = ((y1 + x1) * (y2 + x2)) % _Q
    c = (2 * _D * t1 * t2) % _Q
    d = (2 * z1 * z2) % _Q
    e_v = (b - a) % _Q
    f = (d - c) % _Q
    g = (d + c) % _Q
    h = (b + a) % _Q
    return ((e_v * f) % _Q, (g * h) % _Q, (f * g) % _Q, (e_v * h) % _Q)


def _ed_scalarmult(pt: tuple[int, int, int, int], n: int) -> tuple[int, int, int, int]:
    res = _IDENT
    addend = pt
    while n > 0:
        if n & 1:
            res = _ed_add(res, addend)
        addend = _ed_add(addend, addend)
        n >>= 1
    return res


def _ed_encodepoint(pt: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = pt
    zi = _ed_inv(z)
    x = (x * zi) % _Q
    y = (y * zi) % _Q
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _ed_decodepoint(raw: bytes) -> tuple[int, int, int, int]:
    if len(raw) != 32:
        raise ValueError("Invalid point length")
    y_int = int.from_bytes(raw, "little")
    sign = (y_int >> 255) & 1
    y = y_int & ((1 << 255) - 1)
    if y >= _Q:
        raise ValueError("Invalid y coordinate")
    x = _ed_xrecover(y)
    if (x & 1) != sign:
        x = _Q - x
    if (-x * x + y * y - 1 - _D * x * x * y * y) % _Q != 0:
        raise ValueError("Point not on curve")
    return (x, y, 1, (x * y) % _Q)


def _ed_clamp(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def _pure_ed25519_public(seed: bytes) -> bytes:
    a, _ = _ed_clamp(seed)
    return _ed_encodepoint(_ed_scalarmult(_B, a))


def _pure_ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    a, prefix = _ed_clamp(seed)
    pk = _ed_encodepoint(_ed_scalarmult(_B, a))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % _L
    R = _ed_encodepoint(_ed_scalarmult(_B, r))
    k = int.from_bytes(hashlib.sha512(R + pk + msg).digest(), "little") % _L
    s = (r + k * a) % _L
    return R + s.to_bytes(32, "little")


def _pure_ed25519_verify(pk_bytes: bytes, msg: bytes, sig: bytes) -> bool:
    if len(pk_bytes) != 32 or len(sig) != 64:
        return False
    try:
        A = _ed_decodepoint(pk_bytes)
        R = _ed_decodepoint(sig[:32])
        s = int.from_bytes(sig[32:], "little")
        if s >= _L:
            return False
        k = int.from_bytes(hashlib.sha512(sig[:32] + pk_bytes + msg).digest(), "little") % _L
        lhs = _ed_scalarmult(_B, s)
        rhs = _ed_add(R, _ed_scalarmult(A, k))
        return _ed_encodepoint(lhs) == _ed_encodepoint(rhs)
    except Exception:
        return False


# ------------------------------------------------------------------------------
# Encoding & Key Helpers
# ------------------------------------------------------------------------------
def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    s = text.strip()
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _decode_private_key_bytes(key_str: str) -> bytes:
    raw = (key_str or "").strip()
    if not raw:
        raise ValueError("Empty private key")
    if "BEGIN PRIVATE KEY" in raw and _HAS_CRYPTOGRAPHY:
        priv = serialization.load_pem_private_key(raw.encode("utf-8"), password=None)
        if not isinstance(priv, Ed25519PrivateKey):
            raise ValueError("Not an Ed25519 private key")
        return priv.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    data = _b64u_decode(raw)
    if len(data) != 32:
        raise ValueError("Ed25519 private key must be 32 bytes")
    return data


def _decode_public_key_bytes(key_str: str) -> bytes:
    raw = (key_str or "").strip()
    if not raw:
        raise ValueError("Empty public key")
    if "BEGIN PUBLIC KEY" in raw and _HAS_CRYPTOGRAPHY:
        pub = serialization.load_pem_public_key(raw.encode("utf-8"))
        if not isinstance(pub, Ed25519PublicKey):
            raise ValueError("Not an Ed25519 public key")
        return pub.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    data = _b64u_decode(raw)
    if len(data) != 32:
        raise ValueError("Ed25519 public key must be 32 bytes")
    return data


def generate_ed25519_keypair() -> tuple[str, str]:
    """Generates a new Ed25519 keypair encoded as base64url strings (private, public)."""
    seed = secrets.token_bytes(32)
    if _HAS_CRYPTOGRAPHY:
        priv = Ed25519PrivateKey.from_private_bytes(seed)
        pub_bytes = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    else:
        pub_bytes = _pure_ed25519_public(seed)
    return _b64u_encode(seed), _b64u_encode(pub_bytes)


def derive_public_key(private_key_str: str) -> str:
    seed = _decode_private_key_bytes(private_key_str)
    if _HAS_CRYPTOGRAPHY:
        priv = Ed25519PrivateKey.from_private_bytes(seed)
        pub_bytes = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    else:
        pub_bytes = _pure_ed25519_public(seed)
    return _b64u_encode(pub_bytes)


def normalize_domain(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if "://" in s:
        try:
            s = (urlparse(s).hostname or "").strip().lower()
        except Exception:
            pass
    else:
        s = s.split("/", 1)[0].split(":", 1)[0].strip().lower()
    return s.rstrip(".")


def is_signed_license_key(key: str) -> bool:
    s = (key or "").strip()
    return s.startswith(f"{TOKEN_PREFIX}.") and s.count(".") == 2


def sign_license_token(payload: dict[str, Any], private_key_str: str) -> str:
    """Signs a license payload dict with Ed25519 and returns `SAL1.<payload>.<sig>`."""
    seed = _decode_private_key_bytes(private_key_str)
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    payload_b64 = _b64u_encode(canonical)
    signing_input = f"{TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    if _HAS_CRYPTOGRAPHY:
        priv = Ed25519PrivateKey.from_private_bytes(seed)
        sig = priv.sign(signing_input)
    else:
        sig = _pure_ed25519_sign(seed, signing_input)
    return f"{TOKEN_PREFIX}.{payload_b64}.{_b64u_encode(sig)}"


def build_license_payload(
    *,
    license_id: str,
    holder: str = "",
    plan: str = "annual",
    domain: str = "",
    instance_id: str = "",
    valid_days: int = 365,
    grace_days: int = DEFAULT_GRACE_DAYS,
    status: str = "active",
    issued_at: datetime | None = None,
) -> dict[str, Any]:
    now = issued_at or datetime.now(timezone.utc)
    iat = int(now.timestamp())
    exp = int((now + timedelta(days=int(valid_days))).timestamp()) if int(valid_days) > 0 else 0
    return {
        "v": 1,
        "kid": str(license_id).strip()[:64],
        "plan": str(plan or "annual").strip()[:32],
        "holder": str(holder or "").strip()[:120],
        "domain": normalize_domain(domain),
        "iid": str(instance_id or "").strip()[:64],
        "iat": iat,
        "exp": exp,
        "grace": max(0, int(grace_days)),
        "status": str(status or "active").strip()[:24],
    }


def verify_license_token(
    token: str,
    public_key_str: str,
    *,
    expected_domain: str = "",
    expected_instance_id: str = "",
    grace_days_override: int | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """
    Offline cryptographic verification of a SAL1 Ed25519 license token.
    Validates signature, status, optional domain/instance binding, and expiry + grace period.
    """
    result: dict[str, Any] = {
        "valid": False,
        "reason": "malformed",
        "in_grace_period": False,
        "grace_until": "",
        "expires_at": "",
        "license_id": "",
        "holder": "",
        "plan": "",
        "payload": {},
    }
    raw = (token or "").strip()
    if not is_signed_license_key(raw):
        return result
    if not (public_key_str or "").strip():
        result["reason"] = "no_public_key"
        return result

    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return result

    try:
        pub_bytes = _decode_public_key_bytes(public_key_str)
        sig_bytes = _b64u_decode(parts[2])
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        if _HAS_CRYPTOGRAPHY:
            pub = Ed25519PublicKey.from_public_bytes(pub_bytes)
            try:
                pub.verify(sig_bytes, signing_input)
                sig_ok = True
            except Exception:
                sig_ok = False
        else:
            sig_ok = _pure_ed25519_verify(pub_bytes, signing_input, sig_bytes)
    except Exception:
        result["reason"] = "invalid_signature"
        return result

    if not sig_ok:
        result["reason"] = "invalid_signature"
        return result

    try:
        payload = json.loads(_b64u_decode(parts[1]).decode("utf-8"))
        if not isinstance(payload, dict):
            return result
    except Exception:
        return result

    result["payload"] = payload
    result["license_id"] = str(payload.get("kid") or "")
    result["holder"] = str(payload.get("holder") or "")
    result["plan"] = str(payload.get("plan") or "")

    status = str(payload.get("status") or "active").strip().lower()
    if status != "active":
        result["reason"] = "revoked"
        return result

    bound_domain = normalize_domain(str(payload.get("domain") or ""))
    cur_domain = normalize_domain(expected_domain)
    if bound_domain and cur_domain and bound_domain != cur_domain:
        result["reason"] = "domain_mismatch"
        return result

    bound_iid = str(payload.get("iid") or "").strip()
    cur_iid = str(expected_instance_id or "").strip()
    if bound_iid and cur_iid and bound_iid != cur_iid:
        result["reason"] = "instance_mismatch"
        return result

    now_val = int(now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp())
    exp_val = int(payload.get("exp") or 0)
    if exp_val > 0:
        exp_dt = datetime.fromtimestamp(exp_val, tz=timezone.utc)
        result["expires_at"] = exp_dt.isoformat()
        env_grace = os.getenv("SAL_LICENSE_GRACE_DAYS", "").strip()
        if grace_days_override is not None:
            grace_days = max(0, int(grace_days_override))
        elif env_grace.isdigit():
            grace_days = int(env_grace)
        else:
            grace_days = max(0, int(payload.get("grace", DEFAULT_GRACE_DAYS)))
        grace_end = exp_val + grace_days * 86400
        result["grace_until"] = datetime.fromtimestamp(grace_end, tz=timezone.utc).isoformat()
        if now_val > grace_end:
            result["reason"] = "expired"
            return result
        if now_val > exp_val:
            result["valid"] = True
            result["in_grace_period"] = True
            result["reason"] = "grace_period"
            return result

    result["valid"] = True
    result["reason"] = "ok"
    return result
