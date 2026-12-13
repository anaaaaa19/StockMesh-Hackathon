# StockMesh SmartScan — Visual AI Setup, Architecture & Training Guide

StockMesh SmartScan provides end-to-end camera and photo-based retail product recognition integrated directly with shopkeeper confirmation, RapidOCR label extraction, ZXing barcode decoding, and StockMesh's idempotent inventory ledger.

## 1. Visual Recognition Pipeline

1. **Image Preprocessing & Quality Check (`_validate_and_inspect_image`):** Validates size (`<= 10 MB`) and image format (`PNG`, `JPEG`, `WebP`, `BMP`), checks brightness, contrast, resolution, and blur before running inference.
2. **Retail Object Detection (`is36e/detr-resnet-50-sku110k`, Apache-2.0):** Localizes single or multiple packaged grocery products in counter/shelf images with bounding boxes and detection scores. Loaded once during FastAPI startup (`artifacts/models/smartscan_detector/`).
3. **Grocery Packaging Classification (`StockMesh-MobileNetV3-Large-Grocery` ONNX):** Crops each detected bounding box and classifies it across 25 fine-grained grocery packaging classes mapped into StockMesh kirana categories (`artifacts/models/smartscan_classifier.onnx`).
4. **Neural OCR & Context Parser (`RapidOCR` ONNX + Indian packaging rules):** Reads packaging text straight from the full image and product crops, extracting context-validated `MRP` (requiring `MRP`/`Rs.`/`₹` context), net weight/size, expiry date, and batch number.
5. **Barcode Decoding (`ZXing-C++` + browser `BarcodeDetector`):** Decodes `EAN-13`, `EAN-8`, `UPC-A`, `UPC-E`, `Code-128`, and `QR` barcodes directly from captured photos or live frames.
6. **Shop Catalog Matching & Uncertainty Honesty:** Matches barcodes and OCR text against `shop_products` and `canonical_products` cleanly. Whenever category is recognized visually without an exact catalog/barcode match, brand and variant explicitly stay marked `Not confirmed` so the shopkeeper reviews and confirms before saving.

## 2. Installing Dependencies

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,vision]"
```

## 3. Installing Pretrained Detector & Training the Classifier

1. Install and benchmark the retail SKU object detector:

```powershell
.\.venv\Scripts\python.exe scripts\export_smartscan_detector.py
```

2. Download/prepare the MIT-licensed **GroceryStoreDataset** (5,421 smartphone-captured retail photos across 43 grocery classes; `datasets/smartscan/grocerystore.zip`) or add custom Indian kirana product photos under `datasets/smartscan/custom/<class_name>/`:

```powershell
.\.venv\Scripts\python.exe scripts\prepare_smartscan_dataset.py
```

3. Fine-tune `MobileNetV3-Large`, evaluate held-out test metrics, verify ONNX Runtime parity, and save `artifacts/models/smartscan_classifier.onnx`:

```powershell
.\.venv\Scripts\python.exe scripts\train_smartscan_classifier.py --epochs 6
```

4. Run the end-to-end visual pipeline benchmark:

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_smartscan.py
```

## 4. API Endpoints

- `GET /api/smartscan/status` — Live readiness of detector, classifier, OCR, barcode engines, model versions, and execution provider (`cpu` / `cuda`).
- `POST /api/smartscan/detect` — Object localization + per-box category scores (`multipart/form-data` `file`).
- `POST /api/smartscan/classify` — Crop or whole-image packaging classification with Top-5 scores.
- `POST /api/smartscan/ocr` — RapidOCR text lines + parsed MRP, weight, expiry, and batch clues.
- `POST /api/smartscan/barcode` — ZXing-C++ barcode decoding + shop inventory/catalog lookup.
- `POST /api/smartscan/confirm` — Atomic inventory stock addition or new SKU creation.
- Shop-scoped equivalents remain active under `/shops/{shop_id}/kirana/smartscan/{status,analyze,confirm,feedback}`.
