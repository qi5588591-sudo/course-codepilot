"""Creates a credential-free source archive with a manifest, excluding local state."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import zipfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source-only', action='store_true', help='不附带报告和答辩材料')
parser.add_argument('--release', action='store_true', help='只打包公开工程源码，按版本命名，使用发布清单')
args = parser.parse_args()
root=Path(__file__).resolve().parents[1]
include=['backend','extension','sandbox','evaluation','tests','scripts','docs','examples','.github']
skip={'node_modules','__pycache__','.pytest_cache','.vscode-test','out'}
files=[]
for name in include:
    for directory, folders, names in os.walk(root/name):
        folders[:] = [folder for folder in folders if folder not in skip]
        files.extend(Path(directory)/name for name in names)
for name in ['README.md','AGENTS.md','pyproject.toml','requirements.lock.txt','.env.example','.gitignore','.gitattributes','LICENSE','THIRD_PARTY_NOTICES.md']:
    if (root/name).exists():files.append(root/name)
version = json.loads((root/'extension/package.json').read_text(encoding='utf-8'))['version']
for name in (f'course-codepilot-{version}.vsix', f'backend-tests-{version}.xml', f'extension-host-tests-{version}.json',
             f'webview-tests-{version}.json', f'managed-tests-{version}.json', f'quality-{version}.json', 'multilingual-smoke.json', 'live-http-smoke.json', 'VERIFICATION.md',
             'engineering-checks.json'):
    file = root/'artifacts'/name
    if file.is_file(): files.append(file)
if not args.source_only:
    for file in (root/'deliverables').glob('*'):
        if file.suffix in ['.docx','.pptx','.mp4'] and not file.name.startswith('~$'): files.append(file)
(root/'artifacts').mkdir(exist_ok=True)
target=root/'artifacts/codepilot-source.zip'
if args.release:
    target=root/f'artifacts/codepilot-source-{version}.zip'
    files = [root/name for name in (
        'README.md', 'CHANGELOG.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'pyproject.toml',
        'requirements.lock.txt', '.env.example', '.gitignore', '.gitattributes',
        '.github/workflows/checks.yml','extension/.vscodeignore', 'extension/LICENSE',
        'extension/README.md', 'extension/package.json', 'extension/tsconfig.json',
        'extension/pnpm-lock.yaml', 'extension/pnpm-workspace.yaml', 'sandbox/Dockerfile',
        'sandbox/runner.py', 'scripts/build-sandbox.ps1', 'scripts/check.ps1', 'scripts/start.ps1',
        'scripts/package-source.py', 'scripts/package-extension.cjs', 'scripts/ui-check.cjs', 'scripts/verify-release.py',
        'docs/QUICKSTART.md', 'docs/RELEASE.md', 'docs/images/plan-v1.png', 'docs/images/review-v1.png',
        'evaluation/cases.jsonl', 'tests/conftest.py')]
    for pattern in ('backend/*.py', 'evaluation/*.py', 'evaluation/*.cjs', 'tests/test_*.py',
                    'extension/src/*.ts', 'extension/test/*.cjs', 'extension/media/*.js',
                    'extension/media/*.css', 'extension/media/*.svg', 'extension/.vscode/*.json'):
        files.extend(root.glob(pattern))
    for folder in ('evaluation/fixtures','examples'):
        files.extend(p for p in (root/folder).rglob('*') if p.suffix in
                     {'.py','.md','.txt','.cpp','.js','.java'} and not set(p.parts)&skip)
manifest=[]
with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as archive:
    for file in sorted(set(files)):
        relative=file.relative_to(root).as_posix()
        if (args.source_only or args.release) and relative == 'docs/report-template.docx':
            continue
        name = file.name.lower()
        if (file.is_symlink() or not file.resolve().is_relative_to(root) or
                (name.startswith('.env') and relative != '.env.example') or
                name.startswith(('credentials.', 'id_rsa')) or '.sqlite' in name or
                file.suffix.lower() in {'.db','.key','.pem','.p12','.pfx','.log'}):
            continue
        if args.release and relative != '.env.example' and name.startswith('.'):
            if name not in {'.gitignore','.gitattributes','.vscodeignore'}:
                raise ValueError('未授权的隐藏文件 '+relative)
        archive.write(file,'codepilot/'+relative)
        manifest.append({'path':relative,'sha256':hashlib.sha256(file.read_bytes()).hexdigest()})
    archive.writestr('codepilot/MANIFEST.json',json.dumps(manifest,ensure_ascii=False,indent=2))
print(target)
