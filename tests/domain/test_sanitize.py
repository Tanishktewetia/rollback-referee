from rr_domain.sanitize import REDACTED, sanitize, sanitize_text

# Built at runtime so no key-shaped literal sits in the repo.
PLANTED = "_".join(["sk", "live", "51HplantedSECRETvalue0001"])


def test_planted_secret_never_survives() -> None:
    payload = {
        "headers": {"Authorization": "Bearer abc.def.ghi", "Cookie": "session=xyz"},
        "customer_email": "jane@example.com",
        "customer_address": {"line1": "1 Main St"},
        "message": f"payment failed for key={PLANTED} user jane@example.com",
        "nested": [{"token": "t0k3n"}, f"stripe {PLANTED}"],
    }
    out = sanitize(payload)
    flat = repr(out)
    assert PLANTED not in flat
    assert "jane@example.com" not in flat
    assert "xyz" not in flat
    assert out["headers"]["Authorization"] == REDACTED
    assert out["customer_address"] == REDACTED
    assert out["nested"][0]["token"] == REDACTED


def test_bearer_jwt_and_google_keys() -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.c2lnbmF0dXJlLWhlcmU"
    text = f"auth Bearer abcdef123 then {jwt} and AIzaSyA1234567890abcdefghijklmnopqrstu"
    out = sanitize_text(text)
    assert "abcdef123" not in out
    assert jwt not in out
    assert "AIzaSy" not in out


def test_cards_redacted_but_ids_kept() -> None:
    assert sanitize_text("card 4242 4242 4242 4242 declined") == "card [CARD] declined"
    # 17-digit Pub/Sub message ID fails Luhn and is kept
    assert sanitize_text("msg 12345678901234567") == "msg 12345678901234567"


def test_non_strings_untouched() -> None:
    assert sanitize({"count": 42, "ok": True, "rate": 0.5, "none": None}) == {
        "count": 42,
        "ok": True,
        "rate": 0.5,
        "none": None,
    }
