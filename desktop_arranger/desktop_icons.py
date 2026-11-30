"""Windows desktop icon layout helpers.

Desktop icons live in a ListView control owned by Explorer. There is no public
Python API for sorting them, so on Windows we talk to that control directly:
read each icon's label, sort the labels, and set the icon positions in a grid.

This is Windows-only. On other platforms :func:`arrange_desktop_icons` returns
an error message instead of failing the whole run.
"""

from __future__ import annotations

import ctypes
import os
import time
from typing import Any

WM_COMMAND = 0x0111
AUTO_ARRANGE_COMMAND = 0x7402
LVM_FIRST = 0x1000
LVM_SETITEMPOSITION = LVM_FIRST + 15
LVM_GETITEMPOSITION = LVM_FIRST + 16
LVM_GETITEMCOUNT = LVM_FIRST + 4
LVM_GETITEMTEXTA = LVM_FIRST + 45
LVM_GETITEMSPACING = LVM_FIRST + 51
LVIF_TEXT = 0x0001
SPI_GETWORKAREA = 0x0030
SHCNE_ASSOCCHANGED = 0x08000000
SHCNF_IDLIST = 0x0000
PROCESS_VM_OPERATION = 0x0008
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x0002
MEM_RELEASE = 0x8000
PAGE_READWRITE = 0x0004
FFlags_AUTO_ARRANGE_OFF = 0x00000004


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class LVITEM(ctypes.Structure):
    _fields_ = [
        ("mask", ctypes.c_uint),
        ("iItem", ctypes.c_int),
        ("iSubItem", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("stateMask", ctypes.c_uint),
        ("pszText", ctypes.c_void_p),
        ("cchTextMax", ctypes.c_int),
        ("iImage", ctypes.c_int),
        ("lParam", ctypes.c_ssize_t),
        ("iIndent", ctypes.c_int),
        ("iGroupId", ctypes.c_int),
        ("cColumns", ctypes.c_uint),
        ("puColumns", ctypes.c_void_p),
        ("piColFmt", ctypes.c_void_p),
        ("iGroup", ctypes.c_int),
    ]


def arrange_desktop_icons() -> tuple[bool, str]:
    """Sort all desktop icons by name and place them in a neat grid.

    Returns ``(ok, message)``. This turns off Explorer's *Auto arrange icons*
    setting so the sorted positions stay put.
    """
    if os.name != "nt":
        return False, "Desktop icon layout is only available on Windows"

    try:
        return _arrange_windows_icons()
    except Exception as exc:  # noqa: BLE001 - a failed layout must not fail the move
        return False, f"Could not arrange desktop icons: {exc}"


def _arrange_windows_icons() -> tuple[bool, str]:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [
        wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR
    ]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.SendMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
    ]
    user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT
    ]

    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.VirtualAllocEx.restype = wintypes.LPVOID
    kernel32.VirtualAllocEx.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD
    ]
    kernel32.VirtualFreeEx.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD
    ]
    kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.LPVOID,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.WriteProcessMemory.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.LPVOID,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    shell32.SHChangeNotify.argtypes = [wintypes.LONG, wintypes.UINT, wintypes.LPVOID, wintypes.LPVOID]

    progman, defview, view = _desktop_handles(user32)
    if not view:
        return False, "Could not find the Windows desktop icon list"

    # Explorer refreshes its icon list asynchronously after files are moved.
    time.sleep(0.4)
    count = int(user32.SendMessageW(view, LVM_GETITEMCOUNT, 0, 0))
    if count <= 0:
        return True, "Desktop is empty — nothing to arrange"

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(view, ctypes.byref(pid))
    process = kernel32.OpenProcess(
        PROCESS_VM_OPERATION | PROCESS_VM_READ | PROCESS_VM_WRITE, False, pid.value
    )
    if not process:
        return False, "Could not open the desktop icon list process"

    item_remote = kernel32.VirtualAllocEx(
        process, None, ctypes.sizeof(LVITEM), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE
    )
    text_remote = kernel32.VirtualAllocEx(
        process, None, 1024, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE
    )
    point_remote = kernel32.VirtualAllocEx(
        process, None, ctypes.sizeof(POINT), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE
    )
    if not item_remote or not text_remote or not point_remote:
        for address in (item_remote, text_remote, point_remote):
            if address:
                kernel32.VirtualFreeEx(process, address, 0, MEM_RELEASE)
        kernel32.CloseHandle(process)
        return False, "Could not allocate desktop icon memory"

    try:
        names: list[str] = []
        positions: list[tuple[int, int]] = []
        for index in range(count):
            item = LVITEM(
                mask=LVIF_TEXT,
                iItem=index,
                pszText=text_remote,
                cchTextMax=512,
            )
            written = ctypes.c_size_t()
            kernel32.WriteProcessMemory(
                process, item_remote, ctypes.byref(item), ctypes.sizeof(item),
                ctypes.byref(written),
            )
            user32.SendMessageW(view, LVM_GETITEMTEXTA, index, ctypes.c_void_p(item_remote).value)
            names.append(_read_remote_text(kernel32, process, text_remote))
            user32.SendMessageW(
                view, LVM_GETITEMPOSITION, index, ctypes.c_void_p(point_remote).value
            )
            point = POINT()
            _read_structure(kernel32, process, point_remote, point)
            positions.append((point.x, point.y))

        packed_spacing = int(user32.SendMessageW(view, LVM_GETITEMSPACING, 0, 0))
        spacing_x = packed_spacing & 0xFFFF
        spacing_y = (packed_spacing >> 16) & 0xFFFF
        if spacing_x < 20:
            spacing_x = 75
        if spacing_y < 20:
            spacing_y = 105

        area = RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(area), 0)
        origin_x = min(point[0] for point in positions)
        origin_y = min(point[1] for point in positions)
        rows = max(1, min(count, (area.bottom - area.top - origin_y) // spacing_y))

        if _auto_arrange_is_on():
            user32.SendMessageW(progman, WM_COMMAND, AUTO_ARRANGE_COMMAND, 0)

        ordered = sorted(range(count), key=lambda index: names[index].casefold())
        for new_index, old_index in enumerate(ordered):
            column = new_index // rows
            row = new_index % rows
            x = origin_x + column * spacing_x
            y = origin_y + row * spacing_y
            lparam = (y & 0xFFFF) << 16 | (x & 0xFFFF)
            user32.SendMessageW(view, LVM_SETITEMPOSITION, old_index, lparam)

        shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
        return True, f"Arranged {count} desktop icons by name"
    finally:
        for address in (item_remote, text_remote, point_remote):
            kernel32.VirtualFreeEx(process, address, 0, MEM_RELEASE)
        kernel32.CloseHandle(process)


def _desktop_handles(user32: Any) -> tuple[int, int, int]:
    from ctypes import wintypes

    progman = int(user32.FindWindowW("Progman", None))
    defview = int(user32.FindWindowExW(progman, None, "SHELLDLL_DefView", None))
    if not defview:
        found: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd: int, _lparam: int) -> bool:
            child = int(user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None))
            if child:
                found.append(child)
                return False
            return True

        user32.EnumWindows(enum_proc(callback), 0)
        defview = found[0] if found else 0
    view = int(user32.FindWindowExW(defview, None, "SysListView32", None)) if defview else 0
    return progman, defview, view


def _read_remote_text(kernel32: Any, process: int, address: int) -> str:
    buffer = ctypes.create_string_buffer(1024)
    read = ctypes.c_size_t()
    kernel32.ReadProcessMemory(process, address, buffer, len(buffer), ctypes.byref(read))
    raw = bytes(buffer.value).split(b"\x00", 1)[0]
    try:
        return raw.decode("mbcs", errors="replace")
    except LookupError:  # pragma: no cover - non-Windows mbcs codec
        return raw.decode("cp1252", errors="replace")


def _read_structure(kernel32: Any, process: int, address: int, structure: Any) -> None:
    read = ctypes.c_size_t()
    kernel32.ReadProcessMemory(
        process, address, ctypes.byref(structure), ctypes.sizeof(structure), ctypes.byref(read)
    )


def _auto_arrange_is_on() -> bool:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Bags\1\Desktop",
        ) as key:
            flags, _kind = winreg.QueryValueEx(key, "FFlags")
    except (ImportError, OSError):
        # Unknown state: assume the layout is already usable and do not toggle.
        return False
    return not bool(int(flags) & FFlags_AUTO_ARRANGE_OFF)


__all__ = ["arrange_desktop_icons"]
