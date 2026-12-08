"""Persist credentials with Windows DPAPI (current Windows user only)."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def transform(value: bytes, decrypt=False):
    if os.name != "nt":
        raise OSError("本机记住凭证功能需要 Windows。")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    source_buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    # UI_FORBIDDEN prevents interactive credential dialogs during background startup.
    flags = 1
    if decrypt:
        operation = crypt.CryptUnprotectData
        operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        operation.restype = wintypes.BOOL
        success = operation(ctypes.byref(source), None, None, None, None, flags, ctypes.byref(output))
    else:
        operation = crypt.CryptProtectData
        operation.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        operation.restype = wintypes.BOOL
        success = operation(ctypes.byref(source), "VideoTrans MediaKit API Key", None, None, None, flags,
                            ctypes.byref(output))
    if not success:
        raise OSError("Windows 无法加密或读取已保存的凭证，请在当前账户下重新输入 Key。")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        if output.data:
            ctypes.memset(output.data, 0, output.size)
            kernel.LocalFree(output.data)
        ctypes.memset(source_buffer, 0, len(source_buffer))


class CredentialStore:
    def __init__(self, path):
        self.path = Path(path)

    def exists(self):
        return self.path.is_file()

    def save(self, key):
        encrypted = transform(key.encode("utf-8"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_bytes(encrypted)
        temporary.replace(self.path)

    def load(self):
        return transform(self.path.read_bytes(), decrypt=True).decode("utf-8")

    def clear(self):
        self.path.unlink(missing_ok=True)
