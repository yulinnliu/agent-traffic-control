"""Build an immutable universal testkit wheel and its consumer release record."""
from __future__ import annotations

import argparse
import email
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import zipfile

from atc_testkit import locations


WORKSPACE = Path(__file__).resolve().parents[3]
PACKAGE = WORKSPACE / "adapters/python/atc-testkit"


def source_record(package: Path) -> dict:
    project = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    # The readme goes into the wheel's metadata, so it is a build input like the sources.
    readme = [package / project["readme"]] if "readme" in project else []
    files = [package / "pyproject.toml", *readme, *sorted((package / "src/atc_testkit").rglob("*.py"))]
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(package).as_posix().encode() + b"\0" + path.read_bytes())
    return {
        "managed_by": "agent-traffic-control",
        "source_repository": "yulinnliu/agent-traffic-control",
        "source_path": "adapters/python/atc-testkit",
        "source_sha256": digest.hexdigest(),
        "source_files": [path.relative_to(package).as_posix() for path in files],
    }


def snapshot_source(package: Path, snapshot: Path) -> dict:
    """Copy the canonical build inputs into an isolated source tree."""
    record = source_record(package)
    for relative in record["source_files"]:
        destination = snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((package / relative).read_bytes())
    if source_record(snapshot) != record:
        raise ValueError("canonical source changed while creating the snapshot")
    return record


def validate_wheel(wheel: Path, snapshot: Path) -> None:
    """Require the complete wheel payload to match the canonical source files."""
    expected = {
        path.relative_to(snapshot / "src").as_posix(): path.read_bytes()
        for path in (snapshot / "src/atc_testkit").rglob("*.py")
    }
    with zipfile.ZipFile(wheel) as archive:
        payload = [name for name in archive.namelist()
                   if not name.endswith("/") and not name.split("/", 1)[0].endswith(".dist-info")]
        if len(payload) != len(set(payload)):
            raise ValueError("wheel contains duplicate payload entries")
        missing = expected.keys() - set(payload)
        unexpected = set(payload) - expected.keys()
        if missing or unexpected:
            raise ValueError(f"wheel source mismatch: missing={sorted(missing)}, unexpected={sorted(unexpected)}")
        for name, raw in expected.items():
            if archive.read(name) != raw:
                raise ValueError(f"wheel source mismatch: modified={name}")


def wheel_identity(wheel: Path) -> dict[str, str]:
    """The name and version the built wheel's metadata carries; the package's ``__version__`` sets the version."""
    with zipfile.ZipFile(wheel) as archive:
        metadata, = (name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        message = email.message_from_bytes(archive.read(metadata))
    return {"name": message["Name"], "version": message["Version"]}


def publish_local(path: Path, data: bytes) -> None:
    """Retain identical artifacts and refuse replacement of a released version."""
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"immutable release differs: {path.name}; increment the package version")
        return
    with path.open("xb") as stream:
        stream.write(data)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=WORKSPACE / ".tooling/testkit-dist")
    args = parser.parse_args(argv)
    try:
        locations.enter()
    except locations.Refusal as refusal:
        print(f"{refusal.token} {refusal.detail}", file=sys.stderr)
        return refusal.code
    args.output_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "SOURCE_DATE_EPOCH": "315532800"}
    with tempfile.TemporaryDirectory(prefix="atc-testkit-") as temporary:
        snapshot = Path(temporary) / "source"
        source = snapshot_source(PACKAGE, snapshot)
        output = Path(temporary) / "dist"
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(output), str(snapshot)],
                       env=env, check=True)
        wheel, = output.glob("*.whl")
        validate_wheel(wheel, snapshot)
        if source_record(snapshot) != source:
            raise ValueError("build changed the canonical source snapshot")
        identity = wheel_identity(wheel)
        release = {**identity, **source,
                   "wheel": wheel.name, "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}
        record = (json.dumps(release, indent=2) + "\n").encode()
        # Check both identities before writing either release component.
        destination = args.output_dir / wheel.name
        manifest = args.output_dir / "atc-testkit.json"
        for path, data in ((destination, wheel.read_bytes()), (manifest, record)):
            if path.exists() and path.read_bytes() != data:
                raise ValueError(f"immutable release differs: {path.name}; use a fresh version/output directory")
        publish_local(destination, wheel.read_bytes())
        publish_local(manifest, record)
    print(destination)
    print(manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
