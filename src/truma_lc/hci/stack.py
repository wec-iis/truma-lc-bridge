"""Minimaler BLE-Central-Stack: HCI -> L2CAP (LE, feste Kanäle) -> ATT-Client.

Bewusst klein gehalten: genau das, was eine LevelControl-Abfrage braucht
(passiv scannen, verbinden, Charakteristiken finden, lesen, ohne Response
schreiben, trennen). Kein Pairing (SMP wird höflich abgelehnt), keine
Mehrfachverbindungen. Referenz: Bluetooth Core Specification, Vol 4 Part E
(HCI), Vol 3 Part A (L2CAP), Vol 3 Part F (ATT), Vol 3 Part G (GATT).

Getestet gegen einen simulierten Controller (tests/fake_controller.py),
NICHT gegen reale Hardware.
"""

from __future__ import annotations

import logging
import struct
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

log = logging.getLogger(__name__)

# H4-Pakettypen
PKT_CMD, PKT_ACL, PKT_EVT = 0x01, 0x02, 0x04

# Opcodes (OGF << 10 | OCF)
OP_DISCONNECT = 0x0406
OP_SET_EVENT_MASK = 0x0C01
OP_RESET = 0x0C03
OP_READ_BUFFER_SIZE = 0x1005
OP_READ_BD_ADDR = 0x1009
OP_LE_SET_EVENT_MASK = 0x2001
OP_LE_READ_BUFFER_SIZE = 0x2002
OP_LE_SET_SCAN_PARAMS = 0x200B
OP_LE_SET_SCAN_ENABLE = 0x200C
OP_LE_CREATE_CONN = 0x200D
OP_LE_CREATE_CONN_CANCEL = 0x200E
OP_LE_CONN_UPDATE = 0x2013

# Events
EVT_DISCONN_COMPLETE = 0x05
EVT_CMD_COMPLETE = 0x0E
EVT_CMD_STATUS = 0x0F
EVT_NUM_COMP_PKTS = 0x13
EVT_LE_META = 0x3E
LE_CONN_COMPLETE = 0x01
LE_ADV_REPORT = 0x02

# L2CAP feste Kanäle
CID_ATT, CID_SIGNAL, CID_SMP = 0x0004, 0x0005, 0x0006

# ATT
ATT_ERROR_RSP = 0x01
ATT_MTU_REQ, ATT_MTU_RSP = 0x02, 0x03
ATT_READ_BY_TYPE_REQ, ATT_READ_BY_TYPE_RSP = 0x08, 0x09
ATT_READ_REQ, ATT_READ_RSP = 0x0A, 0x0B
ATT_READ_BLOB_REQ, ATT_READ_BLOB_RSP = 0x0C, 0x0D
ATT_WRITE_REQ, ATT_WRITE_RSP = 0x12, 0x13
ATT_NOTIFY, ATT_INDICATE, ATT_CONFIRM = 0x1B, 0x1D, 0x1E
ATT_WRITE_CMD = 0x52
ATT_ERR_ATTR_NOT_FOUND = 0x0A
ATT_ERR_REQ_NOT_SUPPORTED = 0x06
ATT_RESPONSES = {0x01, 0x03, 0x05, 0x07, 0x09, 0x0B, 0x0D, 0x0F, 0x11, 0x13, 0x17, 0x19}
ATT_PEER_REQUESTS = {0x04, 0x06, 0x08, 0x0A, 0x0C, 0x0E, 0x10, 0x12, 0x16, 0x18, 0x20}
DEFAULT_MTU = 23
PREFERRED_MTU = 247  # passt mit L2CAP-Header in ein 251-Byte-LE-Paket
GATT_CHARACTERISTIC_DECL = 0x2803

BT_BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"


DISCONNECT_REASONS = {
    0x08: "Verbindungs-Timeout (Funkabriss)",
    0x13: "vom Sensor beendet",
    0x16: "von uns beendet",
    0x3B: "unpassende Verbindungsparameter",
    0x3D: "MIC-Fehler",
    0x3E: "Verbindungsaufbau gescheitert",
}


