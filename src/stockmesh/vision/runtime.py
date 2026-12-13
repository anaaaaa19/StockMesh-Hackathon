"""Singleton Visual AI Runtime for StockMesh SmartScan.

Loads all trained models ONCE at backend startup (or lazily on first call in isolated
test environments) and reuses them across requests on CPU or GPU:
1. Object Detector: Apache-2.0 DETR ResNet-50 SKU-110K (artifacts/models/smartscan_detector)
2. Grocery Packaging Classifier: MobileNetV3-Large ONNX (artifacts/models/smartscan_classifier.onnx)
3. Image OCR: RapidOCR ONNXRuntime (Apache-2.0 PP-OCR models)
4. Barcode Decoder: ZXing-C++ multi-format 1D/2D reader
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

import cv2
import numpy as np
from PIL import Image

from stockmesh.vision.taxonomy import map_class_to_kirana

ARTIFACTS_MODEL_DIR = Path("artifacts") / "models"
DEFAULT_CLASSIFIER_ONNX = ARTIFACTS_MODEL_DIR / "smartscan_classifier.onnx"
DEFAULT_CLASSIFIER_META = ARTIFACTS_MODEL_DIR / "smartscan_classifier_meta.json"
DEFAULT_DETECTOR_DIR = ARTIFACTS_MODEL_DIR / "smartscan_detector"
DEFAULT_DETECTOR_META = DEFAULT_DETECTOR_DIR / "smartscan_detector_meta.json"


def _bbox_iou(a: list[float], b: list[float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, (ax2 - ax1) * (ay2 - ay1))
    area_b = max(1e-6, (bx2 - bx1) * (by2 - by1))
    return inter / max(1e-6, area_a + area_b - inter)


def _nms_detections(detections: list[dict[str, Any]], iou_threshold: float = 0.55) -> list[dict[str, Any]]:
    ordered = sorted(detections, key=lambda d: float(d["confidence"]), reverse=True)
    kept: list[dict[str, Any]] = []
    for det in ordered:
        if any(_bbox_iou(det["bbox_norm"], prev["bbox_norm"]) > iou_threshold for prev in kept):
            continue
        kept.append(det)
    for idx, det in enumerate(kept):
        det["index"] = idx
    return kept


class SmartScanVisionRuntime:
    """Thread-safe holder for detector, classifier, OCR, and barcode engines."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._initialized = False

        self.device_label = "cpu"
        self.ort_providers: list[str] = ["CPUExecutionProvider"]

        self.detector_processor = None
        self.detector_model = None
        self.detector_meta: dict[str, Any] = {}
        self.detector_error: str | None = None

        self.classifier_session = None
        self.classifier_meta: dict[str, Any] = {}
        self.classifier_error: str | None = None

        self.ocr_engine = None
        self.ocr_error: str | None = None

        self.barcode_available = False
        self.barcode_error: str | None = None

    def _detect_paths(self) -> tuple[Path, Path, Path, Path]:
        clf_onnx = Path(os.environ.get("STOCKMESH_SMARTSCAN_CLASSIFIER_PATH", str(DEFAULT_CLASSIFIER_ONNX)))
        clf_meta = clf_onnx.with_name("smartscan_classifier_meta.json")
        if not clf_meta.is_file() and DEFAULT_CLASSIFIER_META.is_file():
            clf_meta = DEFAULT_CLASSIFIER_META
        det_dir = Path(os.environ.get("STOCKMESH_SMARTSCAN_DETECTOR_DIR", str(DEFAULT_DETECTOR_DIR)))
        det_meta = det_dir / "smartscan_detector_meta.json"
        return det_dir, det_meta, clf_onnx, clf_meta

    def initialize(self, force: bool = False) -> None:
        with self._lock:
            if self._initialized and not force:
                return

            det_dir, det_meta_path, clf_onnx_path, clf_meta_path = self._detect_paths()

            # Check Execution Providers / Accelerator
            try:
                import onnxruntime as ort

                available_eps = ort.get_available_providers()
                self.ort_providers = (
                    ["CUDAExecutionProvider", "CPUExecutionProvider"]
                    if "CUDAExecutionProvider" in available_eps
                    else ["CPUExecutionProvider"]
                )
            except Exception:
                self.ort_providers = ["CPUExecutionProvider"]

            # 1. Load Object Detector once
            self.detector_processor = None
            self.detector_model = None
            self.detector_error = None
            self.detector_meta = {}
            if det_dir.is_dir() and (det_dir / "config.json").is_file() and (det_dir / "model.safetensors").is_file():
                try:
                    import torch
                    from transformers import AutoImageProcessor, DetrForObjectDetection

                    if torch.cuda.is_available():
                        self.device_label = "cuda"
                    self.detector_processor = AutoImageProcessor.from_pretrained(str(det_dir), local_files_only=True)
                    self.detector_model = DetrForObjectDetection.from_pretrained(str(det_dir), local_files_only=True)
                    self.detector_model.to(self.device_label).eval()
                    if det_meta_path.is_file():
                        self.detector_meta = json.loads(det_meta_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    self.detector_error = f"Detector failed to load: {exc}"
            else:
                self.detector_error = f"Detector weights missing in {det_dir}"

            # 2. Load Grocery Packaging Classifier ONNX once
            self.classifier_session = None
            self.classifier_error = None
            self.classifier_meta = {}
            if clf_onnx_path.is_file() and clf_meta_path.is_file():
                try:
                    import onnxruntime as ort

                    self.classifier_meta = json.loads(clf_meta_path.read_text(encoding="utf-8"))
                    self.classifier_session = ort.InferenceSession(str(clf_onnx_path), providers=self.ort_providers)
                except Exception as exc:
                    self.classifier_error = f"Classifier failed to load: {exc}"
            else:
                self.classifier_error = f"Classifier weights missing at {clf_onnx_path}"

            # 3. Load RapidOCR ONNX once
            self.ocr_engine = None
            self.ocr_error = None
            try:
                from rapidocr_onnxruntime import RapidOCR

                self.ocr_engine = RapidOCR()
            except Exception as exc:
                self.ocr_error = f"OCR runtime failed to load: {exc}"

            # 4. Verify ZXing-C++ Barcode Reader
            try:
                import zxingcpp  # noqa: F401

                self.barcode_available = True
                self.barcode_error = None
            except Exception as exc:
                self.barcode_available = False
                self.barcode_error = f"Barcode decoder unavailable: {exc}"

            self._initialized = True

    def get_status(self) -> dict[str, Any]:
        self.initialize()
        det_ready = self.detector_model is not None and self.detector_error is None
        clf_ready = self.classifier_session is not None and self.classifier_error is None
        ocr_ready = self.ocr_engine is not None and self.ocr_error is None
        visual_ready = det_ready and clf_ready

        if visual_ready:
            status = "ready"
            message = (
                f"Visual AI Active: {self.detector_meta.get('model_name', 'detr-resnet-50-sku110k')} + "
                f"{self.classifier_meta.get('model_name', 'MobileNetV3-Large Grocery Classifier')} "
                f"running on {self.device_label.upper()}."
            )
        elif clf_ready or det_ready:
            status = "partial"
            message = "; ".join(err for err in [self.detector_error, self.classifier_error] if err)
        elif all(
            error and "weights missing" in error.casefold()
            for error in (self.detector_error, self.classifier_error)
        ):
            status = "runtime_missing"
            message = "; ".join(err for err in [self.detector_error, self.classifier_error] if err)
        else:
            status = "error"
            message = "; ".join(err for err in [self.detector_error, self.classifier_error] if err) or "Visual models failed to load."

        return {
            "visual_ai_available": visual_ready,
            "vision_runtime": {
                "configured": visual_ready,
                "status": status,
                "device": self.device_label,
                "accelerator_providers": self.ort_providers,
                "detector": {
                    "ready": det_ready,
                    "model_name": self.detector_meta.get("model_name", "detr-resnet-50-sku110k"),
                    "model_version": self.detector_meta.get("model_version", "v1-sku110k"),
                    "license": self.detector_meta.get("license", "apache-2.0"),
                    "error": self.detector_error,
                },
                "classifier": {
                    "ready": clf_ready,
                    "model_name": self.classifier_meta.get("model_name", "StockMesh-MobileNetV3-Large-Grocery"),
                    "model_version": self.classifier_meta.get("model_version", "v1"),
                    "num_classes": self.classifier_meta.get("num_classes", 0),
                    "classes": self.classifier_meta.get("classes", []),
                    "test_evaluation": self.classifier_meta.get("test_evaluation"),
                    "onnx_verification": self.classifier_meta.get("onnx_verification"),
                    "error": self.classifier_error,
                },
                "message": message,
            },
            "ocr_runtime": {
                "backend_ocr_installed": ocr_ready,
                "engine": "RapidOCR (ONNX PP-OCR)",
                "context_parser_ready": True,
                "error": self.ocr_error,
                "message": "Neural packaging OCR (RapidOCR) active." if ocr_ready else (self.ocr_error or "OCR unavailable."),
            },
            "barcode_runtime": {
                "backend_decoder_ready": self.barcode_available,
                "engine": "ZXing-C++ (EAN-13 / EAN-8 / UPC / Code-128 / QR)",
                "backend_catalog_lookup_ready": True,
                "browser_live_barcode_supported": True,
                "error": self.barcode_error,
            },
        }

    def detect_objects(self, image_bytes: bytes, *, score_threshold: float = 0.45) -> dict[str, Any]:
        self.initialize()
        if self.detector_model is None or self.detector_processor is None:
            return {"status": "unavailable", "error": self.detector_error, "detections": [], "latency_ms": 0.0}

        import torch

        t0 = time.perf_counter()
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size

        inputs = self.detector_processor(images=rgb, return_tensors="pt")
        inputs = {k: v.to(self.device_label) for k, v in inputs.items()}
        with torch.inference_mode():
            outputs = self.detector_model(**inputs)

        target_sizes = torch.tensor([[h, w]], device=outputs.logits.device)
        raw = self.detector_processor.post_process_object_detection(
            outputs, threshold=score_threshold, target_sizes=target_sizes
        )[0]

        detections: list[dict[str, Any]] = []
        id2label = getattr(self.detector_model.config, "id2label", {1: "SKU Item"})
        for score, label_id, box in zip(raw["scores"], raw["labels"], raw["boxes"]):
            x1, y1, x2, y2 = [float(v) for v in box.tolist()]
            nx1 = max(0.0, min(1.0, x1 / max(1, w)))
            ny1 = max(0.0, min(1.0, y1 / max(1, h)))
            nx2 = max(0.0, min(1.0, x2 / max(1, w)))
            ny2 = max(0.0, min(1.0, y2 / max(1, h)))
            if (nx2 - nx1) < 0.04 or (ny2 - ny1) < 0.04:
                continue
            cls_name = str(id2label.get(int(label_id), "SKU Item"))
            detections.append(
                {
                    "index": len(detections),
                    "label": cls_name,
                    "category": "packaged_product",
                    "confidence": round(float(score), 4),
                    "bbox_norm": [round(nx1, 4), round(ny1, 4), round(nx2, 4), round(ny2, 4)],
                    "bbox_px": [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)],
                }
            )

        deduped = _nms_detections(detections[:25], iou_threshold=0.55)[:10]
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "status": "ok",
            "model": self.detector_meta.get("model_name", "detr-resnet-50-sku110k"),
            "detections": deduped,
            "latency_ms": latency_ms,
        }

    def _preprocess_for_classifier(self, rgb_image: Image.Image) -> np.ndarray:
        target = int(self.classifier_meta.get("input_size", 224))
        resize_short = int(round(target * 256 / 224))
        w, h = rgb_image.size
        if w < h:
            nw, nh = resize_short, int(round(h * resize_short / max(1, w)))
        else:
            nh, nw = resize_short, int(round(w * resize_short / max(1, h)))
        resized = rgb_image.resize((max(target, nw), max(target, nh)), Image.Resampling.BILINEAR)
        rw, rh = resized.size
        left = (rw - target) // 2
        top = (rh - target) // 2
        cropped = resized.crop((left, top, left + target, top + target))

        arr = np.asarray(cropped, dtype=np.float32) / 255.0
        norm = self.classifier_meta.get("normalization") or {}
        mean = np.asarray(norm.get("mean", [0.485, 0.456, 0.406]), dtype=np.float32)
        std = np.asarray(norm.get("std", [0.229, 0.224, 0.225]), dtype=np.float32)
        arr = (arr - mean) / std
        return arr.transpose(2, 0, 1)[None, ...].astype(np.float32)

    def classify_image(
        self,
        image_bytes: bytes,
        *,
        bbox_norm: list[float] | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        if self.classifier_session is None:
            return {"status": "unavailable", "error": self.classifier_error, "predictions": [], "latency_ms": 0.0}

        t0 = time.perf_counter()
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            if bbox_norm and len(bbox_norm) == 4:
                x1, y1, x2, y2 = bbox_norm
                pad_x = 0.04 * (x2 - x1)
                pad_y = 0.04 * (y2 - y1)
                crop_box = (
                    max(0, int((x1 - pad_x) * w)),
                    max(0, int((y1 - pad_y) * h)),
                    min(w, int((x2 + pad_x) * w)),
                    min(h, int((y2 + pad_y) * h)),
                )
                if crop_box[2] - crop_box[0] >= 16 and crop_box[3] - crop_box[1] >= 16:
                    rgb = rgb.crop(crop_box)

        tensor = self._preprocess_for_classifier(rgb)
        input_name = self.classifier_session.get_inputs()[0].name
        logits = self.classifier_session.run(None, {input_name: tensor})[0][0]

        shifted = logits - np.max(logits)
        probs = np.exp(shifted) / np.sum(np.exp(shifted))
        classes: list[str] = self.classifier_meta.get("classes", [])
        top_indices = np.argsort(probs)[::-1][:5]

        predictions = []
        for idx in top_indices:
            raw_cls = classes[int(idx)] if int(idx) < len(classes) else f"class_{int(idx)}"
            mapped = map_class_to_kirana(raw_cls)
            predictions.append(
                {
                    "raw_class": raw_cls,
                    "kirana_category": mapped["category"],
                    "display_label": mapped["display_label"],
                    "suggested_unit": mapped["suggested_unit"],
                    "confidence": round(float(probs[int(idx)]), 4),
                }
            )

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        top = predictions[0] if predictions else None
        return {
            "status": "ok",
            "model": self.classifier_meta.get("model_name", "StockMesh-MobileNetV3-Large-Grocery"),
            "top_prediction": top,
            "top5_predictions": predictions,
            "latency_ms": latency_ms,
        }

    def extract_ocr(self, image_bytes: bytes, *, crops_norm: list[list[float]] | None = None) -> dict[str, Any]:
        self.initialize()
        if self.ocr_engine is None:
            return {"status": "unavailable", "error": self.ocr_error, "lines": [], "full_text": "", "latency_ms": 0.0}

        t0 = time.perf_counter()
        np_buf = np.frombuffer(image_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(np_buf, cv2.IMREAD_COLOR)
        if bgr is None:
            return {"status": "error", "error": "Failed to decode image for OCR", "lines": [], "full_text": "", "latency_ms": 0.0}

        regions: list[np.ndarray] = [bgr]
        h, w = bgr.shape[:2]
        for box in (crops_norm or [])[:3]:
            if len(box) != 4:
                continue
            x1 = max(0, int(box[0] * w))
            y1 = max(0, int(box[1] * h))
            x2 = min(w, int(box[2] * w))
            y2 = min(h, int(box[3] * h))
            if (x2 - x1) >= 32 and (y2 - y1) >= 32:
                regions.append(bgr[y1:y2, x1:x2])

        seen: dict[str, float] = {}
        ordered_lines: list[dict[str, Any]] = []
        for idx, region in enumerate(regions):
            result, _ = self.ocr_engine(region)
            # Retry vertical label orientations once if upright full frame yielded nothing
            if not result and idx == 0:
                for rot_code in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
                    rotated = cv2.rotate(region, rot_code)
                    result, _ = self.ocr_engine(rotated)
                    if result:
                        break
            for item in result or []:
                if len(item) < 3:
                    continue
                txt = str(item[1]).strip()
                conf = float(item[2])
                if not txt or conf < 0.35:
                    continue
                key = txt.lower()
                if key not in seen or conf > seen[key]:
                    seen[key] = conf
                    ordered_lines.append({"text": txt, "confidence": round(conf, 3)})

        # Deduplicate keeping highest confidence copy of normalized line
        deduped: list[dict[str, Any]] = []
        emitted: set[str] = set()
        for entry in ordered_lines:
            k = entry["text"].lower()
            if k in emitted:
                continue
            emitted.add(k)
            deduped.append(entry)

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "status": "ok",
            "engine": "RapidOCR",
            "lines": deduped,
            "full_text": "\n".join(item["text"] for item in deduped),
            "latency_ms": latency_ms,
        }

    def decode_barcodes(self, image_bytes: bytes, *, crops_norm: list[list[float]] | None = None) -> dict[str, Any]:
        self.initialize()
        if not self.barcode_available:
            return {"status": "unavailable", "error": self.barcode_error, "barcodes": [], "latency_ms": 0.0}

        import zxingcpp

        t0 = time.perf_counter()
        np_buf = np.frombuffer(image_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(np_buf, cv2.IMREAD_COLOR)
        if bgr is None:
            return {"status": "error", "error": "Failed to decode image for barcode", "barcodes": [], "latency_ms": 0.0}

        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        candidates: list[np.ndarray] = [gray, clahe]
        h, w = gray.shape[:2]
        for box in (crops_norm or [])[:3]:
            if len(box) != 4:
                continue
            x1 = max(0, int(box[0] * w))
            y1 = max(0, int(box[1] * h))
            x2 = min(w, int(box[2] * w))
            y2 = min(h, int(box[3] * h))
            if (x2 - x1) >= 40 and (y2 - y1) >= 24:
                candidates.append(gray[y1:y2, x1:x2])

        found: list[dict[str, Any]] = []
        seen_vals: set[str] = set()
        for mat in candidates:
            for hit in zxingcpp.read_barcodes(mat):
                val = (hit.text or "").strip()
                if not val or val in seen_vals:
                    continue
                seen_vals.add(val)
                found.append({"value": val, "format": str(hit.format).split(".")[-1]})
            if found:
                break

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {"status": "ok", "barcodes": found, "latency_ms": latency_ms}


_REGISTRY = SmartScanVisionRuntime()


def get_vision_runtime() -> SmartScanVisionRuntime:
    return _REGISTRY


def preload_vision_models() -> dict[str, Any]:
    _REGISTRY.initialize()
    return _REGISTRY.get_status()
