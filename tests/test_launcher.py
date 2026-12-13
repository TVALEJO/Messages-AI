import launcher


def test_first_run_creates_env_with_key(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "_edit", lambda p: None)
    monkeypatch.setattr(launcher, "_msg", lambda *a, **k: None)
    tpl = tmp_path / ".env.example"
    tpl.write_text("KICK_CLIENT_ID=\nTOKEN_ENCRYPTION_KEY=\nAI_PROVIDER=anthropic\n", encoding="utf-8")
    env = tmp_path / ".env"
    launcher._first_run(env, tpl)
    lines = dict(l.split("=", 1) for l in env.read_text(encoding="utf-8").splitlines())
    assert len(lines["TOKEN_ENCRYPTION_KEY"]) == 44 and lines["AI_PROVIDER"] == "anthropic"


def test_selftest_passes_from_source():
    # ffmpeg no es obligatorio para el autodiagnóstico
    assert launcher.selftest() == 0
