import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
APPLICATION_FILES = ("application.py", "Procfile", "requirements.txt")


def package(output: Path, version: str, commit: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        for name in APPLICATION_FILES:
            bundle.writestr(name, (ROOT / name).read_bytes())
        bundle.writestr("release.json", json.dumps({"version": version, "commit": commit}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build an Elastic Beanstalk source bundle.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    package(args.output, args.version, args.commit)
