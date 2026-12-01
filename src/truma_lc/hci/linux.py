"""Linux-Kernelzugriff: HCI-Socket im exklusiven "User Channel".

HCI_CHANNEL_USER (Linux >= 3.13) übergibt einen Bluetooth-Controller
exklusiv an einen Prozess. Der Kernel meldet den Adapter dann gegenüber
bluetoothd (mgmt) als entfernt, und weitere Raw-/User-Bindungen scheitern.
Damit können weder BlueZ noch dbus-ble-sensors (Raw-HCI, siehe ANALYSE B3)
den Dongle nutzen, während dieser Dienst läuft.

Nur Standardbibliothek: socket/fcntl + ctypes für bind() mit hci_channel,
das Pythons socket-Modul für BTPROTO_HCI nicht setzen kann.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import fcntl
import os
import socket
import struct
import time
from dataclasses import dataclass
from typing import Optional

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCI_CHANNEL_USER = 1
HCI_MAX_DEV = 16

# ioctl-Nummern aus linux/include/net/bluetooth/hci_sock.h: _IOW('H', n, int)
HCIDEVUP = 0x400448C9
HCIDEVDOWN = 0x400448CA
HCIGETDEVINFO = 0x800448D3

HCI_BUS_NAMES = {0: "VIRTUAL", 1: "USB", 2: "PCCARD", 3: "UART", 4: "RS232", 5: "PCI", 6: "SDIO", 7: "SPI", 8: "I2C", 9: "SMD", 10: "VIRTIO"}
HCI_UP_FLAG = 1 << 0


class _SockaddrHci(ctypes.Structure):
    _fields_ = [("hci_family", ctypes.c_ushort), ("hci_dev", ctypes.c_ushort), ("hci_channel", ctypes.c_ushort)]


class _HciDevStats(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in
                ("err_rx", "err_tx", "cmd_tx", "evt_rx", "acl_tx", "acl_rx", "sco_tx", "sco_rx", "byte_rx", "byte_tx")]


class _HciDevInfo(ctypes.Structure):
    _fields_ = [
        ("dev_id", ctypes.c_uint16),
        ("name", ctypes.c_char * 8),
        ("bdaddr", ctypes.c_uint8 * 6),
        ("flags", ctypes.c_uint32),
        ("type", ctypes.c_uint8),
        ("features", ctypes.c_uint8 * 8),
        ("pkt_type", ctypes.c_uint32),
        ("link_policy", ctypes.c_uint32),
        ("link_mode", ctypes.c_uint32),
        ("acl_mtu", ctypes.c_uint16),
        ("acl_pkts", ctypes.c_uint16),
        ("sco_mtu", ctypes.c_uint16),
        ("sco_pkts", ctypes.c_uint16),
        ("stat", _HciDevStats),
    ]


@dataclass(frozen=True)
class AdapterInfo:
    index: int
    name: str
    address: str
    bus: str
    up: bool


def _fmt_addr(raw) -> str:
    return ":".join(f"{b:02X}" for b in reversed(bytes(raw)))


def list_adapters() -> list[AdapterInfo]:
    """Alle Controller per HCIGETDEVINFO (funktioniert auch ohne bluetoothd)."""
    out = []
    try:
        s = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI)
    except OSError:
        return out
    try:
        for idx in range(HCI_MAX_DEV):
            info = _HciDevInfo(dev_id=idx)
            try:
                fcntl.ioctl(s.fileno(), HCIGETDEVINFO, info)
            except OSError:
                continue
            out.append(AdapterInfo(
                index=idx,
                name=info.name.decode(errors="replace"),
                address=_fmt_addr(info.bdaddr),
                bus=HCI_BUS_NAMES.get(info.type & 0x0F, str(info.type & 0x0F)),
                up=bool(info.flags & HCI_UP_FLAG),
            ))
    finally:
        s.close()
    return out


def resolve_adapter(address: Optional[str], index: Optional[int], allow_non_usb: bool) -> AdapterInfo:
    adapters = list_adapters()
    if address:
        match = [a for a in adapters if a.address == address.upper()]
    elif index is not None:
        match = [a for a in adapters if a.index == index]
    else:
        raise ValueError("Adapter muss per MAC (empfohlen) oder Index festgelegt werden")
    if not match:
        raise LookupError(f"Adapter {address or index} nicht gefunden; vorhanden: {adapters}")
    a = match[0]
    if a.bus != "USB" and not allow_non_usb:
        # Schutz: den Onboard-Chip (UART) nicht versehentlich Ruuvi/VenusOS_BLE wegnehmen
        raise PermissionError(f"{a.name} hängt an {a.bus}, nicht USB – nur mit allow_non_usb = yes")
    return a


class UserChannel:
    """Rohe HCI-Pakete (H4-Format: 1 Byte Typ + Paket) über den User Channel."""

    def __init__(self, fd: int) -> None:
        self.fd = fd

    @classmethod
    def open(cls, index: int, retries: int = 10) -> "UserChannel":
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        last_err = 0
        for _ in range(retries):
            fd = libc.socket(AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_CLOEXEC, BTPROTO_HCI)
            if fd < 0:
                raise OSError(ctypes.get_errno(), "socket(AF_BLUETOOTH) fehlgeschlagen")
            # Adapter herunterfahren, sonst verweigert der Kernel den User Channel (EBUSY)
            try:
                fcntl.ioctl(fd, HCIDEVDOWN, index)
            except OSError:
                pass
            addr = _SockaddrHci(AF_BLUETOOTH, index, HCI_CHANNEL_USER)
            if libc.bind(fd, ctypes.byref(addr), ctypes.sizeof(addr)) == 0:
                return cls(fd)
            last_err = ctypes.get_errno()
            os.close(fd)
            if last_err not in (errno.EBUSY, errno.EALREADY):
                break
            time.sleep(0.5)  # bluetoothd/dbus-ble-sensors haben ihn evtl. gerade wieder hochgefahren
        raise OSError(last_err, f"HCI User Channel für hci{index}: {os.strerror(last_err)}")

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def read(self, timeout: float) -> Optional[bytes]:
        import select

        r, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        if not r:
            return None
        return os.read(self.fd, 4096)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass


def pack_sockaddr(index: int) -> bytes:
    """Nur für Tests/Doku: Layout von struct sockaddr_hci."""
    return struct.pack("<HHH", AF_BLUETOOTH, index, HCI_CHANNEL_USER)
