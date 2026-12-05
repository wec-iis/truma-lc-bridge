import json
import random

import pytest

from truma_lc.etiquette import DeviceSchedule, EtiquetteConfig, radio_lock
from truma_lc.state import StateStore


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def sched(**kw):
    c = Clock()
    cfg = EtiquetteConfig(jitter=0.0, **kw)
    return DeviceSchedule(cfg, clock=c, rng=random.Random(1)), c


def test_requires_fresh_advertisement():
    s, c = sched(adv_fresh_s=10)
    assert s.should_connect()[0] is False
    s.note_advertisement()
    assert s.should_connect()[0] is True
    c.t += 11
    assert s.should_connect()[0] is False


def test_interval_after_success_and_manual_override():
    s, c = sched(interval_s=1800)
    s.note_advertisement()
    s.note_attempt()
    s.note_success()
    c.t += 5
    s.note_advertisement()
    assert s.should_connect()[0] is False
    assert s.request_now() is False          # < 60 s nach Messung: Doppeldruck ignorieren
    assert s.should_connect()[0] is False
    c.t += 60
    s.note_advertisement()
    assert s.request_now() is True
    assert s.should_connect()[0] is True


def test_manual_measurement_does_not_change_adaptive_interval():
    s, c = sched(interval_s=1800, interval_max_s=7200)
    s.note_success(None)
    s.note_success(False)
    assert s.current_interval == 3600
    c.t += 120
    assert s.request_now()
    s.note_success(False)                    # manuell, Wert unverändert
    assert s.current_interval == 3600        # nicht verdoppelt
    s.note_success(False)                    # wieder automatisch
    assert s.current_interval == 7200


def test_exponential_backoff_capped():
    s, c = sched(backoff_initial_s=60, backoff_max_s=300, max_attempts_per_hour=100)
    delays = []
    for _ in range(5):
        s.note_failure()
        delays.append(s.next_allowed - c.t)
    assert delays == [60, 120, 240, 300, 300]


def test_hourly_budget():
    s, c = sched(max_attempts_per_hour=2, require_advertisement=False)
    s.note_attempt()
    s.note_attempt()
    assert s.should_connect() == (False, "Stundenbudget erschöpft")
    c.t += 3601
    assert s.should_connect()[0] is True


def test_radio_lock_exclusive(tmp_path):
    path = str(tmp_path / "lock")
    with radio_lock(path) as a:
        assert a
        with radio_lock(path, timeout_s=0.3) as b:
            assert not b


def test_state_roundtrip_and_no_rewrite(tmp_path):
    path = tmp_path / "s.json"
    st = StateStore(str(path))
    st.set_password("aa:bb:cc:dd:ee:ff", b"\x01\x02\x03\x04\x05")
    mtime = path.stat().st_mtime_ns
    st.set_password("AA:BB:CC:DD:EE:FF", b"\x01\x02\x03\x04\x05")  # unverändert
    assert path.stat().st_mtime_ns == mtime
    assert StateStore(str(path)).get_password("AA:BB:CC:DD:EE:FF") == b"\x01\x02\x03\x04\x05"


def test_adaptive_interval_doubles_until_max_and_resets_on_change():
    s, c = sched(interval_s=1800, interval_max_s=7200)
    intervals = []
    for changed in (None, False, False, False, True):
        s.note_success(changed)
        intervals.append(s.current_interval)
    assert intervals == [1800, 3600, 7200, 7200, 1800]


def test_adaptive_can_be_disabled():
    s, c = sched(interval_s=1800, interval_max_s=7200, adaptive=False)
    s.note_success(None)
    s.note_success(False)
    assert s.current_interval == 1800


def test_trigger_policy_auto():
    s, c = sched()
    assert s.wants_trigger("auto", 21600)            # erste Messung nach Start
    s.note_trigger()
    c.t += 600
    assert not s.wants_trigger("auto", 21600)        # danach gespeicherten Wert lesen
    s.request_now()
    assert s.wants_trigger("auto", 21600)            # manuell -> immer frisch
    s.manual_request = False
    c.t += 21600
    assert s.wants_trigger("auto", 21600)            # spätestens nach 6 h
    assert s.wants_trigger("always", 21600) and not s.wants_trigger("never", 0)


def test_soft_failure_retries_soon_without_growing_backoff():
    s, c = sched(backoff_initial_s=60)
    s.note_failure()
    s.note_soft_failure(retry_s=20)
    assert s.next_allowed - c.t == 20 and s.failures == 1


def test_manual_request_respects_failure_wait():
    s, c = sched(max_attempts_per_hour=100)
    c.t += 120
    s.note_advertisement()
    assert s.request_now()
    s.note_attempt()
    s.note_soft_failure(retry_s=20)
    c.t += 10
    s.note_advertisement()
    ok, why = s.should_connect()
    assert not ok and "Wartezeit nach Fehler" in why   # Feld: vorher sofortige Wiederholung
    c.t += 11
    s.note_advertisement()
    assert s.should_connect()[0]                       # manuell: Intervall weiter umgangen


def test_due_at_set_on_success_not_moved_by_failure():
    s, c = sched(interval_s=1800)
    assert s.due_at is None
    s.note_success()
    assert s.due_at == s.next_allowed == c.t + 1800
    due = s.due_at
    c.t += 1800
    s.note_failure()
    s.note_soft_failure()
    assert s.due_at == due
