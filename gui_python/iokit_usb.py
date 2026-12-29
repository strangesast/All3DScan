"""The USB devices on a Mac, read from the I/O Registry.

macOS has no /sys. The registry is where it keeps the same ids, and reading
them opens no device, so nothing here can disturb a scanner or needs
permission to use one.
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, byref, c_bool, c_char_p, c_int, c_int32, c_long, c_ulong, c_void_p
from functools import lru_cache

#: IOKit's object handles are Mach port names: 32 bits, not pointers.
io_object_t = ctypes.c_uint32

UTF8 = 0x08000100  # kCFStringEncodingUTF8
SINT32 = 3  # kCFNumberSInt32Type


@lru_cache(maxsize=None)
def _frameworks():
    """IOKit and CoreFoundation, with the calls used here declared."""
    iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    for function, result, *arguments in (
        (iokit.IOServiceMatching, c_void_p, c_char_p),
        (iokit.IOServiceGetMatchingServices, c_int, io_object_t, c_void_p, POINTER(io_object_t)),
        (iokit.IOIteratorNext, io_object_t, io_object_t),
        (iokit.IOIteratorIsValid, c_int, io_object_t),
        (iokit.IORegistryEntryCreateCFProperty, c_void_p,
         io_object_t, c_void_p, c_void_p, ctypes.c_uint32),
        (iokit.IOObjectRelease, c_int, io_object_t),
        (cf.CFStringCreateWithCString, c_void_p, c_void_p, c_char_p, ctypes.c_uint32),
        (cf.CFGetTypeID, c_ulong, c_void_p),
        (cf.CFNumberGetTypeID, c_ulong),
        (cf.CFNumberGetValue, c_bool, c_void_p, c_long, c_void_p),
        (cf.CFRelease, None, c_void_p),
    ):
        function.restype = result
        function.argtypes = arguments
    return iokit, cf


def _number(iokit, cf, device: int, name: bytes) -> int | None:
    """One of a device's properties, or None if it has no such number."""
    key = cf.CFStringCreateWithCString(None, name, UTF8)
    if not key:
        return None
    try:
        value = iokit.IORegistryEntryCreateCFProperty(device, key, None, 0)
    finally:
        cf.CFRelease(key)
    if not value:
        return None
    try:
        number = c_int32()
        if (cf.CFGetTypeID(value) != cf.CFNumberGetTypeID()
                or not cf.CFNumberGetValue(value, SINT32, byref(number))):
            return None
        return number.value
    finally:
        cf.CFRelease(value)


def usb_devices() -> list[tuple[str, str]]:
    """Every USB device's (vendor id, product id), written as sysfs writes
    them: four lower case hex digits.

    Raises OSError if the registry cannot be read to the end, so that a
    failed look is not taken for an empty bus.
    """
    iokit, cf = _frameworks()
    matching = iokit.IOServiceMatching(b"IOUSBHostDevice")
    if not matching:
        raise OSError("IOKit could not make a query for USB devices")
    devices = io_object_t()
    # This releases `matching`, whether or not it succeeds.
    status = iokit.IOServiceGetMatchingServices(0, matching, byref(devices))
    if status:
        raise OSError(f"IOKit could not list the USB devices (0x{status & 0xffffffff:08x})")
    if not devices.value:
        return []  # how it says that nothing matched
    found = []
    try:
        while device := iokit.IOIteratorNext(devices.value):
            try:
                vendor = _number(iokit, cf, device, b"idVendor")
                product = _number(iokit, cf, device, b"idProduct")
            finally:
                iokit.IOObjectRelease(device)
            if vendor is not None and product is not None:
                found.append((f"{vendor:04x}", f"{product:04x}"))
        if not iokit.IOIteratorIsValid(devices.value):
            raise OSError("the USB devices changed while IOKit was listing them")
    finally:
        iokit.IOObjectRelease(devices.value)
    return found
