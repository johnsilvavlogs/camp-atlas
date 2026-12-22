"""Keep a Windows LAN listener tied to the selected network profile."""

from contextlib import ExitStack, contextmanager
import ctypes
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from threading import Event, Thread


VERIFY_TIMEOUT = 10
DEBOUNCE_SECONDS = 0.25
NETWORK_PROFILE_LOG = "Microsoft-Windows-NetworkProfile/Operational"
NETWORK_PROFILE_EVENTS = "*[System[EventID=10000 or EventID=10001 or EventID=10002 or EventID=4004]]"
EVT_SUBSCRIBE_FUTURE_STRICT = 0x10001
DEVICE_NOTIFY_CALLBACK = 2


class _UnicastRow(ctypes.Structure):
    # MIB_UNICASTIPADDRESS_ROW prefix. SOCKADDR_INET is 28 bytes.
    _fields_ = [("address", ctypes.c_ubyte * 28), ("luid", ctypes.c_uint64), ("index", ctypes.c_uint32)]


class _InterfaceRow(ctypes.Structure):
    # MIB_IPINTERFACE_ROW prefix.
    _fields_ = [("family", ctypes.c_uint16), ("luid", ctypes.c_uint64), ("index", ctypes.c_uint32)]


def _windows_function(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _check_winerror(status):
    if status:
        raise ctypes.WinError(status)


@contextmanager
def _watch_windows(index, changed, failed):
    ptr, dword = ctypes.c_void_p, ctypes.c_uint32
    iphlpapi = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)
    events = ctypes.WinDLL("wevtapi.dll", use_last_error=True)
    power = ctypes.WinDLL("powrprof.dll", use_last_error=True)
    cancel_ip = _windows_function(iphlpapi, "CancelMibChangeNotify2", dword, ptr)
    close_event = _windows_function(events, "EvtClose", ctypes.c_int, ptr)
    release_power = _windows_function(power, "PowerUnregisterSuspendResumeNotification", dword, ptr)

    callbacks = []
    with ExitStack() as registered:
        for name, row_type in (("NotifyUnicastIpAddressChange", _UnicastRow),
                               ("NotifyIpInterfaceChange", _InterfaceRow)):
            callback_type = ctypes.WINFUNCTYPE(None, ptr, ctypes.POINTER(row_type), ctypes.c_int)

            @callback_type
            def address_changed(_context, row, _kind):
                if row and row.contents.index == index:
                    changed.set()

            callbacks.append(address_changed)
            register = _windows_function(iphlpapi, name, dword, ctypes.c_uint16, callback_type,
                                         ptr, ctypes.c_ubyte, ctypes.POINTER(ptr))
            handle = ptr()
            _check_winerror(register(socket.AF_INET, address_changed, None, False, ctypes.byref(handle)))
            registered.callback(cancel_ip, handle)

        event_callback = ctypes.WINFUNCTYPE(dword, ctypes.c_int, ptr, ptr)

        @event_callback
        def profile_changed(action, _context, _event):
            if action == 0:  # EvtSubscribeActionError
                failed.set()
            changed.set()
            return 0

        subscribe = _windows_function(events, "EvtSubscribe", ptr, ptr, ptr, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ptr, ptr, event_callback, dword)
        subscription = subscribe(None, None, NETWORK_PROFILE_LOG, NETWORK_PROFILE_EVENTS, None, None,
                                 profile_changed, EVT_SUBSCRIBE_FUTURE_STRICT)
        if not subscription:
            raise ctypes.WinError(ctypes.get_last_error())
        registered.callback(close_event, subscription)

        power_callback = ctypes.WINFUNCTYPE(dword, ptr, dword, ptr)

        @power_callback
        def power_changed(_context, event, _setting):
            if event in (0x07, 0x12):  # PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC
                changed.set()
            return 0

        class PowerSubscription(ctypes.Structure):
            _fields_ = [("callback", power_callback), ("context", ptr)]

        notification = PowerSubscription(power_changed, None)
        register_power = _windows_function(power, "PowerRegisterSuspendResumeNotification",
                                           dword, dword, ptr, ctypes.POINTER(ptr))
        handle = ptr()
        _check_winerror(register_power(DEVICE_NOTIFY_CALLBACK, ctypes.byref(notification), ctypes.byref(handle)))
        registered.callback(release_power, handle)
        yield


def _matches_scope(selection, scope):
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    script = Path(__file__).resolve().with_name("Start-Tablet.ps1")
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(script), "-Mode", "VerifyScope", "-ExpectedScope", scope,
             "-Bind", selection["bind"], "-Network", selection["network"],
             "-PythonPath", sys._base_executable],
            capture_output=True, timeout=VERIFY_TIMEOUT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == scope.encode("ascii")


@contextmanager
def monitor_network(selection, scope, on_change):
    """Verify the initial scope and stop once on drift or loss of verification."""
    if not scope:
        yield
        return
    try:
        valid = (os.name == "nt" and re.fullmatch(r"[0-9a-f]{64}", scope)
                 and type(selection["index"]) is int and selection["index"] > 0
                 and IPv4Address(selection["bind"]) in IPv4Network(selection["network"]))
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("Camp Atlas requires the approved Windows sharing scope.")

    changed, failed, stopped = Event(), Event(), Event()

    def verify_changes():
        while changed.wait():
            if stopped.wait(DEBOUNCE_SECONDS):
                return
            # Batch a burst of changes within a bounded window. Notifications during the
            # actual scope query remain pending for the next check.
            changed.clear()
            if failed.is_set() or not _matches_scope(selection, scope):
                if not stopped.is_set():
                    on_change()
                return

    with _watch_windows(selection["index"], changed, failed):
        if not _matches_scope(selection, scope) or failed.is_set():
            raise ValueError("The approved Windows network has changed. Start sharing again from Screens.")
        worker = Thread(target=verify_changes, name="Camp Atlas network monitor", daemon=True)
        worker.start()
        try:
            yield
        finally:
            stopped.set()
            changed.set()
            worker.join()
