"""Runs inside an isolated disposable container, never on the host."""
import json
from pathlib import Path
import subprocess
import sys

payload = json.load(sys.stdin)
root = Path("/work")


def write(name, source):
    # A second boundary inside the container. Only fresh, relative Python sources.
    parts = name.split("/")
    if (not name.endswith(".py") or "\\" in name or ":" in name or
            any(not part or part.startswith(".") for part in parts)):
        raise ValueError("invalid module path")
    target = root.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as output:
        output.write(source)


write("solution.py", payload["code"])
main = payload.get("main", "solution.py")
if main != "solution.py":
    write(main, payload["code"])
for path, content in payload.get("modules", {}).items():
    write(path, content)
test_name = payload.get("test_path", "test_solution.py")
write(test_name, payload["tests"])
raise SystemExit(subprocess.call([
    sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", str(root / test_name)
]))
