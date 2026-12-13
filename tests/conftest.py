import pytest
from cryptography.fernet import Fernet

from app.config import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        kick_client_id="cid",
        kick_client_secret="csecret",
        token_encryption_key=Fernet.generate_key().decode(),
        anthropic_api_key="test-key",
        transcriber="none",
        data_dir=tmp_path,
        min_interval_floor_seconds=10,
        update_check=False,  # sin red en las pruebas
    )