class Transport(Protocol):
    def write(self, data: bytes) -> None: ...
    def read(self, timeout: float) -> Optional[bytes]: ...
    def close(self) -> None: ...


class HciError(Exception):
    def __init__(self, msg: str, status: Optional[int] = None) -> None:
        super().__init__(msg if status is None else f"{msg} (Status 0x{status:02X})")
        self.status = status


class AttError(HciError):
    pass


class Disconnected(HciError):
    """Verbindung getrennt; .reason = HCI-Trennungsgrund (z. B. 0x08, 0x3E)."""

    def __init__(self, msg: str, reason: Optional[int] = None) -> None:
        super().__init__(msg)
        self.reason = reason


def addr_to_bytes(addr: str) -> bytes:
    return bytes(int(x, 16) for x in reversed(addr.split(":")))


def bytes_to_addr(raw: bytes) -> str:
    return ":".join(f"{b:02X}" for b in reversed(raw))


def uuid_from_le(raw: bytes) -> str:
    if len(raw) == 2:
        return f"0000{int.from_bytes(raw, 'little'):04x}{BT_BASE_UUID_SUFFIX}"
    h = raw[::-1].hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


@dataclass
class Advertisement:
    address: str
    address_type: int
    event_type: int
    rssi: int
    data: bytes
    name: Optional[str] = None
    uuids: list[str] = field(default_factory=list)
    manufacturer: dict[int, bytes] = field(default_factory=dict)
    service_data: dict[str, bytes] = field(default_factory=dict)


def fast_interval(req_min: int, req_max: int, fast_max: int = 24) -> tuple[int, int]:
    """Intervall (1,25-ms-Einheiten) im vom Peer erlaubten Bereich, möglichst schnell.

    Liegt req_min über fast_max, wird req_min genommen (langsamer geht der Peer nicht mit)."""
    req_min = max(6, req_min)            # Spezifikation: min. 7,5 ms
    req_max = max(req_min, req_max)
    new_max = min(req_max, max(req_min, fast_max))
    return req_min, new_max


def parse_ad(adv: Advertisement) -> Advertisement:
    """AD-Strukturen (Core Spec Supplement Part A) zerlegen."""
    d, i = adv.data, 0
    while i < len(d):
        ln = d[i]
        if ln == 0 or i + 1 + ln > len(d):
            break
        t, v = d[i + 1], d[i + 2: i + 1 + ln]
        if t in (0x08, 0x09):
            adv.name = v.decode("utf-8", errors="replace")
        elif t in (0x02, 0x03):
            adv.uuids += [uuid_from_le(v[k:k + 2]) for k in range(0, len(v) - 1, 2)]
        elif t in (0x06, 0x07):
            adv.uuids += [uuid_from_le(v[k:k + 16]) for k in range(0, len(v) - 15, 16)]
        elif t == 0xFF and len(v) >= 2:
            adv.manufacturer[int.from_bytes(v[:2], "little")] = bytes(v[2:])
        elif t == 0x16 and len(v) >= 2:
            adv.service_data[uuid_from_le(v[:2])] = bytes(v[2:])
        i += 1 + ln
    return adv


