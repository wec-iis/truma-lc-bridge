import json
import random

import pytest

from truma_lc.etiquette import DeviceSchedule, EtiquetteConfig, radio_lock
from truma_lc.ingest_udp import DatagramDecoder, IngestError, sign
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
    s.request_now()
    assert s.should_connect()[0] is True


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


def _body(**kw):
    msg = {"v": 1, "node": "gk", "boot": "b1", "seq": 1, "mac": "aa:bb:cc:dd:ee:ff",
           "dec": bytes([64, 70, 0, 88, 12, 0, 0xC0]).hex(), "rssi": -70}
    msg.update(kw)
    return json.dumps(msg, separators=(",", ":")).encode()


def test_udp_signed_ok():
    d = DatagramDecoder(b"geheim")
    rr = d.decode(sign(b"geheim", _body()))
    assert rr.address == "AA:BB:CC:DD:EE:FF"
    assert rr.reading.percent == 64 and rr.rssi == -70


@pytest.mark.parametrize("dgram", [_body(), _body() + b"\n" + b"00" * 32])
def test_udp_signature_required(dgram):
    with pytest.raises(IngestError):
        DatagramDecoder(b"geheim").decode(dgram)


def test_udp_replay_rejected():
    d = DatagramDecoder()
    d.decode(_body(seq=5))
    with pytest.raises(IngestError):
        d.decode(_body(seq=5))
    d.decode(_body(seq=1, boot="neu"))  # Neustart des Knotens = neue boot-ID


def test_udp_implausible_rejected():
    with pytest.raises(IngestError):
        DatagramDecoder().decode(_body(dec=bytes([250, 0, 0, 0, 0]).hex()))
