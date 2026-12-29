"""Offline v1 release protocol. No provider calls or user settings."""

import asyncio
import hashlib
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from backend.sandbox import DockerSandbox
from evaluation.prepare_b import offline_settings, serialize
from evaluation.protocol import ROOT, sha, contract, workflow_input, read_json, write_json
from evaluation.release_cases import CASES, FEATURES, PROJECTS, LAST_TEST

VERSION = read_json(ROOT / "extension/package.json")["version"]
BASE = ROOT / f"build/release-{VERSION}"
VSIX = ROOT / f"artifacts/course-codepilot-{VERSION}.vsix"
CORPUS = sha(serialize([CASES, PROJECTS, FEATURES, LAST_TEST]))


def checks():
    for key, row in CASES.items():
        for good in (True, False):
            yield key, good, row["reference" if good else "buggy"], row["tests"], None
    for key, row in PROJECTS.items():
        for main, dep in [(True, True), (False, False)] + (
            [(True, False), (False, True)] if key.startswith("W") else []
        ):
            yield key + f"-{int(main)}{int(dep)}", main and dep, (
                row["reference"] if main else row["files"][row["main"]]
            ), row["files"][row["test"]], contract(row, correct=dep)
    yield "F07", True, "def last_or_none(xs):\n    return xs[-1] if xs else None", LAST_TEST, None
    yield "F07", False, FEATURES["F07"]["code"], LAST_TEST, None


async def preflight():
    sandbox = DockerSandbox(offline_settings())

    async def one(label, positive, code, tests, project):
        v = await sandbox.verify(code, tests, project=project)
        ok = v.status == "passed" if positive else v.status == "failed" and v.exit_code == 1
        return dict(label=label, reference=positive, ok=ok and sha(tests) == v.tests_sha256, **v.model_dump())

    rows = await asyncio.gather(*(one(*c) for c in checks()))
    write_json(BASE / "preflight.json", dict(corpus=CORPUS, rows=rows))
    bad = [r["label"] for r in rows if not r["ok"]]
    print("Reference and mutant checks", len(rows), "unexpected", bad)
    if bad:
        raise SystemExit(1)


def materialize():
    queries, folders = {}, []
    for key, row in PROJECTS.items():
        folder = "workspaces/" + key
        folders.append(dict(name=key, path=folder))
        queries[key] = dict(main=row["main"], goal=row["requirement"])
        for name, content in row["files"].items():
            path = BASE / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        if {
            p.relative_to(BASE / folder).as_posix() for p in (BASE / folder).rglob("*") if p.is_file()
        } != set(row["files"]):
            raise ValueError("Unexpected file in test workspace")
    write_json(BASE / "queries.json", queries)
    write_json(BASE / "features.json", FEATURES)
    write_json(
        BASE / "fixtures.code-workspace", dict(folders=folders, settings={"telemetry.telemetryLevel": "off"})
    )


def audit():
    found = read_json(BASE / "retrieved.json")
    if set(found) != set(PROJECTS):
        raise ValueError("Missing fixture")
    review = {}
    for key, row in PROJECTS.items():
        names = []
        for f in found[key]["files"]:
            path = f["path"]
            if (
                path not in row["gold"]
                or path in names
                or f["content"] != row["files"][path]
                or any(f.get(k) for k in ("sandbox", "editable", "fixed", "pinned"))
            ):
                raise ValueError("Unapproved context " + path)
            names.append(path)
        review[key] = dict(selected=names, missing=sorted(set(row["gold"]) - set(names)))
        if key.startswith("W"):
            _, actions = workflow_input(row, found[key])
            review[key]["local_plan"] = actions
    return review


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fingerprint():
    report = read_json(BASE / "preflight.json")
    if (
        report["corpus"] != CORPUS
        or len(report["rows"]) != len(list(checks()))
        or not all(r["ok"] for r in report["rows"])
    ):
        raise ValueError("Reference preflight required")
    for name, n in [("webview", 85), ("managed", 16), ("extension-host", 48)]:
        if read_json(ROOT / f"artifacts/{name}-tests-{VERSION}.json")["passed"] < n:
            raise ValueError(name)
    suite = ET.parse(ROOT / f"artifacts/backend-tests-{VERSION}.xml").find("testsuite")
    if int(suite.get("tests")) < 391 or any(int(suite.get(k)) for k in ["errors", "failures", "skipped"]):
        raise ValueError("Docker suite required")
    node = (BASE / "node.log").read_text(encoding="utf8")
    if "pass 27" not in node or "fail 0" not in node:
        raise ValueError("Node checks required")
    if (
        read_json(BASE / "offline-host.json")["tasks"] != list(FEATURES)
        or read_json(BASE / "first-run.json")
        != dict(isolated=True, unconfigured=True, storedFixture=True, removed=True, modelCalls=0)
        or read_json(BASE / "features.json") != FEATURES
    ):
        raise ValueError("Installed VSIX required")
    rebuilt = read_json(BASE / "rebuild.json")
    if (
        rebuilt["vsix"] != digest(VSIX)
        or not rebuilt["verified"]
        or rebuilt["source"] != digest(ROOT / f"artifacts/codepilot-source-{VERSION}.zip")
    ):
        raise ValueError("Rebuild comparison required")
    with ZipFile(VSIX) as zipfile:
        for name in zipfile.namelist():
            if (
                name.startswith("extension/out/server/backend/")
                and zipfile.read(name) != (ROOT / name.split("server/")[1]).read_bytes()
            ):
                raise ValueError("Different installed backend")
    paths = [
        p
        for pat in ("backend/*.py", "sandbox/*.py", "evaluation/*.py", "evaluation/*.cjs")
        for p in ROOT.glob(pat)
    ]
    paths += [
        BASE / "features.json",
        BASE / "node.log",
        BASE / "first-run.json",
        BASE / "rebuild.json",
        *ROOT.glob(f"artifacts/*tests-{VERSION}.*"),
        *[p for p in (BASE / f"extensions/course-project.course-codepilot-{VERSION}").rglob("*") if p.is_file()],
        VSIX,
        BASE / "preflight.json",
        BASE / "retrieved.json",
        BASE / "offline-host.json",
    ]
    return dict(
        corpus=CORPUS,
        files={p.relative_to(ROOT).as_posix(): digest(p) for p in paths},
        retrieval=audit(),
        tests={k: sha(t) for k, _, _, t, _ in checks()},
    )


def frozen():
    if read_json(BASE / "freeze.json") != fingerprint():
        raise ValueError("Frozen inputs changed")


if __name__ == "__main__":
    BASE.mkdir(parents=True, exist_ok=True)
    phase = sys.argv[1]
    if phase != "check" and (BASE / "freeze.json").exists():
        raise SystemExit("Already frozen")
    if phase == "fixtures":
        materialize()
    elif phase == "preflight":
        asyncio.run(preflight())
    elif phase == "audit":
        print(audit())
    elif phase == "freeze":
        write_json(BASE / "freeze.json", fingerprint())
        frozen()
    elif phase == "check":
        frozen()
    else:
        raise SystemExit("fixtures | preflight | audit | freeze | check")
