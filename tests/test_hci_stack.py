import random
import struct

import pytest

from truma_lc import protocol as p
from truma_lc.etiquette import DeviceSchedule, EtiquetteConfig
from truma_lc.hci import stack as s
from truma_lc.hci.worker import HciWorker, Target, WorkerConfig

from fake_controller import FakeLevelControl


class Clock:
    """Simulierte Zeit: jeder Lesezugriff ohne Daten 'verbraucht' das Timeout."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TimedTransport:
    def __init__(self, inner, clock):
        self.inner, self.clock = inner, clock

    def write(self, data):
        self.inner.write(data)

    def read(self, timeout):
        pkt = self.inner.read(timeout)
        self.clock.t += 0.01 if pkt else timeout
        return pkt

    def close(self):
        pass


def make(**kw):
    clock = Clock()
    fake = FakeLevelControl(**kw)
    central = s.Central(TimedTransport(fake, clock), clock)
    return fake, central, clock


def test_uuid_and_addr_helpers():
    assert s.addr_to_bytes("AA:BB:CC:DD:EE:FF") == bytes([0xFF, 0xEE, 0xDD, 0xCC, 0xBB, 0xAA])
    assert s.bytes_to_addr(bytes([0xFF, 0xEE, 0xDD, 0xCC, 0xBB, 0xAA])) == "AA:BB:CC:DD:EE:FF"
    raw = bytes.fromhex(p.UUID_SERVICE.replace("-", ""))[::-1]
    assert s.uuid_from_le(raw) == p.UUID_SERVICE
    assert s.uuid_from_le(b"\x00\x0a") == p.ADV_SERVICE_UUID


def test_init_and_scan_parses_advertisement():
    fake, c, _ = make()
    c.init()
    assert c.address == "00:1A:7D:DA:71:13" and c.acl_mtu == 27
    seen = []
    c.on_advertisement = seen.append
    c.start_scan()
    c.pump(0.1)
    adv = seen[0]
    assert adv.address == "C0:11:22:33:44:55" and adv.address_type == 1 and adv.rssi == -67
    assert p.looks_like_levelcontrol(adv.uuids)
    assert p.friendly_name(adv.name) == "Alugas 11k"


def test_full_gatt_session_and_peer_requests_answered():
    fake, c, _ = make(extra_chars=6)  # mehrere Read-By-Type-Runden erzwingen
    c.init()
    h = c.connect(fake.address, fake.address_type)
    chars = c.discover_characteristics(h)
    assert {p.UUID_PASSWORD, p.UUID_MEASUREMENT, p.UUID_TRIGGER} <= set(chars)
    pw = c.read(h, chars[p.UUID_PASSWORD])
    reading = p.decode_measurement(pw, c.read(h, chars[p.UUID_MEASUREMENT]))
    assert (reading.percent, reading.kg, reading.temperature_c) == (73, 8.1, -3)
    c.disconnect(h)
    assert not fake.connected
    replies = fake.host_replies
    assert any(r[0] == s.CID_ATT and r[1] == s.ATT_MTU_RSP for r in replies)                    # MTU beantwortet
    assert any(r[0] == s.CID_ATT and r[1] == s.ATT_ERROR_RSP and r[2] == 0x10 for r in replies)  # Server-Anfrage abgelehnt
    assert any(r[0] == s.CID_SIGNAL and r[1] == 0x13 for r in replies)                          # Param-Update akzeptiert


def test_connect_timeout_cancels():
    fake, c, _ = make(fail_connect=True)
    c.init()
    with pytest.raises(s.HciError):
        c.connect(fake.address, fake.address_type, timeout=2)


def _worker(fake_kw=None, password_cache=None, **etq):
    clock = Clock()
    fake = FakeLevelControl(**(fake_kw or {}))
    central = s.Central(TimedTransport(fake, clock), clock)
    central.init()
    sched = DeviceSchedule(EtiquetteConfig(jitter=0.0, **etq), clock=clock, rng=random.Random(0))
    results, failures, saved = [], [], {}
    if password_cache:
        saved[fake.address] = password_cache
    w = HciWorker(lambda: None, [Target(fake.address, sched)], WorkerConfig(measure_wait_s=1.0),
                  get_password=saved.get,
                  on_reading=lambda a, r, rssi, pw: (results.append((a, r, rssi)), saved.__setitem__(a, pw)),
                  on_failure=lambda a, e: failures.append((a, e)), clock=clock)
    return w, central, fake, sched, results, failures, saved


def test_worker_measures_after_advertisement_with_trigger():
    w, c, fake, sched, results, failures, saved = _worker()
    w.run_once(c, max_seconds=30)
    assert not failures
    addr, r, rssi = results[0]
    assert r.percent == 73 and rssi == -67
    assert fake.trigger_writes == [p.TRIGGER_INIT, p.TRIGGER_MEASURE]
    assert saved[addr] == fake.password
    assert c.scanning and len(results) == 1  # Intervall verhindert zweite Messung


def test_worker_never_connects_to_non_connectable():
    w, c, fake, sched, results, failures, _ = _worker(fake_kw={"connectable": False})
    w.run_once(c, max_seconds=30)
    assert not results and not failures and fake.adv_emitted > 0


def test_worker_recovers_from_stale_cached_password():
    w, c, fake, *_rest = _worker(password_cache=b"\x99\x98\x97\x96\x95")
    results, failures, saved = _rest[1], _rest[2], _rest[3]
    w.run_once(c, max_seconds=30)
    assert not failures and results[0][1].percent == 73
    assert saved[fake.address] == fake.password


def test_worker_backoff_on_failure():
    w, c, fake, sched, results, failures, _ = _worker(fake_kw={"fail_connect": True},
                                                      backoff_initial_s=600, max_attempts_per_hour=10)
    w.cfg.connect_timeout_s = 2
    w.run_once(c, max_seconds=120)
    assert len(failures) == 1 and not results  # danach 600 s Backoff
    assert sched.failures == 1


def test_foreign_command_detected_and_scan_reasserted():
    w, c, fake, sched, results, failures, _ = _worker(fake_kw={"connectable": False})
    w.run_once(c, max_seconds=5)
    assert fake.scan_enabled and c.foreign_commands == 0
    fake.foreign_scan_disable()
    w.run_once(c, max_seconds=5)
    assert c.foreign_commands == 1 and c.last_foreign_opcode == s.OP_LE_SET_SCAN_ENABLE
    assert fake.scan_enabled, "Scan muss nach Fremdzugriff wieder aktiv sein"
    assert w.scan_restarts == 1


def test_own_commands_are_not_foreign():
    fake, c, _ = make()
    c.init()
    c.start_scan()
    c.stop_scan(force=True)
    c.start_scan(force=True)
    assert c.foreign_commands == 0


def test_scan_watchdog_on_radio_silence():
    w, c, fake, *_ = _worker(fake_kw={"silent": True})
    w.cfg.scan_watchdog_s = 60
    w.run_once(c, max_seconds=200)
    assert w.scan_restarts >= 2 and fake.scan_enable_count >= 3


def test_mtu_exchange_reduces_discovery_rounds():
    fake, c, _ = make(extra_chars=20)
    c.init()
    h = c.connect(fake.address, fake.address_type)
    assert c.exchange_mtu(h) == 247
    chars = c.discover_characteristics(h)
    assert p.UUID_MEASUREMENT in chars
    rounds_big = fake.read_by_type_count

    fake2, c2, _ = make(extra_chars=20, server_mtu=None,  # Gerät ohne MTU-Austausch
                        peer_sends_mtu_and_param_update=False)
    c2.init()
    h2 = c2.connect(fake2.address, fake2.address_type)
    assert c2.exchange_mtu(h2) == 23
    c2.discover_characteristics(h2)
    assert rounds_big < fake2.read_by_type_count


def test_handle_cache_skips_discovery_and_survives_firmware_change():
    w, c, fake, sched, results, failures, saved = _worker(max_attempts_per_hour=100)
    w.run_once(c, max_seconds=30)
    assert len(results) == 1 and "discovery" in w.last_timings
    first_rounds = fake.read_by_type_count

    c.clock.t += 61
    assert sched.request_now()
    w.run_once(c, max_seconds=30)
    assert len(results) == 2 and "discovery" not in w.last_timings
    assert fake.read_by_type_count == first_rounds  # keine neue Discovery

    fake.relocate_handles()
    c.clock.t += 61
    assert sched.request_now()
    w.run_once(c, max_seconds=30)
    assert not failures and len(results) == 3 and results[-1][1].percent == 73
    assert fake.read_by_type_count > first_rounds  # Cache verworfen, neu entdeckt


@pytest.mark.parametrize("req,expected", [
    ((12, 800), (12, 24)),    # Feld: 15–1000 ms -> 15–30 ms
    ((40, 80), (40, 40)),     # Peer verlangt mind. 50 ms -> genau 50 ms
    ((6, 12), (6, 12)),       # Peer schon schnell -> unverändert
    ((2, 3), (6, 6)),         # unter Spezifikationsminimum -> 7,5 ms
])
def test_fast_interval(req, expected):
    assert s.fast_interval(*req) == expected


def test_param_update_uses_fast_end_of_range():
    fake, c, _ = make()
    c.init()
    c.param_policy = "fast"
    h = c.connect(fake.address, fake.address_type)
    c.wait(0.5)
    assert c.param_requests == [(12, 800, 0, 1000)]
    _h, imin, imax, lat, to = fake.conn_update
    assert (imin, imax, lat, to) == (12, 24, 0, 1000)


def test_energy_saving_second_measurement_no_trigger_no_mtu_no_discovery():
    w, c, fake, sched, results, failures, saved = _worker(max_attempts_per_hour=100)
    w.run_once(c, max_seconds=30)
    assert fake.trigger_writes == [p.TRIGGER_INIT, p.TRIGGER_MEASURE] and w.last_triggered
    mtu_first, rbt_first = fake.mtu_requests, fake.read_by_type_count

    c.clock.t += sched.next_allowed - c.clock.t + 1   # regulär nächstes Intervall
    w.run_once(c, max_seconds=30)
    assert len(results) == 2 and not failures
    assert not w.last_triggered and fake.trigger_writes == [p.TRIGGER_INIT, p.TRIGGER_MEASURE]
    assert fake.mtu_requests == mtu_first and fake.read_by_type_count == rbt_first
    assert sched.current_interval == 2 * 1800          # Wert unverändert -> Pause verdoppelt


class TrickleTransport(TimedTransport):
    """Fremde HCI-Kommandos tröpfeln im 2-s-Takt ein (Kernel HCI_CMD_TIMEOUT)."""

    def __init__(self, inner, clock, times):
        super().__init__(inner, clock)
        self.times = sorted(times)

    def read(self, timeout):
        if self.times and self.clock.t >= self.times[0]:
            self.times.pop(0)
            self.inner.foreign_scan_enable()
        return super().read(timeout)


def test_drain_until_quiet_waits_for_trickle():
    clock = Clock()
    fake = FakeLevelControl()
    c = s.Central(TrickleTransport(fake, clock, [0.5, 2.5, 4.5, 6.5, 8.5, 10.5]), clock)
    waited = c.drain_until_quiet(6.0, 40.0)
    assert c.foreign_commands == 6
    assert 16.0 <= waited <= 17.5  # letztes Kommando bei 10,5 s + 6 s Ruhe


def test_foreign_scan_during_connection_is_switched_off_and_link_survives():
    clock = Clock()
    fake = FakeLevelControl(fragile=True)
    tr = TimedTransport(fake, clock)
    c = s.Central(tr, clock)
    c.init()
    h = c.connect(fake.address, fake.address_type)
    c.wait(0.5)                       # Anfragen des Sensors nach dem Verbinden abarbeiten
    fake.foreign_scan_enable()        # dbus-ble-sensors schaltet mitten in der Verbindung Scan ein
    c.wait(0.2)                       # wir sehen die fremde Antwort und schalten sofort ab
    assert c.scan_overrides == 1 and not fake.scan_enabled
    chars = c.discover_characteristics(h)   # fragiler Sensor würde bei aktivem Scan abreißen
    assert p.UUID_MEASUREMENT in chars and fake.connected


def test_worker_with_late_trickle_still_measures():
    clock = Clock()
    fake = FakeLevelControl(fragile=True)
    # Fremdkommandos kommen genau in die Verbindungsphase (wie im Feld)
    c = s.Central(TrickleTransport(fake, clock, [1.0, 1.5, 2.0, 2.5]), clock)
    c.init()
    sched = DeviceSchedule(EtiquetteConfig(jitter=0.0), clock=clock, rng=random.Random(0))
    results, failures = [], []
    w = HciWorker(lambda: None, [Target(fake.address, sched)], WorkerConfig(measure_wait_s=1.0),
                  get_password=lambda a: None,
                  on_reading=lambda a, r, rssi, pw: results.append(r),
                  on_failure=lambda a, e: failures.append(e), clock=clock)
    w.run_once(c, max_seconds=30)
    assert not failures and results and results[0].percent == 73


class PeriodicForeign(TimedTransport):
    """dbus-ble-sensors-Takt: alle 10 s fremdes 'Scan an'; protokolliert unseren Verbindungsstart."""

    def __init__(self, inner, clock, first=0.5, period=10.0):
        super().__init__(inner, clock)
        self.next, self.period = first, period
        self.foreign_at, self.connect_at = [], []

    def write(self, data):
        if data[0] == s.PKT_CMD and struct.unpack_from("<H", data, 1)[0] == s.OP_LE_CREATE_CONN:
            self.connect_at.append(self.clock.t)
        super().write(data)

    def read(self, timeout):
        if self.clock.t >= self.next:
            self.foreign_at.append(self.clock.t)
            self.next += self.period
            self.inner.foreign_scan_enable()
        return super().read(timeout)


def test_phase_lock_connects_right_after_periodic_foreign_command():
    clock = Clock()
    fake = FakeLevelControl(fragile=True)
    tr = PeriodicForeign(fake, clock)
    c = s.Central(tr, clock)
    c.init()
    sched = DeviceSchedule(EtiquetteConfig(jitter=0.0, max_attempts_per_hour=100), clock=clock,
                           rng=random.Random(0))
    results, failures = [], []
    w = HciWorker(lambda: None, [Target(fake.address, sched)], WorkerConfig(measure_wait_s=1.0),
                  get_password=lambda a: None,
                  on_reading=lambda a, r, rssi, pw: results.append(r),
                  on_failure=lambda a, e: failures.append(e), clock=clock)
    # Erst Takt lernen lassen (>= 4 Fremdkommandos), dann messen
    sched.next_allowed = 45.0
    w.run_once(c, max_seconds=80)
    assert not failures and results
    assert getattr(w, "phase_waits", 0) >= 1
    start = tr.connect_at[0]
    last_foreign = max(t for t in tr.foreign_at if t <= start)
    assert start - last_foreign < 1.0          # direkt hinter dem Fremdkommando
    assert c.foreign_period() is not None and abs(c.foreign_period() - 10.0) < 0.5


def test_foreign_scan_enable_while_scanning_does_not_cause_restart_churn():
    w, c, fake, sched, results, failures, _ = _worker(fake_kw={"connectable": False})
    w.run_once(c, max_seconds=2)
    before = w.scan_restarts
    for _ in range(5):
        fake.foreign_scan_enable()   # Scan läuft schon: harmlos
        w.run_once(c, max_seconds=10)
    assert w.scan_restarts == before


def test_param_policy_keep_avoids_interval_change_when_current_fits():
    fake, c, _ = make()
    c.init()
    assert c.param_policy == "keep"
    c.connect(fake.address, fake.address_type)   # Fake: Intervall 30 ms, Sensor bietet 15–1000 ms
    c.wait(0.5)
    assert c.conn_interval == 24 and not hasattr(fake, "conn_update")
    sig = [r for r in fake.host_replies if r[0] == s.CID_SIGNAL]
    assert sig and sig[-1][1] == 0x13 and struct.unpack_from("<H", sig[-1], 5)[0] == 0x0001  # abgelehnt
    assert any("kein Wechsel" in t for _, t in c.timeline)


def test_param_policy_keep_changes_when_current_outside_range():
    fake, c, _ = make()
    c.init()
    c.connect(fake.address, fake.address_type)
    c.conn_interval = 4                          # angenommen: aktuelles Intervall zu schnell für den Sensor
    fake.out.clear()
    fake._acl(s.CID_SIGNAL, struct.pack("<BBHHHHH", 0x12, 9, 8, 12, 800, 0, 1000))
    c.wait(0.3)
    assert fake.conn_update[1:3] == (12, 24)


def test_switching_from_passive_to_active_scan_reconfigures():
    fake, c, _ = make()
    c.init()
    c.start_scan(100, 100)                 # passiv (Suchphase)
    assert fake.scan_type_active is False
    c.start_scan(100, 100, active=True)    # Feldfehler 2026-12-02: wurde ignoriert
    assert fake.scan_type_active is True and fake.scan_enabled
    c.start_scan(100, 100, active=True)    # unverändert -> keine neuen Kommandos nötig
    assert c.scan_active


def test_connect_uses_configured_interval():
    fake, c, _ = make()
    c.init()
    seen = []
    orig = fake._on_cmd
    fake._on_cmd = lambda op, prm: (seen.append(prm) if op == s.OP_LE_CREATE_CONN else None, orig(op, prm))
    c.connect(fake.address, fake.address_type)
    assert struct.unpack_from("<HH", seen[0], 13) == (80, 160)   # 100–200 ms (PPCP)
