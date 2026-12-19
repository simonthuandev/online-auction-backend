from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import Settings


@pytest.fixture
def key_pair(tmp_path: Path) -> tuple[str, str, Path]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    public_path = tmp_path / "jwt-public.pem"
    public_path.write_text(public_pem, encoding="utf-8")
    return private_pem, public_pem, public_path


@pytest.fixture
def settings(key_pair: tuple[str, str, Path]) -> Settings:
    return Settings(
        service_name="ai-service",
        service_version="0.1.0",
        ai_environment="test",
        ai_database_url="postgresql+psycopg://ai_app:test@localhost:5432/ai_db",
        jwt_public_key_path=key_pair[2],
        jwt_issuer="online-auction",
        jwt_audience="online-auction-api",
        ai_consumer_enabled=False,
        ai_outbox_enabled=False,
        ai_bootstrap_enabled=False,
        ai_enrichment_enabled=False,
    )
