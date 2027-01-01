"""Statement password handling. Decrypted contents remain in memory."""
import io
import threading
import time
from types import SimpleNamespace

import msoffcrypto
from msoffcrypto import exceptions
import msoffcrypto.format.xls97 as xls97

# The legacy XLS decoder otherwise uses a temporary file for decrypted data.
# Limit this replacement to the decoder module.
xls97.tempfile = SimpleNamespace(TemporaryFile=io.BytesIO)


class StatementError(Exception):
    def __init__(self, status, code, detail):
        self.status, self.code, self.detail = status, code, detail


def unlock_excel(raw, password):
    # ZIP is the ordinary unencrypted XLSX container. OLE is used by
    # encrypted XLSX and by both encrypted and ordinary legacy XLS.
    if not raw.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        return raw
    try:
        office = msoffcrypto.OfficeFile(io.BytesIO(raw))
        if not office.is_encrypted():
            return raw
        if not password:
            raise StatementError(422, "PASSWORD_REQUIRED", "Enter the password for this statement.")
        if isinstance(office, xls97.Xls97File):
            office.load_key(password=password)
        else:
            office.load_key(password=password, verify_password=True)
        output = io.BytesIO()
        office.decrypt(output)
        return output.getvalue()
    except StatementError:
        raise
    except exceptions.InvalidKeyError:
        raise StatementError(422, "PASSWORD_INCORRECT", "The password did not open this statement.") from None
    except (exceptions.DecryptionError, NotImplementedError):
        raise StatementError(422, "ENCRYPTION_UNSUPPORTED", "This statement's encryption is not supported.") from None
    except Exception:
        raise StatementError(400, "FILE_DAMAGED", "The Excel statement could not be read.") from None


_attempts = {}
_lock = threading.Lock()
_window = 300
_limit = 5


def check_attempts(user_id):
    now = time.monotonic()
    with _lock:
        recent = [t for t in _attempts.get(user_id, []) if now - t < _window]
        _attempts[user_id] = recent
        if len(recent) >= _limit:
            raise StatementError(429, "TOO_MANY_ATTEMPTS", "Too many incorrect passwords. Try again in five minutes.")


def record_failure(user_id):
    with _lock:
        _attempts.setdefault(user_id, []).append(time.monotonic())


def clear_attempts(user_id):
    with _lock:
        _attempts.pop(user_id, None)
