import sys
from pathlib import Path
from subprocess import check_output
from zipfile import ZipFile

from application import application
from scripts.package import package


def test_local_health():
    response = application.test_client().get("/health")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json == {"status": "ok", "version": "local", "commit": "local"}


def test_index_links_application_to_release():
    response = application.test_client().get("/")
    assert response.status_code == 200
    assert response.json == {"service": "Cloud CI/CD demo", "version": "local"}


def test_packaged_release_reports_its_version(tmp_path: Path):
    archive = tmp_path / "bundle.zip"
    package(archive, "git-example-1-1", "example-commit")
    with ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == {
            "application.py",
            "Procfile",
            "release.json",
            "requirements.txt",
        }
        bundle.extractall(tmp_path / "app")

    version = check_output(
        [
            sys.executable,
            "-c",
            "from application import application; "
            "print(application.test_client().get('/health').get_json()['version'])",
        ],
        cwd=tmp_path / "app",
        text=True,
    )
    assert version.strip() == "git-example-1-1"
