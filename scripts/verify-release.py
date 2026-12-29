"""Compare an independently rebuilt VSIX and verify the engineering source manifest."""

import argparse
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked(path):
    result = {}
    with ZipFile(path) as archive:
        for item in archive.infolist():
            name = item.filename
            file = PurePosixPath(name)
            if (
                file.is_absolute()
                or "\\" in name
                or ".." in file.parts
                or name in result
                or set(file.parts) & {"build", "node_modules", ".git", ".venv", "__pycache__"}
                or file.name.startswith(".env")
                and name != "codepilot/.env.example"
                or file.suffix.lower() in {".db", ".key", ".pem", ".log", ".pfx", ".docx", ".pdf", ".pptx"}
                or ".sqlite" in name
            ):
                raise ValueError(f"Unexpected entry {name}")
            data = archive.read(item)
            if re.search(
                rb"sk-[A-Za-z0-9_-]{24,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|[A-Z]:[\\/]Users[\\/]", data
            ):
                raise ValueError(f"Check private content in {name}")
            result[name] = data
    return result


def main(rebuilt):
    version = json.loads((ROOT / "extension/package.json").read_text(encoding="utf-8"))["version"]
    package = ROOT / f"artifacts/course-codepilot-{version}.vsix"
    source = ROOT / f"artifacts/codepilot-source-{version}.zip"
    if rebuilt.samefile(package):
        raise ValueError("Specify a separate build")
    original = checked(package)
    if original != checked(rebuilt):
        raise ValueError("VSIX contents differ")
    files = checked(source)
    records = json.loads(files.pop("codepilot/MANIFEST.json"))
    expected = {"codepilot/" + r["path"]: r["sha256"] for r in records}
    if len(records) != len(files) or expected != {name: digest(data) for name, data in files.items()}:
        raise ValueError("Invalid source manifest")
    for r in records:
        if digest((ROOT / r["path"]).read_bytes()) != r["sha256"]:
            raise ValueError("Source changed " + r["path"])
    for file in (ROOT / "tests").glob("*.py"):
        if "codepilot/tests/" + file.name not in files:
            raise ValueError("Missing test support " + file.name)
    stage = ROOT / "build" / ("release-b" if version == "1.0.0" else f"release-{version}")
    stage.mkdir(exist_ok=True, parents=True)
    receipt = dict(
        verified=True,
        version=version,
        vsix=digest(package.read_bytes()),
        source=digest(source.read_bytes()),
        vsix_entries=len(original),
        source_files=len(files),
    )
    (stage / "rebuild.json").write_text(json.dumps(receipt, indent=2), encoding="utf8")
    print(json.dumps(receipt))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "rebuilt", type=Path, help="VSIX built from an independent extraction of the source ZIP"
    )
    main(parser.parse_args().rebuilt)
