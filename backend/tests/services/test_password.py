"""Password hashing. The suite lowers the PBKDF2 round count for speed (tests/conftest.py), which is only safe because
`verify_password` reads the count from the stored hash: these tests pin both the production count and that property."""
import pytest

from app.services import password


@pytest.mark.production_password_rounds
def test_new_hashes_use_the_production_round_count_and_verify():
    stored = password.hash_password("correct horse")
    scheme, rounds, salt, digest = stored.split("$")
    assert (scheme, rounds) == ("pbkdf2_sha256", "240000") and len(salt) == 32 and len(digest) == 64
    assert password.verify_password("correct horse", stored) is True
    assert password.verify_password("wrong horse", stored) is False


def test_verify_uses_the_round_count_stored_in_the_hash(monkeypatch):
    stored = password.hash_password("pw")                              # made at the suite's lowered count
    monkeypatch.setattr(password, "_ITERATIONS", 7)                     # a later change of the default must not break it
    assert password.verify_password("pw", stored) is True
    tampered = stored.replace(f"${stored.split('$')[1]}$", "$7$", 1)    # same digest claimed for another count: no match
    assert password.verify_password("pw", tampered) is False


@pytest.mark.parametrize("stored", ["", "not-a-hash", "pbkdf2_sha256$x$00$00", "pbkdf2_sha256$10$zz$00"])
def test_a_malformed_stored_hash_never_verifies(stored):
    assert password.verify_password("pw", stored) is False