class Central:
    def __init__(self, transport: Transport, clock: Callable[[], float] = time.monotonic) -> None:
        self.t = transport
        self.clock = clock
        self.on_advertisement: Optional[Callable[[Advertisement], None]] = None
        self._cmd: dict[int, bytes] = {}
        self._conn_complete: Optional[tuple[int, int]] = None  # (status, handle)
        self._disconnected: set[int] = set()
        self._att_rsp: Optional[bytes] = None
        self._rx_frag: dict[int, bytearray] = {}
        self.notifications: list[tuple[int, bytes]] = []
        self.acl_mtu = 27
        self.address: Optional[str] = None
        self.scanning = False
        self.scan_active = False
        # Fremdzugriff-Erkennung: Der User Channel sperrt BlueZ aus, aber NICHT
        # Raw-HCI-Sockets (z. B. dbus-ble-sensors). Deren Kommandos erreichen den
        # Controller; ihre Antworten sehen wir als unerwartete Command-Complete.
        self._sent: dict[int, int] = {}
        self.foreign_commands = 0
        self.last_foreign_opcode: Optional[int] = None
        self.last_foreign_at: Optional[float] = None
        self.foreign_times: list[float] = []
        self.scan_overrides = 0
        self.on_foreign_command: Optional[Callable[[int], None]] = None
        self.last_advertisement_at: Optional[float] = None
        self.att_mtu = DEFAULT_MTU
        self.last_acl_rx_at: Optional[float] = None
        self.disconnect_reasons: dict[int, int] = {}
        self.param_requests: list[tuple[int, int, int, int]] = []  # (min, max, Latenz, Timeout) je Anfrage
        self.applied_params: list[tuple[int, int, int, int]] = []
        self.fast_interval_max = 24  # 30 ms in 1,25-ms-Einheiten
        self.param_policy = "keep"   # keep | fast | accept (siehe _on_signal)
        # Intervall beim Verbindungsaufbau (1,25-ms-Einheiten). Default = bevorzugte Parameter
        # des Sensors (Charakteristik 2A04 PPCP: 100–200 ms, Feld 2026-12-03). Vorher 30–50 ms;
        # Vermutung H21: häufige Aufbaufehler 0x3E hängen damit zusammen.
        self.conn_interval_range = (80, 160)
        self.conn_interval: Optional[int] = None
        self.timeline: list[tuple[float, str]] = []  # Ablaufprotokoll zur Fehlersuche

    # ------------------------------------------------------------ low level
    def _send_cmd(self, opcode: int, params: bytes = b"") -> None:
        self._sent[opcode] = self._sent.get(opcode, 0) + 1
        self.t.write(struct.pack("<BHB", PKT_CMD, opcode, len(params)) + params)

    def note(self, text: str) -> None:
        self.timeline = (self.timeline + [(self.clock(), text)])[-60:]

    def _cmd_result(self, opcode: int, ret: bytes) -> None:
        if self._sent.get(opcode, 0) > 0:
            self._sent[opcode] -= 1
            self._cmd[opcode] = ret
            return
        self.foreign_commands += 1
        self.last_foreign_opcode = opcode
        self.last_foreign_at = self.clock()
        self.foreign_times = (self.foreign_times + [self.last_foreign_at])[-8:]
        self.note(f"fremdes HCI-Kommando 0x{opcode:04X}" + ("" if self.scanning else " (eigener Scan aus)"))
        log.debug("Antwort auf fremdes HCI-Kommando 0x%04X", opcode)
        if opcode in (OP_LE_SET_SCAN_ENABLE, OP_LE_SET_SCAN_PARAMS) and not self.scanning:
            # Fremder Prozess (dbus-ble-sensors) hat evtl. einen Scan eingeschaltet, während wir
            # verbunden sind oder bewusst nicht scannen. Scannen neben einer Verbindung stiehlt
            # Funkzeit -> Feldtest 2026-12-02: Verbindungsabriss (0x08). Sofort wieder aus.
            self.scan_overrides += 1
            self._send_cmd(OP_LE_SET_SCAN_ENABLE, bytes([0, 0]))
        if self.on_foreign_command:
            self.on_foreign_command(opcode)

    def drain_until_quiet(self, quiet_s: float = 6.0, max_s: float = 40.0) -> float:
        """Einschwingen, bis quiet_s lang kein fremdes HCI-Kommando mehr ankam (max. max_s).

        Hintergrund: Im User Channel verarbeitet der Kernel keine Antworten auf Raw-HCI-
        Kommandos anderer Prozesse; ihr Kommandozähler wird erst nach HCI_CMD_TIMEOUT
        (2 s, include/net/bluetooth/hci.h) zurückgesetzt. Fremde Kommandos tröpfeln deshalb
        im 2-s-Takt ein (Feldtest: 6 Stück über ~12 s). Liefert die gewartete Zeit."""
        start = self.clock()
        while True:
            now = self.clock()
            last = self.last_foreign_at if self.last_foreign_at is not None else start
            if now - last >= quiet_s or now - start >= max_s:
                return now - start
            self.pump(0.2)

    def foreign_period(self, tolerance: float = 0.15) -> Optional[float]:
        """Periode regelmäßiger Fremdkommandos, falls erkennbar.

        dbus-ble-sensors schickt alle 10 s 'LE Set Scan Enable' an jeden geöffneten Adapter
        (ble_scan_tick in ble-scan.c); Feld 2026-12-02: exakt 10,000 s laut dmesg."""
        t = self.foreign_times
        if len(t) < 4:
            return None
        gaps = [b - a for a, b in zip(t, t[1:])][-3:]
        mean = sum(gaps) / len(gaps)
        if mean < 2.5 or any(abs(g - mean) > tolerance * mean for g in gaps):
            return None  # zu kurz (Start-Tröpfeln im 2-s-Takt) oder unregelmäßig
        return mean

    def wait_for_foreign(self, max_wait: float) -> bool:
        """Bis zum nächsten Fremdkommando warten (Ereignisse werden weiterverarbeitet)."""
        n = self.foreign_commands
        end = self.clock() + max_wait
        while self.foreign_commands == n and self.clock() < end:
            self.pump(0.1)
        return self.foreign_commands != n

    def drain(self, seconds: float) -> None:
        """Eingehende Pakete eine Zeit lang verarbeiten/verwerfen (Einschwingen nach dem Öffnen)."""
        end = self.clock() + seconds
        while self.clock() < end:
            self.pump(min(0.2, end - self.clock()))

    def command(self, opcode: int, params: bytes = b"", timeout: float = 3.0, check: bool = True) -> bytes:
        """Sendet ein HCI-Kommando, liefert Rückgabeparameter (CC) bzw. Status-Byte (CS)."""
        self._cmd.pop(opcode, None)
        self._send_cmd(opcode, params)
        deadline = self.clock() + timeout
        while opcode not in self._cmd:
            if self.clock() >= deadline:
                raise HciError(f"Timeout bei HCI-Kommando 0x{opcode:04X}")
            self.pump(min(0.2, deadline - self.clock()))
        ret = self._cmd.pop(opcode)
        if check and ret and ret[0] != 0:
            raise HciError(f"HCI-Kommando 0x{opcode:04X} fehlgeschlagen", ret[0])
        return ret

    def pump(self, timeout: float) -> None:
        pkt = self.t.read(timeout)
        if not pkt:
            return
        kind, body = pkt[0], pkt[1:]
        if kind == PKT_EVT:
            self._on_event(body)
        elif kind == PKT_ACL:
            self._on_acl(body)

    def _on_event(self, b: bytes) -> None:
        if len(b) < 2:
            return
        code, plen = b[0], b[1]
        p = b[2:2 + plen]
        if code == EVT_CMD_COMPLETE and len(p) >= 3:
            opcode = struct.unpack_from("<H", p, 1)[0]
            if opcode:  # 0x0000 = reine Flusskontroll-Meldung
                self._cmd_result(opcode, bytes(p[3:]))
        elif code == EVT_CMD_STATUS and len(p) >= 4:
            opcode = struct.unpack_from("<H", p, 2)[0]
            if opcode:
                self._cmd_result(opcode, bytes(p[0:1]))
        elif code == EVT_DISCONN_COMPLETE and len(p) >= 4:
            handle = struct.unpack_from("<H", p, 1)[0] & 0x0FFF
            self._disconnected.add(handle)
            self.disconnect_reasons[handle] = p[3]
            self.note(f"Verbindung getrennt, Grund 0x{p[3]:02X} ({DISCONNECT_REASONS.get(p[3], '?')})")
            log.debug("Verbindung 0x%03X getrennt, Grund 0x%02X", handle, p[3])
        elif code == EVT_LE_META and p:
            sub = p[0]
            if sub == LE_CONN_COMPLETE and len(p) >= 4:
                self._conn_complete = (p[1], struct.unpack_from("<H", p, 2)[0] & 0x0FFF)
                if len(p) >= 18:
                    self.conn_interval = struct.unpack_from("<H", p, 12)[0]
                if p[1] == 0:
                    self.note("Verbindung aufgebaut"
                              + (f", Intervall {self.conn_interval * 1.25:.1f} ms" if self.conn_interval else ""))
                else:
                    self.note(f"Verbindungsaufbau beendet ohne Verbindung (Status 0x{p[1]:02X})")
            elif sub == 0x03 and len(p) >= 10:  # LE Connection Update Complete
                self.conn_interval = struct.unpack_from("<H", p, 4)[0]
                self.note(f"Intervallwechsel abgeschlossen: Status 0x{p[1]:02X}, "
                          f"{self.conn_interval * 1.25:.1f} ms")
            elif sub == LE_ADV_REPORT:
                self._on_adv_report(p[1:])

    def _on_adv_report(self, p: bytes) -> None:
        # Sequentielles Layout je Bericht (wie BlueZ' le_advertising_info);
        # Controller liefern in der Praxis 1 Bericht pro Event.
        if not p:
            return
        n, i = p[0], 1
        for _ in range(n):
            if i + 9 > len(p):
                return
            evt_type, atype = p[i], p[i + 1]
            addr = bytes_to_addr(p[i + 2:i + 8])
            dlen = p[i + 8]
            data = bytes(p[i + 9:i + 9 + dlen])
            rssi_i = i + 9 + dlen
            if rssi_i >= len(p):
                return
            rssi = struct.unpack_from("<b", p, rssi_i)[0]
            i = rssi_i + 1
            self.last_advertisement_at = self.clock()
            if self.on_advertisement:
                self.on_advertisement(parse_ad(Advertisement(addr, atype, evt_type, rssi, data)))

    def _on_acl(self, b: bytes) -> None:
        if len(b) < 4:
            return
        hf, dlen = struct.unpack_from("<HH", b)
        handle, pb = hf & 0x0FFF, (hf >> 12) & 0x3
        self.last_acl_rx_at = self.clock()
        data = b[4:4 + dlen]
        if pb == 0x01:  # Fortsetzung
            buf = self._rx_frag.get(handle)
            if buf is None:
                return
            buf += data
        else:
            buf = self._rx_frag[handle] = bytearray(data)
        if len(buf) < 4:
            return
        l2len, cid = struct.unpack_from("<HH", buf)
        if len(buf) < 4 + l2len:
            return
        payload = bytes(buf[4:4 + l2len])
        del self._rx_frag[handle]
        if cid == CID_ATT:
            self._on_att(handle, payload)
        elif cid == CID_SIGNAL:
            self._on_signal(handle, payload)
        elif cid == CID_SMP:
            self._on_smp(handle, payload)

    def _send_l2cap(self, handle: int, cid: int, payload: bytes) -> None:
        frame = struct.pack("<HH", len(payload), cid) + payload
        first = True
        for off in range(0, len(frame), self.acl_mtu):
            chunk = frame[off:off + self.acl_mtu]
            pb = 0x00 if first else 0x01  # 00 = erstes, nicht automatisch spülbares Fragment
            self.t.write(struct.pack("<BHH", PKT_ACL, handle | (pb << 12), len(chunk)) + chunk)
            first = False

    def _on_att(self, handle: int, pdu: bytes) -> None:
        if not pdu:
            return
        op = pdu[0]
        if op in ATT_RESPONSES:
            self._att_rsp = pdu
        elif op == ATT_MTU_REQ and len(pdu) >= 3:
            client_mtu = struct.unpack_from("<H", pdu, 1)[0]
            self._send_l2cap(handle, CID_ATT, struct.pack("<BH", ATT_MTU_RSP, PREFERRED_MTU))
            self.att_mtu = max(DEFAULT_MTU, min(client_mtu, PREFERRED_MTU))
        elif op in ATT_PEER_REQUESTS:
            # Wir sind kein GATT-Server: jede Anfrage des Sensors sauber ablehnen
            self._send_l2cap(handle, CID_ATT, struct.pack("<BBHB", ATT_ERROR_RSP, op, 0, ATT_ERR_REQ_NOT_SUPPORTED))
        elif op == ATT_NOTIFY and len(pdu) >= 3:
            self.notifications.append((struct.unpack_from("<H", pdu, 1)[0], pdu[3:]))
        elif op == ATT_INDICATE and len(pdu) >= 3:
            self.notifications.append((struct.unpack_from("<H", pdu, 1)[0], pdu[3:]))
            self._send_l2cap(handle, CID_ATT, bytes([ATT_CONFIRM]))

    def _on_signal(self, handle: int, pdu: bytes) -> None:
        if len(pdu) < 4:
            return
        code, ident = pdu[0], pdu[1]
        if code == 0x12 and len(pdu) >= 12:  # Connection Parameter Update Request
            imin, imax, lat, to = struct.unpack_from("<HHHH", pdu, 4)
            self.param_requests.append((imin, imax, lat, to))
            self.note(f"Sensor wünscht Intervall {imin * 1.25:.1f}–{imax * 1.25:.1f} ms, Timeout {to * 10} ms")
            policy = self.param_policy
            if policy == "keep" and self.conn_interval and imin <= self.conn_interval <= imax:
                # Aktuelles Intervall erfüllt den Wunsch bereits -> KEIN Intervallwechsel.
                # Ein Wechsel (LL Connection Update mit "Instant") ist ein heikler Moment;
                # Feld 2026-12-02: Funkabrisse traten erst nach Umstellung auf "fast" auf.
                # Ablehnen ist spezifikationskonform (Result 0x0001), die Anforderung des
                # Sensors (Intervall im Bereich) ist trotzdem erfüllt.
                self._send_l2cap(handle, CID_SIGNAL, struct.pack("<BBHH", 0x13, ident, 2, 0x0001))
                self.note(f"Intervall {self.conn_interval * 1.25:.1f} ms liegt im Bereich -> kein Wechsel")
                return
            self._send_l2cap(handle, CID_SIGNAL, struct.pack("<BBHH", 0x13, ident, 2, 0x0000))
            if policy == "accept":
                new_min, new_max = imin, imax
            else:  # "fast" (bzw. "keep", wenn das aktuelle Intervall nicht passt)
                # Schnelles Ende des erlaubten Bereichs: Sensor bot 15–1000 ms an, bei "accept"
                # wählte der Controller ~1 s -> ~2 s pro ATT-Zugriff (Feld 2026-12-02).
                new_min, new_max = fast_interval(imin, imax, self.fast_interval_max)
            self.applied_params.append((new_min, new_max, lat, to))
            self.note(f"Intervallwechsel auf {new_min * 1.25:.1f}–{new_max * 1.25:.1f} ms angestoßen")
            self._send_cmd(OP_LE_CONN_UPDATE, struct.pack("<HHHHHHH", handle, new_min, new_max, lat, to, 0, 0))
        elif code not in (0x01, 0x13):
            self._send_l2cap(handle, CID_SIGNAL, struct.pack("<BBHH", 0x01, ident, 2, 0x0000))  # Command Reject

    def _on_smp(self, handle: int, pdu: bytes) -> None:
        if pdu and pdu[0] in (0x01, 0x0B):  # Pairing Request / Security Request
            log.warning("Sensor verlangt Pairing – vom Mini-Stack nicht unterstützt")
            self._send_l2cap(handle, CID_SMP, bytes([0x05, 0x05]))  # Pairing Failed: Pairing Not Supported

    # ------------------------------------------------------------ controller
    def init(self) -> None:
        self._sent.clear()
        self.command(OP_RESET, timeout=5)
        self.command(OP_SET_EVENT_MASK, struct.pack("<Q", 0x20001FFFFFFFFFFF))
        self.command(OP_LE_SET_EVENT_MASK, struct.pack("<Q", 0x1F))
        ret = self.command(OP_LE_READ_BUFFER_SIZE)
        le_len = struct.unpack_from("<H", ret, 1)[0] if len(ret) >= 3 else 0
        if le_len == 0:
            ret = self.command(OP_READ_BUFFER_SIZE)
            le_len = struct.unpack_from("<H", ret, 1)[0] if len(ret) >= 3 else 27
        self.acl_mtu = max(27, le_len)
        ret = self.command(OP_READ_BD_ADDR)
        self.address = bytes_to_addr(ret[1:7]) if len(ret) >= 7 else None

    def start_scan(self, interval_ms: float = 100.0, window_ms: float = 30.0, active: bool = False,
                   force: bool = False) -> None:
        self.note(f"Scan an ({'aktiv' if active else 'passiv'}{', erzwungen' if force else ''})")
        """force=True setzt den Scan neu, auch wenn wir ihn für aktiv halten
        (ein Fremdzugriff kann ihn umkonfiguriert oder abgeschaltet haben)."""
        if self.scanning and not force and active == self.scan_active:
            return
        if force or self.scanning:  # auch beim Wechsel passiv <-> aktiv erst ausschalten
            self.command(OP_LE_SET_SCAN_ENABLE, bytes([0, 0]), check=False)  # 0x0C "disallowed" ist ok
        iv, win = int(interval_ms / 0.625), int(window_ms / 0.625)
        self.command(OP_LE_SET_SCAN_PARAMS, struct.pack("<BHHBB", 1 if active else 0, iv, win, 0, 0))
        self.command(OP_LE_SET_SCAN_ENABLE, bytes([1, 0]))
        self.scanning = True
        self.scan_active = active
        self.last_advertisement_at = self.clock()

    def stop_scan(self, force: bool = False) -> None:
        if not self.scanning and not force:
            return
        self.note("Scan aus")
        self.command(OP_LE_SET_SCAN_ENABLE, bytes([0, 0]), check=False)
        self.scanning = False

    def connect(self, address: str, address_type: int, timeout: float = 10.0) -> int:
        self._conn_complete = None
        self.conn_interval = None
        self.note(f"Verbindungsaufbau zu {address} startet")
        imin, imax = self.conn_interval_range
        params = struct.pack(
            "<HHBB6sBHHHHHH",
            0x0060, 0x0030,          # Scan-Intervall/-Fenster beim Verbinden (60/30 ms)
            0, address_type, addr_to_bytes(address),
            0,                        # eigene Adresse: öffentlich
            imin, imax,               # Verbindungsintervall (Default 100–200 ms = PPCP des Sensors)
            0, 0x01F4,                # Latenz 0, Supervision-Timeout 5 s
            0, 0,
        )
        self.command(OP_LE_CREATE_CONN, params)
        deadline = self.clock() + timeout
        while self._conn_complete is None:
            if self.clock() >= deadline:
                self.command(OP_LE_CREATE_CONN_CANCEL, check=False)
                end = self.clock() + 2
                while self._conn_complete is None and self.clock() < end:
                    self.pump(0.2)
                raise HciError(f"Verbindungsaufbau zu {address} nach {timeout:.0f}s abgebrochen")
            self.pump(0.2)
        status, handle = self._conn_complete
        if status != 0:
            raise HciError(f"Verbindung zu {address} fehlgeschlagen", status)
        self._disconnected.discard(handle)
        self.att_mtu = DEFAULT_MTU
        self.param_requests = []
        self.applied_params = []
        return handle

    def disconnect(self, handle: int, timeout: float = 3.0) -> None:
        if handle in self._disconnected:
            return
        try:
            self.command(OP_DISCONNECT, struct.pack("<HB", handle, 0x13), check=False)
        except HciError:
            return
        deadline = self.clock() + timeout
        while handle not in self._disconnected and self.clock() < deadline:
            self.pump(0.2)

    def wait(self, seconds: float) -> None:
        """Warten, dabei Ereignisse weiterverarbeiten (z. B. Sensor-Anfragen beantworten)."""
        end = self.clock() + seconds
        while self.clock() < end:
            self.pump(min(0.2, end - self.clock()))

    # ------------------------------------------------------------------ ATT
    def _att(self, handle: int, pdu: bytes, timeout: float = 15.0) -> bytes:
        self._att_rsp = None
        self.note(f"ATT-Anfrage 0x{pdu[0]:02X}")
        self._send_l2cap(handle, CID_ATT, pdu)
        deadline = self.clock() + timeout
        while self._att_rsp is None:
            if handle in self._disconnected:
                reason = self.disconnect_reasons.get(handle)
                raise Disconnected(f"Verbindung getrennt (Grund {DISCONNECT_REASONS.get(reason, '?')}"
                                   f"{'' if reason is None else f', 0x{reason:02X}'})", reason)
            if self.clock() >= deadline:
                since = ("nie" if self.last_acl_rx_at is None
                         else f"vor {self.clock() - self.last_acl_rx_at:.1f}s")
                raise AttError(f"ATT-Timeout (Opcode 0x{pdu[0]:02X}); letzte Daten vom Sensor {since}, "
                               "Verbindung aus Sicht des Controllers noch offen")
            self.pump(min(0.2, deadline - self.clock()))
        rsp = self._att_rsp
        self.note(f"ATT-Antwort 0x{rsp[0]:02X}")
        if rsp[0] == ATT_ERROR_RSP and len(rsp) >= 5:
            raise AttError(f"ATT-Fehler auf 0x{rsp[1]:02X} @0x{struct.unpack_from('<H', rsp, 2)[0]:04X}", rsp[4])
        return rsp

    def discover_characteristics(self, handle: int) -> dict[str, int]:
        """UUID -> Value-Handle, per Read By Type (0x2803) über den ganzen Bereich."""
        found: dict[str, int] = {}
        start = 0x0001
        while start <= 0xFFFF:
            try:
                rsp = self._att(handle, struct.pack("<BHHH", ATT_READ_BY_TYPE_REQ, start, 0xFFFF,
                                                    GATT_CHARACTERISTIC_DECL))
            except AttError as exc:
                if exc.status == ATT_ERR_ATTR_NOT_FOUND:
                    break
                raise
            if rsp[0] != ATT_READ_BY_TYPE_RSP or len(rsp) < 2:
                break
            rec_len, last = rsp[1], start
            for off in range(2, len(rsp) - rec_len + 1, rec_len):
                rec = rsp[off:off + rec_len]
                decl_handle, _props, value_handle = struct.unpack_from("<HBH", rec)
                found[uuid_from_le(rec[5:])] = value_handle
                last = decl_handle
            if last < start:
                break
            start = last + 1
        return found

    def exchange_mtu(self, handle: int, mtu: int = PREFERRED_MTU) -> int:
        """Größere ATT-Pakete aushandeln (weniger Runden bei der Discovery).
        Fehler sind unkritisch: dann bleibt es bei 23 Byte."""
        try:
            rsp = self._att(handle, struct.pack("<BH", ATT_MTU_REQ, mtu), timeout=5.0)
            if rsp[0] == ATT_MTU_RSP and len(rsp) >= 3:
                self.att_mtu = max(DEFAULT_MTU, min(mtu, struct.unpack_from("<H", rsp, 1)[0]))
        except AttError as exc:
            log.debug("MTU-Austausch abgelehnt: %s", exc)
        return self.att_mtu

    def read(self, handle: int, attr: int) -> bytes:
        rsp = self._att(handle, struct.pack("<BH", ATT_READ_REQ, attr))
        value = bytearray(rsp[1:])
        while len(rsp) - 1 == self.att_mtu - 1:  # evtl. länger -> Read Blob
            try:
                rsp = self._att(handle, struct.pack("<BHH", ATT_READ_BLOB_REQ, attr, len(value)))
            except AttError:
                break
            value += rsp[1:]
        return bytes(value)

    def write_without_response(self, handle: int, attr: int, value: bytes) -> None:
        self._send_l2cap(handle, CID_ATT, struct.pack("<BH", ATT_WRITE_CMD, attr) + value)
