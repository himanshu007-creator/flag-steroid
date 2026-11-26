import os

import pytest

os.environ.setdefault("STEROID_DATA_DIR", "/tmp/steroid-test-data")


@pytest.fixture
def db_url():
    url = os.environ.get("STEROID_DATABASE_URL")
    if not url:
        pytest.skip("STEROID_DATABASE_URL not set")
    return url
