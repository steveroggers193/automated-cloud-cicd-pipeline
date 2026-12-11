import json
from pathlib import Path

from flask import Flask, jsonify

application = Flask(__name__)
release_file = Path(__file__).with_name("release.json")
release = (
    json.loads(release_file.read_text(encoding="utf-8"))
    if release_file.is_file()
    else {"version": "local", "commit": "local"}
)


@application.get("/")
def index():
    return {"service": "Cloud CI/CD demo", "version": release["version"]}


@application.get("/health")
def health():
    response = jsonify(status="ok", **release)
    response.headers["Cache-Control"] = "no-store"
    return response
