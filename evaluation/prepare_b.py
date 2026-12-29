"""Offline only. Prepare fixed inputs and exercise the extension and the Docker runner."""
import argparse
import asyncio
import hashlib
import json
import subprocess

from backend.config import Settings
from backend.sandbox import DockerSandbox
from evaluation.protocol import (CASES, RESULTS, ROOT, STAGE, basic, contract, projects, read_json,
                                 sha, workflow_input, write_json)


def serialize(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def corpus():
    dataset = (ROOT / "evaluation/cases.jsonl").read_text(encoding="utf-8")
    if CASES != [json.loads(line) for line in dataset.splitlines()] or len(CASES) != 45:
        raise ValueError("题库与生成器不一致")
    return sha(serialize([CASES, basic(), projects()]))


def materialize():
    queries, folders = {}, []
    for key, row in projects().items():
        folder = "workspaces/" + key
        folders.append(dict(name=key, path=folder))
        queries[key] = dict(main=row["main"], goal=row["requirement"])
        for name, content in row["files"].items():
            file = STAGE / folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf-8", newline="\n")
        actual = {p.relative_to(STAGE / folder).as_posix() for p in (STAGE / folder).rglob("*") if p.is_file()}
        if actual != set(row["files"]):
            raise ValueError("非实验文件进入检索区")
    write_json(STAGE / "queries.json", queries)
    write_json(STAGE / "fixtures.code-workspace", dict(folders=folders, settings={"telemetry.telemetryLevel": "off"}))
    with (STAGE / "vscode.log").open("wb") as log:
        subprocess.run(["node", "evaluation/retrieve.cjs"], cwd=ROOT, check=True, timeout=150,
                       stdout=log, stderr=subprocess.STDOUT)
    evidence = review_retrieval()
    write_json(STAGE / "retrieval-review.json", evidence)
    print(serialize(evidence))


def review_retrieval():
    found = read_json(STAGE / "retrieved.json")
    if set(found) != set(projects()):
        raise ValueError("检索案例缺失")
    evidence = {}
    for key, row in projects().items():
        names = []
        for f in found[key]["files"]:
            path = f["path"]
            if (path in [row["test"], row["main"], *names] or path not in row["files"]
                    or f["editable"] or f["fixed"] or f["sandbox"] or f["pinned"]
                    or f["start"] < 1 or not f["content"].strip()
                    or f["content"] != "\n".join(row["files"][path].split("\n")[f["start"] - 1:])):
                raise ValueError("检索片段与实验输入不一致 " + path)
            names.append(path)
        gold = set(row["gold"])
        evidence[key] = {"selected": names, "missing": sorted(gold-set(names)), "extra": sorted(set(names)-gold)}
        if key.startswith("W"):
            _, plan = workflow_input(row, found[key])
            evidence[key]["local_plan"] = plan
    return evidence


def offline_settings():
    return Settings(_env_file=None, api_key="", model="", docker_wsl_distro="Ubuntu",
                    sandbox_image="course-codepilot-sandbox:0.1", execution_timeout=30)


def checks():
    for case in CASES:
        positive = case["kind"] == "generate"
        yield (case["id"], positive, case["reference" if positive else "buggy"], case["tests"], None)
    for key, row in projects().items():
        tests = row["files"][row["test"]]
        yield key + "-original", False, row["files"][row["main"]], tests, contract(row)
        yield key + "-reference", True, row["reference"], tests, contract(row, correct=True)
        if key.startswith("W"):
            yield key + "-main-only", False, row["reference"], tests, contract(row)


async def preflight():
    digest = corpus()
    sandbox = DockerSandbox(offline_settings())
    async def one(label, positive, code, tests, project):
        v = await sandbox.verify(code, tests, project=project)
        expected = v.status == "passed" if positive else (
            (v.status == "failed" and v.exit_code == 1) or (not project and v.status == "syntax_error"))
        return {"label": label, "expected": expected and sha(tests) == v.tests_sha256, **v.model_dump()}
    rows = await asyncio.gather(*(one(*item) for item in checks()))
    write_json(STAGE / "preflight.json", {"evidence": "offline_reference_and_mutants", "corpus": digest, "rows": rows})
    bad = [r["label"] for r in rows if not r["expected"]]
    print(f"离线参考与缺陷验证共 {len(rows)} 项，不符合预期 {bad}")
    if bad:
        raise SystemExit(1)


def fingerprint():
    evidence = read_json(STAGE / "preflight.json")
    digest = corpus()
    if (evidence["corpus"] != digest or len(evidence["rows"]) != 66
            or any(not r["expected"] for r in evidence["rows"])):
        raise ValueError("请先完成容器离线检查")
    paths = [p for pattern in ("backend/*.py", "evaluation/*.py", "evaluation/retrieve.cjs", "sandbox/runner.py",
                               "extension/out/project*.js", "extension/media/project.js", "docs/ACCEPTANCE_B.md")
             for p in ROOT.glob(pattern)]
    paths += [STAGE / "preflight.json", STAGE / "retrieved.json"]
    return {"corpus": digest, "retrieval": review_retrieval(),
            "files": {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
            "tests": {key: sha(tests) for key, _, _, tests, _ in checks()}}


def frozen():
    if read_json(STAGE / "frozen.json") != fingerprint():
        raise ValueError("封版后实验输入或实现已变化，暂停调用")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["retrieve", "preflight", "freeze", "check"])
    phase = parser.parse_args().phase
    if phase != "check" and RESULTS.exists():
        raise SystemExit("已存在正式实验目录，保留原始证据")
    STAGE.mkdir(parents=True, exist_ok=True)
    if phase == "retrieve":
        materialize()
    elif phase == "preflight":
        asyncio.run(preflight())
    elif phase == "freeze":
        write_json(STAGE / "frozen.json", fingerprint())
    else:
        frozen()
