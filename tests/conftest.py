import os
import sys
import tempfile

_d = tempfile.mkdtemp()
os.environ["PS1_DB"] = os.path.join(_d, "test.db")
os.environ["PS1_UPLOADS"] = os.path.join(_d, "uploads")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "generator"))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _fast_rate_limit(monkeypatch):
    """Tests talk to stand-in servers; do not make them wait out the production request spacing."""
    from app import config
    monkeypatch.setattr(config, "GEMINI_RPM", 6000)
