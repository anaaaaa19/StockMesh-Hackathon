# SmartScan Dataset & Retraining Guide

StockMesh SmartScan uses a two-stage visual recognition pipeline:
1. **Product Detection (`artifacts/models/smartscan_detector/`)** — `is36e/detr-resnet-50-sku110k` (`Apache-2.0`), fine-tuned on retail SKU-110K scenes to localize packaged items with bounding boxes.
2. **Packaging Classification (`artifacts/models/smartscan_classifier.onnx`)** — `MobileNetV3-Large` fine-tuned on the MIT-licensed **GroceryStoreDataset** (`2,640` train / `296` val / `2,485` held-out test photos across 43 grocery classes) + optional shopkeeper custom folders.

## Adding New Products / Custom Indian Kirana Classes

Add class folders containing real `.jpg`/`.png`/`.webp` photos under:

```text
datasets/smartscan/custom/<class_name>/
```

For example:

```text
datasets/smartscan/custom/biscuits/
datasets/smartscan/custom/detergent/
datasets/smartscan/custom/atta/
```

Each class folder requires at least 3 distinct, non-corrupt images (at least 30–50 images per new class recommended for reliable generalization).

## Dataset Validation & Re-Splitting

Run:

```powershell
.\.venv\Scripts\python.exe scripts\prepare_smartscan_dataset.py --validate-only
```

This checks image readability, removes exact duplicate MD5 hashes across splits, and generates leak-free stratified `train` / `val` / `test` splits in `datasets/smartscan/splits.json`.

To download the base Freiburg Groceries dataset from University of Freiburg and merge with `custom/`:

```powershell
.\.venv\Scripts\python.exe scripts\prepare_smartscan_dataset.py
```

## Fine-Tuning & Exporting ONNX Weights

Train the classifier on `train` / `val`, evaluate on held-out `test`, verify PyTorch vs ONNX Runtime parity, and save `artifacts/models/smartscan_classifier.onnx` + metrics:

```powershell
.\.venv\Scripts\python.exe scripts\train_smartscan_classifier.py --epochs 6
```

## Installing Pretrained Retail Object Detector

```powershell
.\.venv\Scripts\python.exe scripts\export_smartscan_detector.py
```

Restart the StockMesh backend (`.\.venv\Scripts\python.exe -m stockmesh.cli serve`) so startup model loading picks up the new weights cleanly.
