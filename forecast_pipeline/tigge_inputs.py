"""Permanent, private retention of regional TIGGE GRIB inputs.

Staging caches may be removed, but this content-addressed store must not be.
Hard links avoid duplicate storage on the same filesystem; cross-filesystem
retention uses a verified copy. Differing downloads of a cycle coexist.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .forecast_core import ManifestLock


RECEIPT_FIELDS = (
    "job_id", "created_utc", "finished_utc", "result_available_utc",
    "checksum", "checksum_algorithm", "checksum_etag", "checksum_parts", "size",
    "pair_cycles", "pair_checksum", "pair_checksum_algorithm", "pair_size",
)
REQUEST_FIELDS = (
    "class", "date", "expver", "grid", "area", "levtype", "origin", "param",
    "step", "time", "type", "levelist", "number",
)


def archive_root() -> Path:
    configured = os.environ.get("LPS_TIGGE_INPUT_ARCHIVE", "").strip()
    root = Path(configured) if configured else Path(__file__).resolve().parents[1] / ".forecast-inputs" / "tigge"
    root = root.resolve()
    if ".forecast-runs" in root.parts:
        raise ValueError("The permanent TIGGE input archive cannot be inside .forecast-runs")
    return root


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def retain_grib(
    source: Path,
    model: str,
    cycle: str,
    *,
    request: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
    provider: str = "ECMWF ECDS TIGGE archive",
) -> Path:
    """Preserve bytes and non-secret provenance before permitting cache cleanup."""
    if not re.fullmatch(r"tigge-[a-z0-9-]+", model) or not re.fullmatch(r"\d{10}", cycle):
        raise ValueError("Invalid TIGGE model/cycle")
    source = source.resolve(strict=True)
    size = source.stat().st_size
    if not size:
        raise ValueError(f"Cannot retain an empty TIGGE input: {source}")
    digest = sha256(source)
    folder = archive_root() / model / cycle
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{digest}.grib"
    metadata_path = target.with_suffix(".json")
    # Kernel file locks can remain stuck on the JASMIN NFS filesystems.
    # Use the same heartbeat-backed atomic-directory lock as publication.
    with ManifestLock(folder):
        if target.exists():
            if target.stat().st_size != size or sha256(target) != digest:
                raise RuntimeError(f"Retained TIGGE input failed checksum validation: {target}")
        else:
            try:
                os.link(source, target)
            except OSError as error:
                if error.errno not in {errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.EMLINK}:
                    raise
                descriptor, name = tempfile.mkstemp(prefix=".retain-", suffix=".part", dir=folder)
                os.close(descriptor)
                temporary = Path(name)
                try:
                    shutil.copyfile(source, temporary)
                    if temporary.stat().st_size != size or sha256(temporary) != digest:
                        raise RuntimeError(f"TIGGE input changed during retention: {source}")
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
        metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else {
            "schema": "mla-retained-tigge-input-v1",
            "model": model, "cycle": cycle, "sha256": digest, "size_bytes": size,
            "retained_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "provider": provider, "requests": [], "receipts": [],
            "retention": "permanent private research input; not a public atlas asset",
        }
        for key, value, allowed in (("requests", request, REQUEST_FIELDS), ("receipts", receipt, RECEIPT_FIELDS)):
            clean = {field: value[field] for field in allowed if value and field in value}
            if clean and clean not in metadata[key]:
                metadata[key].append(clean)
        temporary = metadata_path.with_name(f".{digest}.{os.getpid()}.json.part")
        try:
            temporary.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
            os.replace(temporary, metadata_path)
        finally:
            temporary.unlink(missing_ok=True)
    return target


def retained_input(model: str, cycle: str, request: dict[str, Any]) -> Path | None:
    """Find a checksum-valid ECDS input covering the requested fields and leads."""
    def values(value: Any) -> set[str]:
        return {str(item) for item in value} if isinstance(value, list) else set(str(value).split("/"))

    for metadata_path in sorted((archive_root() / model / cycle).glob("*.json")):
        metadata = json.loads(metadata_path.read_text())
        matches = any(
            all(
                field in candidate and (
                    values(value).issubset(values(candidate[field]))
                    if field in {"param", "levelist", "levtype", "type", "step"}
                    else value == candidate[field]
                )
                for field, value in request.items()
            ) and ("number" not in candidate or candidate.get("number") == request.get("number"))
            for candidate in metadata.get("requests", [])
        )
        if matches:
            path = metadata_path.with_suffix(".grib")
            if path.is_file() and path.stat().st_size == metadata["size_bytes"] and sha256(path) == metadata["sha256"]:
                return path
    return None


def preserve_staging(run_root: Path) -> list[Path]:
    """Safety gate used before deleting a completed plan's staging directory."""
    run_root = run_root.resolve()
    if archive_root().is_relative_to(run_root):
        raise ValueError("Refusing cleanup: retained TIGGE inputs are within this run root")
    inventory_path = run_root / "ecds-recovery.json"
    inventory = json.loads(inventory_path.read_text()) if inventory_path.exists() else {}
    records = {(item["model"], item["cycle"]): item for item in inventory.get("records", [])}
    output = []
    for source in sorted((run_root / "raw-tigge").glob("*/*/all.grib")):
        model, cycle = source.parent.parent.name, source.parent.name
        record = records.get((model, cycle), {})
        output.append(retain_grib(source, model, cycle, request=record.get("request"), receipt=record))
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, help="preserve all regional GRIB caches in a staging plan")
    parser.add_argument("--file", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--cycle")
    args = parser.parse_args()
    if args.run_root and not args.file:
        paths = preserve_staging(args.run_root)
        print(f"Retained {len(paths)} TIGGE input(s) under {archive_root()}")
    elif args.file and args.model and args.cycle and not args.run_root:
        print(retain_grib(args.file, args.model, args.cycle))
    else:
        parser.error("provide --run-root, or --file with --model and --cycle")


if __name__ == "__main__":
    main()
