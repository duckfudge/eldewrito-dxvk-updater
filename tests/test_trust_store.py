import hashlib
import ssl
import tomllib
from pathlib import Path

import certifi
import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from scripts import build_windows


def test_security_pins_cover_source_install_build_and_tests():
    root = build_windows.ROOT
    project = tomllib.loads((root / "pyproject.toml").read_text())
    files = project["tool"]["setuptools"]["dynamic"]["dependencies"]["file"]
    assert files == ["requirements.txt"]
    requirements = {}
    for file in (*files, "requirements-dev.txt"):
        for line in (root / file).read_text().splitlines():
            if line and not line.startswith("-r "):
                req = Requirement(line)
                requirements[req.name] = req
    for name, floor in {"certifi": "2026.10.19", "urllib3": "2.8.0",
                        "Pygments": "2.20.0", "setuptools": "84.1.0"}.items():
        pin, = requirements[name].specifier
        assert pin.operator == "==" and Version(pin.version) >= Version(floor)
    assert project["build-system"]["requires"] == [str(requirements["setuptools"])]


def test_archive_requires_the_pinned_trust_store(tmp_path, bundle_factory, zip_bundle):
    from dxvk_updater import __version__
    archive = zip_bundle(bundle_factory(tmp_path / "app", __version__), tmp_path / "app.zip")
    with pytest.raises(ValueError, match="pinned certifi"):
        build_windows.audit_archive(archive)


def test_build_rejects_revoked_ca_even_if_packaged_from_current_environment(monkeypatch):
    path = Path(certifi.where())
    build_windows.audit_trust_store(path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(path))
    sample = context.get_ca_certs(binary_form=True)[0]
    monkeypatch.setattr(build_windows, "REVOKED_CA_SHA256", hashlib.sha256(sample).hexdigest())
    with pytest.raises(ValueError, match="revoked"):
        build_windows.audit_trust_store(path)
