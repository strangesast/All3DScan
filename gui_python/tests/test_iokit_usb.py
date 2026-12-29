"""Finding USB scanners on macOS.

Most of these run anywhere, against a stand-in for Apple's frameworks that
also counts what is handed out and released. RegistryTests reads the real
registry and runs on a Mac only; it needs no scanner.

    .venv/bin/python -m unittest gui_python/tests/test_iokit_usb.py
"""

import io
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent))  # for a file run by itself
import own_settings  # noqa: E402,F401 - keeps the run out of the person's settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from common import apply_dark_theme, configure_opengl  # noqa: E402

if QApplication.instance() is None:
    configure_opengl()  # before the QApplication, which reads it

import all3dscan_engine as engine  # noqa: E402
import app  # noqa: E402
import iokit_usb  # noqa: E402
import scanners  # noqa: E402

qt_app = QApplication.instance() or QApplication([])
apply_dark_theme(qt_app)

OTTER = {"idVendor": 0x2bc5, "idProduct": 0x06da}
FERRET = {"idVendor": 0x2bc5, "idProduct": 0x0001}  # only the vendor is listed
POP4 = {"idVendor": 0x2207, "idProduct": 0x110c}
KEYBOARD = {"idVendor": 0x05ac, "idProduct": 0x0250}
OTTER_NAME = "Creality 06da — cannot scan yet"
MOCK = object()  # a window with the stand-in camera, as `--mock` gives it


class FakeFrameworks:
    """Stands in for both IOKit and CoreFoundation, over a list of devices'
    properties. `held` is everything handed out and not yet released."""

    NUMBER, STRING = 22, 7  # type ids

    def __init__(self, *devices, status=0, query=True, valid=True):
        self.devices, self.status, self.query, self.valid = devices, status, query, valid
        self.held = {}
        self._last = 0

    def _give(self, thing) -> int:
        self._last += 1
        self.held[self._last] = thing
        return self._last

    def _release(self, handle) -> int:
        del self.held[handle]  # a KeyError if it is not held
        return 0

    CFRelease = IOObjectRelease = _release

    def IOServiceMatching(self, name):
        assert name == b"IOUSBHostDevice", name
        return self._give("query") if self.query else None

    def IOServiceGetMatchingServices(self, _port, matching, devices):
        self._release(matching)
        if self.status == 0:
            devices._obj.value = self._give(iter(self.devices)) if self.devices else 0
        return self.status

    def IOIteratorNext(self, iterator):
        device = next(self.held[iterator], None)
        return 0 if device is None else self._give(device)

    def IOIteratorIsValid(self, iterator):
        return int(iterator in self.held and self.valid)

    def CFStringCreateWithCString(self, _allocator, text, _encoding):
        return self._give(text.decode())

    def IORegistryEntryCreateCFProperty(self, device, key, _allocator, _options):
        value = self.held[device].get(self.held[key])
        return None if value is None else self._give(value)

    def CFGetTypeID(self, value):
        return self.NUMBER if isinstance(self.held[value], int) else self.STRING

    def CFNumberGetTypeID(self):
        return self.NUMBER

    def CFNumberGetValue(self, value, _type, number):
        number._obj.value = self.held[value]
        return True


class StandInTestCase(unittest.TestCase):
    """On a Mac, as far as `scanners` can tell, whatever this runs on."""

    def setUp(self):
        patch = mock.patch.object(scanners.sys, "platform", "darwin")
        patch.start()
        self.addCleanup(patch.stop)

    def bus(self, *devices, **how):
        """Puts these devices on the bus, until the test ends or calls again."""
        fake = FakeFrameworks(*devices, **how)
        patch = mock.patch.object(iokit_usb, "_frameworks", lambda: (fake, fake))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(lambda: self.assertEqual(fake.held, {}, "not released"))
        return fake


