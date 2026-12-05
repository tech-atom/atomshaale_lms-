import hashlib
import hmac


def compiler_sync_token(secret_key):
    return hmac.new(
        secret_key.encode('utf-8'),
        b'atomshaale-compiler-sync-v1',
        hashlib.sha256,
    ).hexdigest()
