"""Simulierter HCI-Controller + LevelControl-Peripherie für Tests des Mini-Stacks.

Bildet das in docs/PROTOKOLL.md beschriebene Verhalten nach (Annahmen aus dem
Vorbild); ersetzt KEINEN Test an echter Hardware.
"""

from __future__ import annotations

import struct
from collections import deque

from truma_lc import protocol as p
from truma_lc.hci import stack as s

CONN_HANDLE = 0x0040


def _uuid_le(uuid: str) -> bytes:
    return bytes.fromhex(uuid.replace("-", ""))[::-1]


class FakeLevelControl:
    def __init__(self, address="C0:11:22:33:44:55", address_type=1, password=b"\x10\x20\x30\x40\x50",
                 plaintext=bytes([73, 81, 0, 95, 0xFD, 0, 0x80, 0]), connectable=True,
                 peer_sends_mtu_and_param_update=True, fail_connect=False, extra_chars=0, silent=False, server_mtu=247, fragile=False):
        self.address, self.address_type = address, address_type
        self.password, self.plaintext = password, plaintext
        self.connectable = connectable
        self.peer_extra = peer_sends_mtu_and_param_update
        self.fail_connect = fail_connect
        self.silent = silent  # sendet nie Advertisements (Funkstille)
        # fragile: Scan während der Verbindung -> Funkabriss (wie im Feld 2026-12-02 vermutet)
        self.fragile = fragile
        self.server_mtu = server_mtu
        self.mtu = 23
        self.read_by_type_count = 0
        self.scan_enable_count = 0
        self.out: deque[bytes] = deque()
        self.scan_enabled = False
        self.connected = False
        self.trigger_writes: list[int] = []
        self.host_replies: list[bytes] = []  # L2CAP-Antworten des Hosts auf Sensor-Anfragen
        self.adv_emitted = 0
        # GATT-Tabelle: (Decl-Handle, Value-Handle, UUID, Props)
        chars = [(0x0002, 0x0003, "00002a00-0000-1000-8000-00805f9b34fb", 0x02)]
        h = 0x0100  # Zusatz-Charakteristiken hinter den LevelControl-Handles, ohne Überlappung
        for _ in range(extra_chars):
            chars.append((h, h + 1, f"0000{0x2a20 + h:04x}-0000-1000-8000-00805f9b34fb", 0x02))
            h += 2
        chars += [
            (0x0021, 0x0022, p.UUID_MEASUREMENT, 0x1A),
            (0x0024, 0x0025, p.UUID_TRIGGER, 0x04),
            (0x0027, 0x0028, p.UUID_PASSWORD, 0x02),
        ]
        self.chars = sorted(chars, key=lambda c: c[0])  # GATT-Server liefern aufsteigend
        self.values = {0x0003: b"T\x07Alugas 11kg", 0x0028: password}

    # ---------------------------------------------------------- Transport-API
    def write(self, data: bytes) -> None:
        kind = data[0]
        if kind == s.PKT_CMD:
            opcode, _plen = struct.unpack_from("<HB", data, 1)
            self._on_cmd(opcode, data[4:])
        elif kind == s.PKT_ACL:
            hf, dlen = struct.unpack_from("<HH", data, 1)
            l2 = data[5:5 + dlen]
            _ln, cid = struct.unpack_from("<HH", l2)
            self._on_l2cap(cid, l2[4:])

    def read(self, timeout: float):
        if not self.out and self.scan_enabled and not self.connected and not self.silent:
            self._emit_adv()
        return self.out.popleft() if self.out else None

    def close(self) -> None:
        pass

    # --------------------------------------------------------------- Helfer
    def _evt(self, code: int, params: bytes) -> None:
        self.out.append(bytes([s.PKT_EVT, code, len(params)]) + params)

    def _cc(self, opcode: int, ret: bytes = b"\x00") -> None:
        self._evt(s.EVT_CMD_COMPLETE, struct.pack("<BH", 1, opcode) + ret)

    def _cs(self, opcode: int, status: int = 0) -> None:
        self._evt(s.EVT_CMD_STATUS, struct.pack("<BBH", status, 1, opcode))

    def _acl(self, cid: int, payload: bytes) -> None:
        l2 = struct.pack("<HH", len(payload), cid) + payload
        self.out.append(struct.pack("<BHH", s.PKT_ACL, CONN_HANDLE | (0x2 << 12), len(l2)) + l2)

    def _emit_adv(self) -> None:
        ad = (bytes([3, 0x03]) + struct.pack("<H", p.ADV_SERVICE_UUID_16)
              + bytes([13, 0x09]) + b"T\x07Alugas 11kg"[:12])
        evt_type = 0x00 if self.connectable else 0x03
        rep = (bytes([s.LE_ADV_REPORT, 1, evt_type, self.address_type]) + s.addr_to_bytes(self.address)
               + bytes([len(ad)]) + ad + struct.pack("<b", -67))
        self._evt(s.EVT_LE_META, rep)
        self.adv_emitted += 1

    def relocate_handles(self, offset: int = 0x10) -> None:
        """Simuliert ein Firmware-Update: alle LevelControl-Handles verschieben sich."""
        moved = []
        for decl, val, uuid, props in self.chars:
            if uuid.startswith("22bfa6"):
                decl, val = decl + offset, val + offset
            moved.append((decl, val, uuid, props))
        self.chars = sorted(moved, key=lambda c: c[0])
        self.values = {(h + offset if h == 0x0028 else h): v for h, v in self.values.items()}
        self.h_meas, self.h_trig = 0x0022 + offset, 0x0025 + offset

    def foreign_scan_enable(self) -> None:
        """Simuliert dbus-ble-sensors: Raw-HCI 'LE Set Scan Enable = 1' auf unserem Dongle."""
        self.scan_enabled = True
        self._cc(s.OP_LE_SET_SCAN_ENABLE)

    def foreign_scan_disable(self) -> None:
        """Simuliert dbus-ble-sensors: Raw-HCI 'LE Set Scan Enable = 0' auf unserem Dongle.
        Der Kernel liefert die Antwort auch an unseren User-Channel-Socket aus."""
        self.scan_enabled = False
        self._cc(s.OP_LE_SET_SCAN_ENABLE)

    # ------------------------------------------------------------- Controller
    def _on_cmd(self, op: int, prm: bytes) -> None:
        if op == s.OP_LE_READ_BUFFER_SIZE:
            self._cc(op, struct.pack("<BHB", 0, 27, 3))
        elif op == s.OP_READ_BD_ADDR:
            self._cc(op, b"\x00" + s.addr_to_bytes("00:1A:7D:DA:71:13"))
        elif op == s.OP_LE_SET_SCAN_PARAMS:
            self.scan_type_active = bool(prm[0])
            self._cc(op)
        elif op == s.OP_LE_SET_SCAN_ENABLE:
            self.scan_enabled = bool(prm[0])
            self.scan_enable_count += bool(prm[0])
            self._cc(op)
        elif op == s.OP_LE_CREATE_CONN:
            self._cs(op)
            peer = s.bytes_to_addr(prm[6:12])
            if self.fail_connect or peer != self.address or prm[5] != self.address_type:
                return  # kein Connection Complete -> Host bricht ab
            self.connected = True
            self._evt(s.EVT_LE_META, struct.pack("<BBHBB6sHHHB", s.LE_CONN_COMPLETE, 0, CONN_HANDLE, 0,
                                                 self.address_type, s.addr_to_bytes(self.address), 0x18, 0, 0x1F4, 0))
            if self.peer_extra:
                self._acl(s.CID_ATT, struct.pack("<BH", s.ATT_MTU_REQ, 247))
                # wie im Feld beobachtet: 15–1000 ms, Timeout 10 s
                self._acl(s.CID_SIGNAL, struct.pack("<BBHHHHH", 0x12, 7, 8, 12, 800, 0, 1000))
                self._acl(s.CID_ATT, struct.pack("<BHHH", 0x10, 1, 0xFFFF, 0x2800))  # Peer fragt unsere Dienste ab
        elif op == s.OP_LE_CREATE_CONN_CANCEL:
            self._cc(op)
            self._evt(s.EVT_LE_META, struct.pack("<BBHBB6sHHHB", s.LE_CONN_COMPLETE, 0x02, 0, 0, 0, b"\0" * 6, 0, 0, 0, 0))
        elif op == s.OP_DISCONNECT:
            self._cs(op)
            self.connected = False
            self._evt(s.EVT_DISCONN_COMPLETE, struct.pack("<BHB", 0, CONN_HANDLE, 0x16))
        elif op == s.OP_LE_CONN_UPDATE:
            self.conn_update = struct.unpack_from("<HHHHH", prm)
            self._cs(op)
        else:
            self._cc(op)

    # ---------------------------------------------------------------- GATT
    def _on_l2cap(self, cid: int, pdu: bytes) -> None:
        if self.fragile and self.connected and self.scan_enabled:
            self.connected = False
            self._evt(s.EVT_DISCONN_COMPLETE, struct.pack("<BHB", 0, CONN_HANDLE, 0x08))
            return
        if cid in (s.CID_SIGNAL, s.CID_SMP) or (cid == s.CID_ATT and pdu[0] in (s.ATT_MTU_RSP, s.ATT_ERROR_RSP)):
            self.host_replies.append(bytes([cid]) + pdu)
            return
        op = pdu[0]
        if op == s.ATT_MTU_REQ:
            self.mtu_requests = getattr(self, "mtu_requests", 0) + 1
            client = struct.unpack_from("<H", pdu, 1)[0]
            if self.server_mtu is None:  # Gerät ohne MTU-Austausch
                self._acl(s.CID_ATT, struct.pack("<BBHB", s.ATT_ERROR_RSP, op, 0, s.ATT_ERR_REQ_NOT_SUPPORTED))
                return
            self.mtu = max(23, min(client, self.server_mtu))
            self._acl(s.CID_ATT, struct.pack("<BH", s.ATT_MTU_RSP, self.server_mtu))
            return
        if op == s.ATT_READ_BY_TYPE_REQ:
            self.read_by_type_count += 1
            start, end, typ = struct.unpack_from("<HHH", pdu, 1)
            recs = [c for c in self.chars if start <= c[0] <= end] if typ == s.GATT_CHARACTERISTIC_DECL else []
            if not recs:
                self._acl(s.CID_ATT, struct.pack("<BBHB", s.ATT_ERROR_RSP, op, start, s.ATT_ERR_ATTR_NOT_FOUND))
                return
            # Spezifikation: alle Einträge einer Antwort haben dieselbe Länge;
            # die Antwort endet beim ersten Eintrag mit anderer UUID-Länge.
            uuid_len = len(_short(recs[0][2]))
            rec_len = 5 + uuid_len
            body = b""
            for decl, val, uuid, props in recs:
                if len(_short(uuid)) != uuid_len or 2 + len(body) + rec_len > self.mtu:
                    break
                body += struct.pack("<HBH", decl, props, val) + _short(uuid)
            self._acl(s.CID_ATT, bytes([s.ATT_READ_BY_TYPE_RSP, rec_len]) + body)
        elif op == s.ATT_READ_REQ:
            (h,) = struct.unpack_from("<H", pdu, 1)
            if h == getattr(self, "h_meas", 0x0022):
                value = p.rc4(p.derive_key(self.password), self.plaintext)
            else:
                value = self.values.get(h)
            if value is None:
                self._acl(s.CID_ATT, struct.pack("<BBHB", s.ATT_ERROR_RSP, op, h, 0x01))
            else:
                self._acl(s.CID_ATT, bytes([s.ATT_READ_RSP]) + value[:self.mtu - 1])
        elif op == s.ATT_WRITE_CMD:
            (h,) = struct.unpack_from("<H", pdu, 1)
            if h == getattr(self, "h_trig", 0x0025):
                self.trigger_writes.append(pdu[3])


def _short(uuid: str) -> bytes:
    if uuid.endswith(s.BT_BASE_UUID_SUFFIX) and uuid.startswith("0000"):
        return struct.pack("<H", int(uuid[4:8], 16))
    return _uuid_le(uuid)
