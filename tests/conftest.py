import os
import tempfile

# Umgebung VOR dem Import der App setzen
_tmp = tempfile.mkdtemp(prefix="pricescout-test-")
os.environ.update({
    "DATA_DIR": _tmp,
    "FIRECRAWL_URL": "off",
    "SEARXNG_URL": "http://searxng.test",
    "ALLOW_PRIVATE_URLS": "true",   # Tests laufen ohne DNS
    "RATE_LIMIT_PER_MINUTE": "1000",
    "OCR_ENABLED": "false",
    "WATCH_ENABLED": "false",       # Hintergrund-Scheduler in Tests gezielt aufrufen
})

import pytest  # noqa: E402

from app.db import db  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _open_db():
    db.open()
    yield
    db.close()


@pytest.fixture(autouse=True)
def _db_available():
    """API-Tests schließen die Datenbank beim Beenden der App (Lifespan) – bei Bedarf neu öffnen."""
    if db._conn is None:
        db.open()
