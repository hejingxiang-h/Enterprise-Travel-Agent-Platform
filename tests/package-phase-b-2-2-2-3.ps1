# B.2.2.2-3 Permit Command 评审包，独立运行日志目录作为参数。
param([Parameter(Mandatory=$true)][string[]]$EvidenceDirectory)
$ErrorActionPreference='Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
@'
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from tempfile import TemporaryDirectory
from subprocess import check_output
from hashlib import sha256
from difflib import unified_diff
import re
import sys

phase = "PHASE_B_2_2_2_3"
reports = [f"docs/reviews/{phase}_{x}.md" for x in ("PERMIT_COMMAND_REVIEW", "TEST_EVIDENCE")]
changed = [
    *reports, "docs/reviews/HARNESS_ENGINEERING_RISKS.md",
    "backend/migrations/versions/20261203_21_permit_command.py", "backend/migrations/env.py",
    "backend/app/workers/permit_command_models.py", "backend/app/workers/permit_command_repository.py",
    "backend/app/workers/side_effect_models.py",
    "backend/tests/integration/test_permit_command_postgres.py",
    "backend/tests/integration/test_postgresql_engineering_baseline.py",
    "backend/tests/integration/authorization_history_probe.py",
    "backend/tests/unit/test_migrations.py",
    "deploy/compose/provision-relay-roles.sql", "tests/verify-phase-b-2-2-2-1.ps1",
    "tests/package-phase-b-2-2-2-3.ps1",
]
paths = set(map(Path, changed + [
    "AGENTS.md", "backend/AGENTS.md", "backend/app/workers/AGENTS.md", "compose.yaml",
    "backend/alembic.ini", "backend/pyproject.toml", "tests/verify-runtime-security-deployment.ps1",
    "docs/reviews/PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md",
    "docs/reviews/PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md",
    "docs/reviews/PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3.md",
]))
for folder, pattern in (
    ("backend/migrations/versions", "*.py"), ("backend/app/workers", "*.py"),
    ("backend/app/harness", "models.py"), ("backend/tests", "**/*.py"), ("mock_data", "**/*"),
):
    paths.update(p for p in Path(folder).glob(pattern)
                 if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith("."))
for directory in sys.argv[1:]:
    folder = Path(directory)
    assert folder.is_dir() and not folder.is_absolute() and ".." not in folder.parts, directory
    paths.update(p for p in folder.iterdir() if p.suffix in {".log",".xml",".txt",".yaml"})
entries = {p.as_posix(): p.read_bytes() for p in paths}
entries["changed-files.txt"] = ("\n".join(changed)+"\n").encode()
entries["evidence/git-status.txt"] = check_output(["git","status","--short","--branch"])
patch = []
with ZipFile("PHASE_B_2_2_2_2_1_AUTHORIZATION_CLOSURE_REVIEW_PACKAGE.zip") as prior:
    prior_names=set(prior.namelist())
    for name in changed:
        if name in prior_names:
            previous=prior.read(name)
        else:
            try:
                previous=check_output(["git","show",f"HEAD:{name}"],stderr=-3)
            except Exception:
                previous=b""
        patch.extend(unified_diff(previous.decode("utf-8-sig").splitlines(),
                                  entries[name].decode("utf-8-sig").splitlines(),
                                  f"a/{name}" if previous else "/dev/null",f"b/{name}",lineterm=""))
entries["evidence/git-diff.patch"]=("\n".join(patch)+"\n").encode()
entries["README.md"] = ("\n".join(reports) + "\nDiff uses the prior accepted archive where available.\n").encode()
for name,data in entries.items():
    if re.search(rb"-----BEGIN (?:OPENSSH |RSA |EC |ENCRYPTED )?PRIVATE KEY-----|"
                 rb"(?:postgres(?:ql)?(?:\+asyncpg)?|rediss?)://[^/\s:@]*:[a-f0-9]{32}@",data):
        raise ValueError(f"Potential sensitive data: {name}")
manifest={name:sha256(data).hexdigest() for name,data in sorted(entries.items())}
entries["SHA256SUMS.txt"]="".join(f"{digest}  {name}\n" for name,digest in manifest.items()).encode()
target=Path(f"{phase}_PERMIT_COMMAND_REVIEW_PACKAGE.zip")
pending=target.with_suffix(".tmp")
with ZipFile(pending,"w",ZIP_DEFLATED) as z:
    for name,data in sorted(entries.items()):
        z.writestr(name,data)
with ZipFile(pending) as z, TemporaryDirectory() as temporary:
    assert z.testzip() is None and len(z.namelist())==len(entries)
    z.extractall(temporary)
    base=Path(temporary)
    for path,digest in manifest.items():
        assert sha256((base/path).read_bytes()).hexdigest()==digest, path
    assert all((base/name).read_bytes()==Path(name).read_bytes() for name in reports)
pending.replace(target)
print(f"ZIP CRC PASS; SHA-256 {len(manifest)}/{len(manifest)}; reports 2/2")
'@ | backend/.venv/Scripts/python.exe - @EvidenceDirectory
if ($LASTEXITCODE -ne 0) { throw 'Package verification failed' }
} finally { Pop-Location }
