"""Refresh forecast matches and member counts after extending the ERA5 catalogue.

Stage files on the archive filesystem, then recheck the inputs under the normal
publication lock. Keep the original files in the private staging directory.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import gzip
import json
import os
from pathlib import Path

from .archive import AtlasVerifier, archive_manifest_entry
from .forecast_core import (ManifestLock, atomic_write_json, atomic_write_json_gz,
                            compact_track_payload, iso_z, publish_client_manifests, utc_now)

COLLECTIONS = ("archive", "tigge_archive")


def signature(path):
    info = path.stat()
    return info.st_ino, info.st_size, info.st_mtime_ns


def read_payload(path):
    with gzip.open(path, "rt") as stream:
        return json.load(stream)


def prepare_worker(root, staging, core, since):
    global _root, _staging, _verifier, _since
    _root, _staging, _since = root, staging, since
    _verifier = AtlasVerifier(core)


def needs_match(entry, since, end):
    valid = datetime.fromisoformat(entry["valid_end_utc"].replace("Z", "+00:00"))
    return valid <= end and (valid >= since or entry.get("verification_status") == "pending_catalogue_extension")


def prepare_entry(entry):
    relative = entry["url"]
    sidecar = entry.get("tracks_url") or relative
    refresh = needs_match(entry, _since, datetime.fromisoformat(_verifier.coverage_end.replace("Z", "+00:00")))
    if not refresh and entry.get("members_available") is not None and entry.get("members_expected") is not None:
        return None
    reads = [relative, sidecar] if refresh else [sidecar]
    before = {path: signature(_root / path) for path in reads}
    payload = read_payload(_root / reads[0])
    if (payload["model"]["id"], payload["cycle"]) != (entry["model"], entry["cycle"]):
        raise ValueError(f"Unexpected cycle in {relative}")
    updates = {}
    members = payload.get("members", {})
    for name in ("available", "expected"):
        if members.get(name) is not None:
            updates[f"members_{name}"] = int(members[name])
    writes = []
    if refresh:
        verification = _verifier.verification(payload)
        if verification["status"] == "pending_catalogue_extension":
            raise ValueError(f"Lead axis differs from the index for {relative}")
        if payload.get("verification") != verification:
            payload["verification"] = verification
            atomic_write_json_gz(_staging / "new" / relative, payload)
            writes.append(relative)
            if sidecar != relative:
                atomic_write_json_gz(_staging / "new" / sidecar, compact_track_payload(payload))
                writes.append(sidecar)
        fresh = archive_manifest_entry(payload, relative, sidecar)
        for key in ("verification_status", "verification_labels", "search_text"):
            updates[key] = fresh[key]
    return relative, before, writes, updates


def publish(root, staging, results, verifier):
    with ManifestLock(root):
        manifest = json.loads((root / "manifest.json").read_text())
        current = {r["url"]: r for name in COLLECTIONS for r in manifest.get(name, [])}
        if manifest.get("catalogue_verification", {}).get("coverage_end", "") > verifier.coverage_end:
            raise ValueError("Refusing to shorten catalogue coverage")
        moves = []
        for relative, before, writes, updates in results:
            if relative not in current or any(signature(root / p) != value for p, value in before.items()):
                raise RuntimeError(f"Source changed during staging, retry with a new staging directory: {relative}")
            current[relative].update(updates)
            moves.extend(writes)
        for entry in current.values():
            if (entry.get("verification_status") == "pending_catalogue_extension"
                    and entry["valid_end_utc"] <= verifier.coverage_end):
                raise RuntimeError(f"Eligible forecast arrived during staging, retry the refresh: {entry['url']}")
        manifest["catalogue_verification"] = {
            "version": verifier.catalogue_version, "coverage_start": verifier.coverage_start,
            "coverage_end": verifier.coverage_end,
        }
        manifest["generated_utc"] = iso_z(utc_now())
        restored = []
        for path in ["manifest.json", "archive-manifest.json.gz", "latest-manifest.json.gz", *moves]:
            dest = staging / "previous" / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.link(root / path, dest)
        try:
            for path in moves:
                os.replace(staging / "new" / path, root / path)
                restored.append(path)
            restored.extend(["manifest.json", "archive-manifest.json.gz", "latest-manifest.json.gz"])
            atomic_write_json(root / "manifest.json", manifest)
            publish_client_manifests(root, manifest)
        except BaseException:
            for path in reversed(restored):
                os.replace(staging / "previous" / path, root / path)
            raise
        print(f"Published {len(moves)} updated files, {len(results)} index entries checked", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", type=Path, required=True)
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--staging", type=Path, required=True)
    parser.add_argument("--since", required=True, help="First added or changed UTC track position")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
    if since.tzinfo is None:
        parser.error("--since must include a time zone")
    root = args.archive_root.resolve()
    staging = args.staging.resolve()
    staging.mkdir(mode=0o700, parents=True, exist_ok=False)
    if root in staging.parents or root.stat().st_dev != staging.stat().st_dev:
        parser.error("Use a private staging directory on the same filesystem as the archive")
    manifest = json.loads((root / "manifest.json").read_text())
    entries = [row for key in COLLECTIONS for row in manifest.get(key, [])]
    for row in entries:
        for relative in (row["url"], row.get("tracks_url") or row["url"]):
            if Path(relative).is_absolute() or ".." in Path(relative).parts:
                raise ValueError(f"Invalid archive path {relative}")
    results = []
    with ProcessPoolExecutor(max_workers=args.workers, initializer=prepare_worker,
                             initargs=(root, staging, args.core, since)) as pool:
        for i, value in enumerate(pool.map(prepare_entry, entries, chunksize=12), 1):
            if value:
                results.append(value)
            if i % 1000 == 0:
                print(f"Read {i}/{len(entries)} entries", flush=True)
    print(f"Prepared {sum(bool(r[2]) for r in results)} cycles", flush=True)
    if args.publish:
        publish(root, staging, results, AtlasVerifier(args.core))


if __name__ == "__main__":
    main()
