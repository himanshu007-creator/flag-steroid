import hashlib
import hmac


def signature_ok(secret: str, raw_body: bytes, header: str | None) -> bool | None:
    """Flagsmith sends hex(HMAC_SHA256(secret, body)) in X-Flagsmith-Signature. None when no secret is configured."""
    if not secret:
        return None
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")
