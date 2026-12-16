"""The production auth paths, exercised with real signatures and locally served keys.

- ``AUTH_MODE=supabase``: operator tokens are verified against a JWKS that a local HTTP
  server serves, the way Supabase serves ``/auth/v1/.well-known/jwks.json``. RS256 and
  ES256 keys, expired, wrong-audience, unknown-key, algorithm-confusion and ``alg: none``
  tokens are all tried.
- ``INTERNAL_AUTH=oidc``: Pub/Sub / Cloud Tasks / Scheduler calls carry a Google-signed
  ID token. Google's certificate endpoint is replaced by a locally generated X.509
  certificate; everything else (``google.oauth2.id_token``) is the real verifier.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from sqlalchemy.dialects.postgresql import insert

from rr_api.main import create_app
from rr_db.engine import transaction
from rr_db.models import Operator
from rr_worker.investigation import WorkerDeps
from tests.factories import push, settings_for

AUD = "authenticated"
SUPABASE_ISS = "https://abcd.supabase.co/auth/v1"


# ---------------------------------------------------------------- Supabase JWKS


class Keys:
    def __init__(self) -> None:
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())
        self.stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def jwks(self) -> dict[str, Any]:
        rsa_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.rsa.public_key()))
        ec_jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(self.ec.public_key()))
        return {
            "keys": [
                {**rsa_jwk, "kid": "rsa-1", "alg": "RS256", "use": "sig"},
                {**ec_jwk, "kid": "ec-1", "alg": "ES256", "use": "sig"},
            ]
        }


@pytest.fixture(scope="module")
def keys() -> Keys:
    return Keys()


@pytest.fixture
def jwks_url(keys: Keys) -> Iterator[str]:
    body = json.dumps(keys.jwks()).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # A fresh path per test: the API caches one JWKS client per URL.
    yield f"http://127.0.0.1:{server.server_port}/{uuid.uuid4().hex}/jwks.json"
    server.shutdown()


def claims(sub: str, **over: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    base = {
        "sub": sub,
        "email": "oncall@example.com",
        "aud": AUD,
        "iss": SUPABASE_ISS,
        "role": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    base.update(over)
    return base


async def _operator(deps: WorkerDeps, subject: str, role: str) -> None:
    async with transaction(deps.sessions) as s:
        await s.execute(
            insert(Operator)
            .values(id=uuid.uuid4(), subject=subject, email="oncall@example.com", role=role)
            .on_conflict_do_nothing(index_elements=["subject"])
        )


@pytest.fixture
async def supabase_api(deps: WorkerDeps, jwks_url: str) -> httpx.AsyncClient:
    settings = settings_for(
        deps.settings.database_url, auth_mode="supabase", supabase_jwks_url=jwks_url
    )
    async with _client(settings, deps) as c:
        yield c  # type: ignore[misc]


@asynccontextmanager
async def _client(settings: Any, deps: WorkerDeps) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings)
    app.state.sessions = deps.sessions  # lifespan does not run under ASGITransport
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


async def test_supabase_rs256_and_es256_tokens_are_accepted(
    supabase_api: httpx.AsyncClient, deps: WorkerDeps, keys: Keys
) -> None:
    sub = str(uuid.uuid4())
    await _operator(deps, sub, "operator")
    rs = jwt.encode(claims(sub), keys.rsa, algorithm="RS256", headers={"kid": "rsa-1"})
    es = jwt.encode(claims(sub), keys.ec, algorithm="ES256", headers={"kid": "ec-1"})
    for token in (rs, es):
        resp = await supabase_api.get("/v1/me", headers=bearer(token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["role"] == "operator"


@pytest.mark.parametrize(
    "case",
    ["expired", "wrong_audience", "unknown_kid", "stranger_key", "no_sub", "garbage"],
)
async def test_supabase_bad_tokens_are_401(
    supabase_api: httpx.AsyncClient, deps: WorkerDeps, keys: Keys, case: str
) -> None:
    sub = str(uuid.uuid4())
    await _operator(deps, sub, "operator")
    past = int((datetime.now(UTC) - timedelta(minutes=5)).timestamp())
    token = {
        "expired": lambda: jwt.encode(
            claims(sub, exp=past), keys.rsa, algorithm="RS256", headers={"kid": "rsa-1"}
        ),
        "wrong_audience": lambda: jwt.encode(
            claims(sub, aud="anon"), keys.rsa, algorithm="RS256", headers={"kid": "rsa-1"}
        ),
        "unknown_kid": lambda: jwt.encode(
            claims(sub), keys.rsa, algorithm="RS256", headers={"kid": "rotated-away"}
        ),
        # Right kid, wrong private key: the signature cannot verify.
        "stranger_key": lambda: jwt.encode(
            claims(sub), keys.stranger, algorithm="RS256", headers={"kid": "rsa-1"}
        ),
        "no_sub": lambda: jwt.encode(
            {k: v for k, v in claims(sub).items() if k != "sub"},
            keys.rsa,
            algorithm="RS256",
            headers={"kid": "rsa-1"},
        ),
        "garbage": lambda: "not.a.jwt",
    }[case]()
    resp = await supabase_api.get("/v1/me", headers=bearer(token))
    assert resp.status_code == 401, (case, resp.text)


async def test_supabase_rejects_algorithm_confusion_and_alg_none(
    supabase_api: httpx.AsyncClient, deps: WorkerDeps, keys: Keys
) -> None:
    sub = str(uuid.uuid4())
    await _operator(deps, sub, "operator")
    public_pem = keys.rsa.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    # HS256 "signed" with the public key, the classic RS/HS confusion attack.
    import base64
    import hashlib
    import hmac

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "rsa-1"}).encode())
    payload = b64(json.dumps(claims(sub)).encode())
    sig = hmac.new(public_pem, f"{header}.{payload}".encode(), hashlib.sha256).digest()
    confused = f"{header}.{payload}.{b64(sig)}"
    none_header = b64(json.dumps({"alg": "none", "typ": "JWT", "kid": "rsa-1"}).encode())
    unsigned = f"{none_header}.{payload}."
    for token in (confused, unsigned):
        resp = await supabase_api.get("/v1/me", headers=bearer(token))
        assert resp.status_code == 401, resp.text


async def test_supabase_valid_token_still_needs_a_registered_operator(
    supabase_api: httpx.AsyncClient, deps: WorkerDeps, keys: Keys
) -> None:
    stranger = jwt.encode(
        claims(str(uuid.uuid4())), keys.rsa, algorithm="RS256", headers={"kid": "rsa-1"}
    )
    assert (await supabase_api.get("/v1/me", headers=bearer(stranger))).status_code == 403
    viewer = str(uuid.uuid4())
    await _operator(deps, viewer, "viewer")
    token = jwt.encode(claims(viewer), keys.rsa, algorithm="RS256", headers={"kid": "rsa-1"})
    resp = await supabase_api.post(
        f"/v1/actions/{uuid.uuid4()}/decision",
        headers=bearer(token),
        json={"decision": "approve", "proposal_hash": "0" * 64, "expected_version": 1},
    )
    assert resp.status_code == 403  # the role comes from the operators table, not the token


# ---------------------------------------------------------------- Google OIDC

OIDC_AUD = "https://rr-api-staging.a.run.app/internal/alerts/pubsub"
PUSHER = "pubsub-push@rr-staging.iam.gserviceaccount.com"


class Google:
    """A stand-in for Google's signing key and its published X.509 certificate."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sim-google-signer")])
        now = datetime.now(UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .sign(self.key, hashes.SHA256())
        )
        self.certs = {"g-1": cert.public_bytes(serialization.Encoding.PEM).decode()}

    def token(self, key: Any = None, **over: Any) -> str:
        now = datetime.now(UTC)
        body = {
            "iss": "https://accounts.google.com",
            "aud": OIDC_AUD,
            "sub": "1234567890",
            "email": PUSHER,
            "email_verified": True,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        }
        body.update(over)
        return jwt.encode(body, key or self.key, algorithm="RS256", headers={"kid": "g-1"})


