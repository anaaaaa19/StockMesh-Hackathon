"""Extract, validate, and stratify real grocery images into leak-free train/val/test splits."""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random
import zipfile

from PIL import Image, UnidentifiedImageError

DEFAULT_DATASET_DIR = Path("datasets") / "smartscan"


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _extract_grocerystore_zip(dataset_dir: Path) -> Path:
    zip_path = dataset_dir / "grocerystore.zip"
    target_root = dataset_dir / "grocerystore_raw"
    dataset_root = target_root / "GroceryStoreDataset-master" / "dataset"
    if dataset_root.is_dir() and (dataset_root / "classes.csv").is_file():
        return dataset_root
    if not zip_path.is_file():
        raise RuntimeError(
            f"Missing {zip_path}. Download https://codeload.github.com/marcusklasson/GroceryStoreDataset/zip/refs/heads/master first."
        )
    print(f"Extracting {zip_path} into {target_root} ...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(target_root)
    if not dataset_root.is_dir():
        raise RuntimeError(f"Expected {dataset_root} after extracting {zip_path}")
    return dataset_root


def _is_valid_image(img_path: Path) -> bool:
    try:
        with Image.open(img_path) as im:
            im.verify()
        with Image.open(img_path) as im2:
            w, h = im2.size
        return w >= 16 and h >= 16
    except (UnidentifiedImageError, OSError, ValueError):
        return False


def build_from_grocerystore_and_custom(
    dataset_dir: Path,
    *,
    seed: int = 42,
) -> dict:
    """Use GroceryStoreDataset's official leak-free train/val/test splits + stratified custom folders."""
    gs_root = _extract_grocerystore_zip(dataset_dir)

    coarse_by_id: dict[int, str] = {}
    with (gs_root / "classes.csv").open("r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            coarse_by_id[int(row["Coarse Class ID (int)"])] = row["Coarse Class Name (str)"].strip()

    seen_hashes: set[str] = set()
    skipped: list[dict[str, str]] = []
    raw_splits: dict[str, list[tuple[Path, str]]] = {"train": [], "val": [], "test": []}

    for split_name in ("train", "val", "test"):
        txt_path = gs_root / f"{split_name}.txt"
        for line in txt_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            rel_img, _fine_id, coarse_id = [p.strip() for p in line.split(",")]
            img_path = gs_root / rel_img
            cls_name = coarse_by_id[int(coarse_id)]
            if not img_path.is_file() or not _is_valid_image(img_path):
                skipped.append({"path": str(img_path), "reason": "invalid_or_missing"})
                continue
            digest = _file_md5(img_path)
            if digest in seen_hashes:
                skipped.append({"path": str(img_path), "reason": "duplicate_hash"})
                continue
            seen_hashes.add(digest)
            raw_splits[split_name].append((img_path, cls_name))

    # Merge any shopkeeper custom folders under datasets/smartscan/custom/<class_name>/
    custom_dir = dataset_dir / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    custom_by_cls: dict[str, list[Path]] = defaultdict(list)
    for cls_dir in sorted(p for p in custom_dir.iterdir() if p.is_dir()):
        cls_name = cls_dir.name.strip()
        for img_path in sorted(cls_dir.rglob("*")):
            if img_path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
                continue
            if not _is_valid_image(img_path):
                skipped.append({"path": str(img_path), "reason": "invalid_custom_image"})
                continue
            digest = _file_md5(img_path)
            if digest in seen_hashes:
                skipped.append({"path": str(img_path), "reason": "duplicate_hash"})
                continue
            seen_hashes.add(digest)
            custom_by_cls[cls_name].append(img_path)

    for cls_name, paths in sorted(custom_by_cls.items()):
        if len(paths) < 3:
            raise RuntimeError(f"Custom class {cls_name!r} has only {len(paths)} images (need >= 3).")
        rng.shuffle(paths)
        n = len(paths)
        n_train = max(1, int(round(n * 0.70)))
        n_val = max(1, int(round(n * 0.15)))
        if n_train + n_val >= n:
            n_train = max(1, n - 2)
            n_val = 1
        for p in paths[:n_train]:
            raw_splits["train"].append((p, cls_name))
        for p in paths[n_train : n_train + n_val]:
            raw_splits["val"].append((p, cls_name))
        for p in paths[n_train + n_val :]:
            raw_splits["test"].append((p, cls_name))

    classes = sorted({cls for entries in raw_splits.values() for _, cls in entries})
    cls_to_id = {c: i for i, c in enumerate(classes)}
    per_class: dict[str, dict[str, int]] = {c: {"train": 0, "val": 0, "test": 0} for c in classes}

    splits_out: dict[str, list[dict[str, str | int]]] = {"train": [], "val": [], "test": []}
    for split_name, entries in raw_splits.items():
        for img_path, cls_name in entries:
            try:
                rel = img_path.resolve().relative_to(Path.cwd().resolve()).as_posix()
            except ValueError:
                rel = str(img_path)
            per_class[cls_name][split_name] += 1
            splits_out[split_name].append(
                {"path": rel, "label": cls_name, "label_id": cls_to_id[cls_name]}
            )

    train_paths = {x["path"] for x in splits_out["train"]}
    val_paths = {x["path"] for x in splits_out["val"]}
    test_paths = {x["path"] for x in splits_out["test"]}
    assert not (train_paths & val_paths) and not (train_paths & test_paths) and not (val_paths & test_paths)

    return {
        "seed": seed,
        "source": "GroceryStoreDataset (MIT License) + Custom Kirana Extensions",
        "dataset_root": dataset_dir.as_posix(),
        "classes": classes,
        "num_classes": len(classes),
        "counts": {k: len(v) for k, v in splits_out.items()},
        "per_class_counts": per_class,
        "skipped_count": len(skipped),
        "skipped_sample": skipped[:20],
        "splits": splits_out,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare and validate StockMesh SmartScan visual dataset.")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    manifest = build_from_grocerystore_and_custom(args.dataset_dir, seed=args.seed)
    manifest_path = args.dataset_dir / "splits.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    counts = Counter({k: v for k, v in manifest["counts"].items()})
    print(
        json.dumps(
            {
                "manifest": manifest_path.as_posix(),
                "source": manifest["source"],
                "num_classes": manifest["num_classes"],
                "splits": dict(counts),
                "skipped": manifest["skipped_count"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
