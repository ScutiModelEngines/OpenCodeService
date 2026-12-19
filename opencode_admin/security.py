"""Password hashes, signed session cookies and API keys. Standard library only."""
import hashlib
import hmac
import secrets
import time
from pathlib import Path

SESSION_TTL = 7 * 24 * 3600
KEY_PREFIX = "ocs_"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def load_secret(path: Path) -> bytes:
    """Session signing key, generated on first start and kept in the data volume."""
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        path.chmod(0o600)
    return path.read_bytes()


def make_session(secret: bytes, now: float | None = None) -> str:
    exp = str(int((now or time.time()) + SESSION_TTL))
    body = f"{exp}.{secrets.token_hex(8)}"
    return f"{body}.{hmac.new(secret, body.encode(), 'sha256').hexdigest()}"


def check_session(secret: bytes, token: str, now: float | None = None) -> bool:
    body, _, sig = token.rpartition(".")
    if not hmac.compare_digest(hmac.new(secret, body.encode(), "sha256").hexdigest(), sig):
        return False
    exp = body.split(".")[0]
    return exp.isdigit() and int(exp) > (now or time.time())


def new_api_key() -> tuple[str, str, str]:
    """Return (key, prefix shown in the list, sha256 stored in the database). The key is shown once."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, key[:10], hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()