@pytest.fixture(scope="module")
def google() -> Google:
    return Google()


@pytest.fixture
async def oidc_api(
    deps: WorkerDeps, google: Google, monkeypatch: pytest.MonkeyPatch
) -> httpx.AsyncClient:
    from google.oauth2 import id_token

    fetched: list[str] = []

    def fake_fetch_certs(request: Any, certs_url: str) -> dict[str, str]:
        fetched.append(certs_url)
        return google.certs

    monkeypatch.setattr(id_token, "_fetch_certs", fake_fetch_certs)
    settings = settings_for(
        deps.settings.database_url,
        internal_auth="oidc",
        oidc_audience=OIDC_AUD,
        oidc_allowed_emails=[PUSHER],
    )
    async with _client(settings, deps) as c:
        c.fetched = fetched  # type: ignore[attr-defined]
        yield c  # type: ignore[misc]


def _message() -> dict[str, Any]:
    return push({"version": "test", "incident": {}}, message_id="oidc-test-1")


async def test_oidc_valid_token_from_the_allowed_pusher_is_accepted(
    oidc_api: httpx.AsyncClient, google: Google
) -> None:
    resp = await oidc_api.post(
        "/internal/alerts/pubsub", json=_message(), headers=bearer(google.token())
    )
    assert resp.status_code == 204, resp.text
    assert oidc_api.fetched, "the real google verifier never ran"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "case", ["missing", "garbage", "wrong_audience", "wrong_issuer", "expired", "other_key"]
)
async def test_oidc_bad_tokens_are_401(
    oidc_api: httpx.AsyncClient, google: Google, case: str
) -> None:
    past = int((datetime.now(UTC) - timedelta(minutes=10)).timestamp())
    headers = {
        "missing": lambda: {},
        "garbage": lambda: bearer("abc.def.ghi"),
        "wrong_audience": lambda: bearer(google.token(aud="https://someone-else.example")),
        "wrong_issuer": lambda: bearer(google.token(iss="https://evil.example")),
        "expired": lambda: bearer(google.token(exp=past, iat=past - 600)),
        "other_key": lambda: bearer(google.token(key=google.other)),
    }[case]()
    resp = await oidc_api.post("/internal/alerts/pubsub", json=_message(), headers=headers)
    assert resp.status_code == 401, (case, resp.status_code, resp.text)


