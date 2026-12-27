"""Files that hold keys and passwords, encrypted by Windows (DPAPI) so only this Windows user on this PC can read them."""
import ctypes
import json
import os


def dpapi(name, data):
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]
    source, out = ctypes.create_string_buffer(data, len(data)), Blob()
    given = Blob(len(data), ctypes.cast(source, ctypes.c_void_p))
    # 1 = never show a window
    if not getattr(ctypes.WinDLL("crypt32", winmode=0x800), name)(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("Windows could not encrypt or decrypt the saved data.")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.WinDLL("kernel32", winmode=0x800).LocalFree(ctypes.c_void_p(out.data))


def is_plain(raw):
    """Early versions of the app saved plain JSON."""
    return raw.lstrip()[:1] == b"{"


def load(path):
    """The saved object. Raises OSError or ValueError if there is none, it is damaged, or it is another user's."""
    raw = path.read_bytes()
    data = json.loads(raw if is_plain(raw) else dpapi("CryptUnprotectData", raw))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def save(path, data):
    """Replace the file whole or not at all, and only once the new one is known to be readable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        with open(part, "wb") as f:
            f.write(dpapi("CryptProtectData", json.dumps(data).encode()))
            f.flush()
            os.fsync(f.fileno())
        if load(part) != data:
            raise OSError("The saved data could not be read back.")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def upgrade(path):
    """Encrypt a file saved by an early version. If anything goes wrong, the old file stays as it was."""
    try:
        if is_plain(path.read_bytes()):
            save(path, load(path))
    except (OSError, ValueError):
        pass
