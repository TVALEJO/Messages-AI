import base64
import hashlib
import random
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from app.ai import costs
from app.ai.prompt import clean_output, truncate_for_kick
from app.crypto import TokenCipher
from app.kick import oauth
from app.media.capture import Capture
from app.models import SessionConfig
from app.pipeline.limits import HourlyLimiter, RecentMemory, next_delay


def test_pkce_s256():
    verifier, challenge = oauth.make_pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_authorize_url(settings):
    url = oauth.build_authorize_url(settings, "st", "ch")
    u = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert u.netloc == "id.kick.com" and u.path == "/oauth/authorize"
    assert q["response_type"] == "code" and q["code_challenge_method"] == "S256"
    assert q["scope"] == "user:read channel:read chat:write"
    assert q["redirect_uri"] == settings.kick_redirect_uri and q["state"] == "st"


def test_pending_logins_single_use():
    p = oauth.PendingLogins()
    p.add("s1", "v1")
    assert p.pop("s1") == "v1"
    assert p.pop("s1") is None


def test_cipher_roundtrip_and_wrong_key():
    k = Fernet.generate_key().decode()
    blob = TokenCipher(k).encrypt_json({"access_token": "a"})
    assert b"access_token" not in blob
    assert TokenCipher(k).decrypt_json(blob) == {"access_token": "a"}
    with pytest.raises(ValueError):
        TokenCipher(Fernet.generate_key().decode()).decrypt_json(blob)
    with pytest.raises(ValueError):
        TokenCipher("")


def test_session_config_validation():
    assert SessionConfig(channel_slug="https://kick.com/SomeOne/").channel_slug == "someone"
    with pytest.raises(ValueError):
        SessionConfig(channel_slug="bad slug!")
    with pytest.raises(ValueError):
        SessionConfig(min_interval_s=300, max_interval_s=100)
    with pytest.raises(ValueError):
        SessionConfig(max_chars=501)


def test_next_delay_respects_floor():
    rng = random.Random(1)
    assert all(next_delay(5, 20, 30, rng) >= 30 for _ in range(200))
    vals = [next_delay(60, 120, 30, rng) for _ in range(500)]
    assert all(60 <= v <= 120 for v in vals) and len({round(v) for v in vals}) > 20


def test_hourly_limiter():
    lim = HourlyLimiter(2, history=[1000.0])
    assert lim.allowed(now=1001)
    lim.record(now=1002)
    assert not lim.allowed(now=1003)
    assert lim.allowed(now=1000 + 3600)  # el primero ya salió de la ventana


def test_recent_memory_repetition():
    m = RecentMemory()
    m.add("Qué clutch más bueno, 1 contra 3")
    assert m.is_repetitive("que clutch mas bueno 1 contra 3!!")
    assert not m.is_repetitive("ese creeper salió de la nada jaja")


def test_clean_output():
    assert clean_output("SKIP", 100) is None
    assert clean_output("  skip.  ", 100) is None
    assert clean_output("mira https://x.com", 100) is None
    assert clean_output('"buena jugada\n crack"', 100) == "buena jugada crack"
    out = clean_output("palabra " * 50, 40)
    assert len(out) <= 40 and out.endswith("…")


def test_truncate_bytes_limit():
    t = truncate_for_kick("😀" * 600, 500)
    assert len(t) <= 500 and len(t.encode()) <= 2048


def test_cost_estimate(settings):
    est = costs.estimate_hourly(settings, "claude-haiku-5-5", 120, 300, 12)
    assert est["calls_per_hour"] <= 18 and est["usd_per_hour"] > 0
    assert costs.cost_of(settings, "claude-opus-5-5", 1_000_000, 0) == pytest.approx(4.0)


def test_capture_cleanup_only_touches_tmp(tmp_path):
    keep = tmp_path / "project"
    keep.mkdir()
    (keep / "important.py").write_text("x")
    Capture(None, None, 1, keep).cleanup()
    assert (keep / "important.py").exists()
    t = tmp_path / "tmp" / "slug_abc"
    t.mkdir(parents=True)
    Capture(None, None, 1, t).cleanup()
    assert not t.exists()