class ReaderTests(StandInTestCase):
    """What the reader makes of the registry, and that it keeps none of it."""

    def test_ids_are_written_as_sysfs_writes_them(self):
        self.bus(OTTER, {"idVendor": 0x5, "idProduct": 0xABCD})
        self.assertEqual(scanners.usb_devices(), [("2bc5", "06da"), ("0005", "abcd")])

    def test_an_empty_bus_is_an_empty_list(self):
        self.bus()
        self.assertEqual(scanners.usb_devices(), [])

    def test_a_device_without_both_ids_is_passed_over(self):
        self.bus({}, {"idVendor": 0x2bc5}, {"idProduct": 0x06da},
                 {"idVendor": "2bc5", "idProduct": 0x06da}, OTTER)
        self.assertEqual(scanners.usb_devices(), [("2bc5", "06da")])

    def test_a_query_that_fails_raises(self):
        self.bus(OTTER, status=-536870212)  # 0xe00002bc, kIOReturnError
        with self.assertRaisesRegex(OSError, "0xe00002bc"):
            scanners.usb_devices()

    def test_a_query_that_cannot_be_made_raises(self):
        self.bus(OTTER, query=False)
        with self.assertRaises(OSError):
            scanners.usb_devices()

    def test_a_list_cut_short_raises(self):
        self.bus(OTTER, valid=False)
        with self.assertRaises(OSError):
            scanners.usb_devices()

    def test_everything_is_released_when_reading_a_device_fails(self):
        fake = self.bus(OTTER)
        with mock.patch.object(fake, "CFGetTypeID", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                scanners.usb_devices()
        self.assertEqual(fake.held, {})


class MatchingTests(StandInTestCase):
    """The registry's ids against the shipped resources/devices.json."""

    def test_an_otter_is_named_and_not_offered_for_scanning(self):
        self.bus(KEYBOARD, OTTER)
        found = scanners.plugged_in()
        self.assertEqual([(s.key, s.name, s.drivable) for s in found],
                         [("2bc5:06da", OTTER_NAME, False)])
        self.assertIn("Otter", found[0].label)

    def test_another_model_from_the_vendor_gets_the_vendor_wide_entry(self):
        self.bus(FERRET)
        found = scanners.plugged_in()
        self.assertEqual([s.key for s in found], ["2bc5:0001"])
        self.assertIn("any product on vendor 2bc5", found[0].label)

    def test_two_of_a_model_are_listed_once(self):
        self.bus(OTTER, OTTER)
        self.assertEqual(len(scanners.plugged_in()), 1)

    def test_devices_that_are_not_scanners_are_ignored(self):
        self.bus(KEYBOARD)
        self.assertEqual(scanners.plugged_in(), [])


class SourceTests(unittest.TestCase):
    """Which of the two places the ids are read from."""

    def sysfs(self) -> Path:
        root = tempfile.TemporaryDirectory(prefix="all3dscan-sysfs-")
        self.addCleanup(root.cleanup)
        device = Path(root.name) / "1-1"
        device.mkdir()
        (device / "idVendor").write_text("2bc5\n")
        (device / "idProduct").write_text("06da\n")
        return Path(root.name)

    def test_linux_reads_sysfs_and_never_the_registry(self):
        with (mock.patch.object(scanners.sys, "platform", "linux"),
              mock.patch.object(scanners, "SYSFS_USB", self.sysfs()),
              mock.patch.object(iokit_usb, "_frameworks", side_effect=AssertionError)):
            self.assertEqual(scanners.usb_devices(), [("2bc5", "06da")])

    def test_a_sysfs_that_is_given_is_read_on_a_mac_too(self):
        with (mock.patch.object(scanners.sys, "platform", "darwin"),
              mock.patch.object(iokit_usb, "_frameworks", side_effect=AssertionError)):
            self.assertEqual(scanners.usb_devices(self.sysfs()), [("2bc5", "06da")])


class PickerTests(StandInTestCase):
    """The scanner list in the window as scanners come and go."""

    def open_window(self, sensor=MOCK) -> app.MainWindow:
        # Asked for the POP 4, a Mac's engine always says there is none.
        if sensor is MOCK:
            sensor = engine.MockDepthSensor(160, 120, seed=0)
        window = app.MainWindow(sensor, open_pop4=mock.Mock(side_effect=AssertionError),
                                pop4_present=lambda: False)
        self.addCleanup(window.close)
        window._presence.stop()  # each look here is the test's own
        return window

    def others(self, window) -> list[str]:
        device = window.scan_panel.device
        return [device.itemText(i) for i in range(device.count())
                if device.itemData(i) not in ("pop4", "mock")]

    def test_it_follows_a_scanner_being_unplugged_and_plugged_in_again(self):
        self.bus()
        window = self.open_window()
        self.assertEqual(self.others(window), [])
        for devices, listed in (((OTTER,), [OTTER_NAME]), ((OTTER,), [OTTER_NAME]),
                                ((KEYBOARD,), []), ((OTTER,), [OTTER_NAME]), ((), [])):
            self.bus(*devices)
            window._check_pop4_present()
            self.assertEqual(self.others(window), listed)

    def test_a_failed_look_leaves_the_list_as_it_was(self):
        self.bus(OTTER)
        window = self.open_window()
        self.bus(status=-536870212)
        said = io.StringIO()
        with redirect_stderr(said):
            window._check_pop4_present()
        self.assertIn("looking for scanners failed", said.getvalue())
        self.assertEqual(self.others(window), [OTTER_NAME])
        self.bus()
        window._check_pop4_present()
        self.assertEqual(self.others(window), [])

    def test_a_pop_4_on_the_bus_is_not_offered_as_usable(self):
        # Its backend is Linux only, though finding it no longer is.
        self.bus(POP4)
        window = self.open_window()
        device = window.scan_panel.device
        self.assertFalse(device.model().item(device.findData("pop4")).isEnabled())
        self.assertEqual(self.others(window), [])

    def test_the_app_without_mock_does_not_try_to_open_a_pop_4(self):
        # Started that way the POP 4 is already picked, so being found on
        # the bus would be enough for the window to open it.
        self.bus(POP4)
        window = self.open_window(sensor=None)
        self.assertTrue(window.scan_panel.pop4)
        for _ in range(3):
            window._check_pop4_present()
        self.assertFalse(window._connecting)
        self.assertFalse(window.scan_panel.new_scan_button.isEnabled())
        self.assertEqual(window.scan_panel.connection.text(), "No scanner")


@unittest.skipUnless(sys.platform == "darwin", "reads the macOS I/O Registry")
class RegistryTests(unittest.TestCase):
    """The real frameworks, with whatever is plugged in."""

    def test_it_agrees_with_ioreg(self):
        listed = subprocess.run(["/usr/sbin/ioreg", "-a", "-r", "-c", "IOUSBHostDevice"],
                                capture_output=True, check=True, timeout=30).stdout
        ids = set()

        def walk(entry):
            if "idVendor" in entry and "idProduct" in entry:
                ids.add((f"{entry['idVendor']:04x}", f"{entry['idProduct']:04x}"))
            for child in entry.get("IORegistryEntryChildren", ()):
                walk(child)

        for entry in plistlib.loads(listed) if listed.strip() else ():
            walk(entry)
        self.assertEqual(set(iokit_usb.usb_devices()), ids)

    def test_the_engine_has_no_pop_4_to_offer(self):
        self.assertFalse(engine.pop4_present())
        with self.assertRaisesRegex(OSError, "without POP 4 support"):
            engine.Pop4Sensor()


if __name__ == "__main__":
    unittest.main()
