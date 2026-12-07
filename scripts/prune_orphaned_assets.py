#!/usr/bin/env python3
"""Prune unreferenced hashed assets, figures, and climate-change snapshots.

Default mode is dry-run; pass --apply to delete orphaned files.
"""

from __future__ import annotations

import argparse
import gzip
import re
from pathlib import Path


def collect_orphans(root: Path) -> list[Path]:
	html = (root / "index.html").read_text(encoding="utf-8")
	orphans: list[Path] = []

	assets_dir = root / "assets"
	active_assets = set(re.findall(r"assets/([A-Za-z0-9._-]+)", html)) | {"atlas-build-manifest.json"}
	for p in sorted(assets_dir.iterdir()):
		if p.is_file() and p.name not in active_assets:
			orphans.append(p)

	figs_dir = root / "figures"
	active_figs = set(re.findall(r"figures/([A-Za-z0-9._-]+)", html))
	for p in sorted(figs_dir.iterdir()):
		if p.is_file() and p.name not in active_figs:
			orphans.append(p)

	cc = root / "climate-change"
	if cc.is_dir():
		keep_cc = {"manifest.json", "explorer.json"}
		seen: set[str] = set()
		queue = list(keep_cc)
		while queue:
			rel = queue.pop()
			if rel in seen:
				continue
			seen.add(rel)
			p = cc / rel
			if not p.exists():
				continue
			if rel.endswith(".json.gz"):
				with gzip.open(p, "rt", encoding="utf-8") as fh:
					txt = fh.read()
			elif rel.endswith(".json"):
				txt = p.read_text(encoding="utf-8")
			else:
				continue
			for ref in re.findall(r"(?:assets/)?climate-[A-Za-z0-9._-]+\.json\.gz", txt):
				if ref not in keep_cc:
					keep_cc.add(ref)
					queue.append(ref)
				if not ref.startswith("assets/") and (cc / "assets" / ref).exists():
					alt = "assets/" + ref
					if alt not in keep_cc:
						keep_cc.add(alt)
						queue.append(alt)
		for p in sorted(cc.rglob("*")):
			if p.is_file() and str(p.relative_to(cc)) not in keep_cc:
				orphans.append(p)

	return orphans


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
	parser.add_argument("--apply", action="store_true", help="Delete orphaned files (default is dry-run)")
	args = parser.parse_args()

	orphans = collect_orphans(args.root)
	total_mb = sum(p.stat().st_size for p in orphans) / 1e6
	if not orphans:
		print("No orphaned assets found.")
		return 0
	for p in orphans:
		print(f"{'DELETE' if args.apply else 'ORPHAN'} {p.relative_to(args.root)}")
		if args.apply:
			p.unlink()
	verb = "Deleted" if args.apply else "Found"
	print(f"{verb} {len(orphans)} orphaned file(s) ({total_mb:.2f} MB).")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
