import pytest

from truma_lc import protocol as p


def test_rc4_known_vector():
    # Öffentlicher RC4-Testvektor (Key "Key", Plaintext "Plaintext")
    assert p.rc4(b"Key", b"Plaintext").hex().upper() == "BBF316E8D940AF0AD3"


def test_rc4_symmetric():
    key = b"\x01\x02\x03\x04\x05"
    data = bytes(range(20))
    assert p.rc4(key, p.rc4(key, data)) == data


def test_derive_key():
    assert p.derive_key(b"\x00\x00\x00\x00\x00") == b"TRUMA"
    with pytest.raises(p.ProtocolError):
        p.derive_key(b"1234")


def _encrypt(password: bytes, plain: bytes) -> bytes:
    return p.rc4(p.derive_key(password), plain)


def test_decode_roundtrip():
    pw = b"\x11\x22\x33\x44\x55"
    # 64 %, 70 * 100 g = 7,0 kg, Batt 88 %, 12 °C, Qualität 3 (Bits 7..6)
    plain = bytes([64, 70, 0, 88, 12, 0, 0b1100_0000, 0])
    r = p.decode_measurement(pw, _encrypt(pw, plain))
    assert (r.percent, r.grams, r.battery, r.temperature_c, r.quality) == (64, 7000, 88, 12, 3)
    assert r.kg == pytest.approx(7.0)


def test_negative_temperature_is_signed():
    r = p.parse_plaintext(bytes([50, 50, 0, 90, 0xFB, 0, 0]))
    assert r.temperature_c == -5


def test_wrong_key_is_detected_as_implausible():
    pw = b"\x11\x22\x33\x44\x55"
    plain = bytes([64, 70, 0, 88, 12, 0, 0xC0, 0, 0, 0])
    ct = _encrypt(pw, plain)
    rejected = 0
    for k in range(200):
        wrong = bytes([k, 1, 2, 3, 4])
        try:
            p.decode_measurement(wrong, ct)
        except p.ProtocolError:
            rejected += 1
    # Zufallsbytes fallen fast immer durch mindestens eine Plausibilitätsgrenze
    assert rejected >= 180


def test_short_payload():
    with pytest.raises(p.ProtocolError):
        p.parse_plaintext(b"\x01\x02")


@pytest.mark.parametrize(
    "adv,expected",
    [("T\x07Alugas 11kg", "Alugas 11kg"), ("Truma", "Truma"), (None, None), ("", None)],
)
def test_friendly_name(adv, expected):
    assert p.friendly_name(adv) == expected


def test_looks_like_levelcontrol():
    assert p.looks_like_levelcontrol([p.ADV_SERVICE_UUID.upper()])
    assert p.looks_like_levelcontrol(manufacturer_ids=[0x5000])
    assert not p.looks_like_levelcontrol(["0000180f-0000-1000-8000-00805f9b34fb"], [0x02E1])
