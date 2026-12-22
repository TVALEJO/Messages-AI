"""Las cuentas del mismo canal comparten captura; los canales distintos se abren por turnos."""
import asyncio
import tempfile
from pathlib import Path

import pytest

from app.media import capture as cm
from app.media.capture import Capture, CaptureError, CaptureHub


class Source:
    def __init__(self, tmp, busy, fail=False):
        self.tmp, self.busy, self.fail, self.n = tmp, busy, fail, 0

    async def capture(self, want_audio=True):
        self.n += 1
        self.busy["now"] += 1
        self.busy["max"] = max(self.busy["max"], self.busy["now"])
        try:
            await asyncio.sleep(0.02)
        finally:
            self.busy["now"] -= 1
        if self.fail:
            raise CaptureError("sin directo")
        (self.tmp / "tmp").mkdir(exist_ok=True)
        d = Path(tempfile.mkdtemp(dir=self.tmp / "tmp"))
        (d / "audio.wav").write_bytes(b"x")
        return Capture(d / "audio.wav", b"jpg", 20, d)


class Transcriber:
    n = 0

    async def transcribe(self, path, seconds):
        assert path.exists()
        self.n += 1
        await asyncio.sleep(0.01)
        return "hola", 0.01


def test_mismo_canal_una_captura_y_se_borra_al_final(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "SHARE_S", 0.15)
    src, tr = Source(tmp_path, {"now": 0, "max": 0}), Transcriber()

    async def go():
        hub = CaptureHub(1)

        async def account():
            cap = await hub.channel("c", lambda: src).capture()
            return cap, await cap.transcribe(tr)
        got = await asyncio.gather(*(account() for _ in range(10)))
        cap = got[0][0]
        assert src.n == tr.n == 1 and all(c is cap for c, _ in got)
        assert sum(cost for _, (_, cost) in got) == pytest.approx(0.01)
        late = await hub.channel("c", lambda: src).capture()      # una que llega poco después
        assert late is cap and src.n == 1
        for c, _ in got:
            c.cleanup()
        await asyncio.sleep(0.2)
        assert cap.workdir.exists()                               # aún la usa la que llegó tarde
        late.cleanup()
        assert not cap.workdir.exists()
        new = await hub.channel("c", lambda: src).capture()       # caducada: se captura de nuevo
        assert new is not cap and src.n == 2
    asyncio.run(go())


def test_canales_distintos_por_turnos(tmp_path):
    busy = {"now": 0, "max": 0}

    async def go(parallel):
        busy.update(now=0, max=0)
        hub = CaptureHub(parallel)
        await asyncio.gather(*(hub.channel(f"c{i}", lambda: Source(tmp_path, busy)).capture() for i in range(6)))
        return busy["max"]
    assert asyncio.run(go(1)) == 1
    assert asyncio.run(go(3)) == 3


def test_error_y_cancelacion_no_bloquean(tmp_path):
    busy = {"now": 0, "max": 0}
    bad, ok = Source(tmp_path, busy, fail=True), Source(tmp_path, busy)

    async def go():
        hub = CaptureHub(1)
        res = await asyncio.gather(*(hub.channel("x", lambda: bad).capture() for _ in range(3)), return_exceptions=True)
        assert bad.n == 1 and all(isinstance(r, CaptureError) for r in res)
        a, b = (asyncio.create_task(hub.channel("y", lambda: ok).capture()) for _ in range(2))
        await asyncio.sleep(0.005)
        a.cancel()                                                # parar una cuenta no corta a la otra
        assert (await b).frame_jpeg
        only = asyncio.create_task(hub.channel("z", lambda: Source(tmp_path, busy)).capture())
        await asyncio.sleep(0.005)
        only.cancel()
        await asyncio.sleep(0.005)
        assert busy["now"] == 0                                   # nadie la esperaba: se corta y deja el turno
        assert (await hub.channel("w", lambda: Source(tmp_path, busy)).capture()).frame_jpeg
    asyncio.run(go())
