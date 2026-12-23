"""Capture the game window through the Windows API. Only importable on Windows."""

from __future__ import annotations

import ctypes
import struct
import zlib
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PW_CLIENTONLY, PW_RENDERFULLCONTENT = 1, 2  # the second is needed for windows drawn by the GPU
PER_MONITOR_AWARE_V2 = -4
EnumProc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


def _declare(library: ctypes.WinDLL, name: str, result: type | None, *args: type) -> None:
    function = getattr(library, name)
    function.restype, function.argtypes = result, args


_declare(user32, "EnumWindows", w.BOOL, EnumProc, w.LPARAM)
_declare(user32, "IsWindowVisible", w.BOOL, w.HWND)
_declare(user32, "IsIconic", w.BOOL, w.HWND)
_declare(user32, "GetClassNameW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
_declare(user32, "GetWindowThreadProcessId", w.DWORD, w.HWND, w.LPDWORD)
_declare(user32, "GetClientRect", w.BOOL, w.HWND, w.LPRECT)
_declare(user32, "GetDC", w.HDC, w.HWND)
_declare(user32, "ReleaseDC", ctypes.c_int, w.HWND, w.HDC)
_declare(user32, "PrintWindow", w.BOOL, w.HWND, w.HDC, w.UINT)
_declare(user32, "SetThreadDpiAwarenessContext", ctypes.c_void_p, ctypes.c_void_p)
_declare(gdi32, "CreateCompatibleDC", w.HDC, w.HDC)
_declare(gdi32, "CreateDIBSection", w.HBITMAP, w.HDC, ctypes.c_void_p, w.UINT,
         ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD)
_declare(gdi32, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
_declare(gdi32, "DeleteObject", w.BOOL, w.HGDIOBJ)
_declare(gdi32, "DeleteDC", w.BOOL, w.HDC)
_declare(gdi32, "GdiFlush", w.BOOL)
_declare(kernel32, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_declare(kernel32, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, w.LPDWORD)
_declare(kernel32, "CloseHandle", w.BOOL, w.HANDLE)


def _program(window: int) -> str:
    """File name of the program that owns a window, in lower case."""
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return ""
    try:
        path = ctypes.create_unicode_buffer(1024)
        size = w.DWORD(len(path))
        found = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        return path.value.rsplit("\\", 1)[-1].lower() if found else ""
    finally:
        kernel32.CloseHandle(process)


def _game_window() -> int | None:
    found: list[int] = []

    def visit(window: int, _: int) -> bool:
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(window, name, len(name))
        # The class rules out a mod loader's console, which belongs to the same program.
        if (name.value == "UnityWndClass" and user32.IsWindowVisible(window) and not user32.IsIconic(window)
                and _program(window).startswith("umamusume")):
            found.append(window)
        return not found

    user32.EnumWindows(EnumProc(visit), 0)
    return found[0] if found else None


def png(width: int, height: int, bgrx: bytes) -> bytes:
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgrx[2::4], bgrx[1::4], bgrx[0::4]
    stride = width * 3
    rows = b"".join(b"\0" + rgb[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def capture() -> bytes | None:
    """PNG of the game window, or None when there is no visible one."""
    user32.SetThreadDpiAwarenessContext(PER_MONITOR_AWARE_V2)  # real pixels on scaled displays
    window = _game_window()
    if window is None:
        return None
    rect = w.RECT()
    user32.GetClientRect(window, ctypes.byref(rect))
    width, height = rect.right, rect.bottom
    if not (width and height):
        return None
    # BITMAPINFOHEADER for 32-bit pixels; the negative height puts the top row first.
    header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = ctypes.c_void_p()
    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateDIBSection(screen, header, 0, ctypes.byref(pixels), None, 0)
    try:
        if not bitmap:
            raise OSError("could not create a bitmap")
        previous = gdi32.SelectObject(memory, bitmap)
        printed = user32.PrintWindow(window, memory, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
        gdi32.GdiFlush()
        data = ctypes.string_at(pixels, width * height * 4)
        gdi32.SelectObject(memory, previous)
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)
    if not printed:
        raise OSError("Windows could not read the game window")
    return png(width, height, data)
