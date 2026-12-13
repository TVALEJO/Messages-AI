import launcher


def test_selftest_passes_from_source():
    # ffmpeg no es obligatorio para el autodiagnóstico
    assert launcher.selftest() == 0