async def test_oidc_token_from_another_service_account_is_403(
    oidc_api: httpx.AsyncClient, google: Google
) -> None:
    token = google.token(email="attacker@other-project.iam.gserviceaccount.com")
    resp = await oidc_api.post("/internal/alerts/pubsub", json=_message(), headers=bearer(token))
    assert resp.status_code == 403


async def test_oidc_guards_every_internal_route(oidc_api: httpx.AsyncClient) -> None:
    assert (await oidc_api.post("/internal/sweep")).status_code == 401


async def test_a_key_removed_from_the_jwks_stops_being_trusted(
    deps: WorkerDeps, keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EC-API-012: after a leaked signing key is rotated out of Supabase's JWKS, tokens
    signed with it must fail once the key set is refreshed, not for the life of the
    process (PyJWKClient's cache_keys memoised every key by kid forever)."""
    import time

    served = {"body": json.dumps(keys.jwks()).encode()}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(served["body"])

        def log_message(self, *args: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/{uuid.uuid4().hex}/jwks.json"
    settings = settings_for(deps.settings.database_url, auth_mode="supabase", supabase_jwks_url=url)
    sub = str(uuid.uuid4())
    await _operator(deps, sub, "operator")
    token = jwt.encode(claims(sub), keys.rsa, algorithm="RS256", headers={"kid": "rsa-1"})
    try:
        async with _client(settings, deps) as c:
            assert (await c.get("/v1/me", headers=bearer(token))).status_code == 200
            rotated = keys.jwks()
            rotated["keys"] = [k for k in rotated["keys"] if k["kid"] != "rsa-1"]
            served["body"] = json.dumps(rotated).encode()
            later = time.monotonic() + 3601  # past any key-set lifespan
            monkeypatch.setattr("jwt.api_jwk.time.monotonic", lambda: later)
            monkeypatch.setattr("jwt.jwk_set_cache.time.monotonic", lambda: later)
            assert (await c.get("/v1/me", headers=bearer(token))).status_code == 401
    finally:
        server.shutdown()
