"""Standard Webhooks signing, as Formbricks does it (verified against recorded fixtures).

signature = base64(HMAC-SHA256(base64decode(secret without "whsec_"), "{id}.{timestamp}.{body}"))
header    = "v1," + signature
"""

import base64
import hashlib
import hmac


def sign(secret: str, webhook_id: str, timestamp: str, body: str) -> str:
    key = base64.b64decode(secret.strip().removeprefix("whsec_"))
    digest = hmac.new(key, f"{webhook_id}.{timestamp}.{body}".encode(), hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()
