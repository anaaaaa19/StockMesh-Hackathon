"""End-to-end Phase 6 & 7 evaluation report for StockMesh SmartScan visual models."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import io
import json
from pathlib import Path
import random
import time

import numpy as np
from PIL import Image

from stockmesh.vision.runtime import get_vision_runtime


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate loaded SmartScan detector, classifier, OCR, and barcode engines.")
    parser.add_argument("--manifest", type=Path, default=Path("datasets") / "smartscan" / "splits.json")
    parser.add_argument("--max-samples", type=int, default=100)
    parser.add_argument("--output", type=Path, default=Path("artifacts") / "models" / "smartscan_eval_report.json")
    args = parser.parse_args()

    runtime = get_vision_runtime()
    status = runtime.get_status()
    if not status["visual_ai_available"]:
        raise SystemExit(f"Visual AI models not ready: {status['vision_runtime']['message']}")

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    test_items = list(manifest["splits"]["test"])
    rng = random.Random(42)
    rng.shuffle(test_items)
    sample = test_items[: min(args.max_samples, len(test_items))]

    det_latencies: list[float] = []
    clf_latencies: list[float] = []
    det_hits = 0
    top1_hits = 0
    top5_hits = 0

    for item in sample:
        img_bytes = Path(item["path"]).read_bytes()
        det = runtime.detect_objects(img_bytes, score_threshold=0.35)
        det_latencies.append(det["latency_ms"])
        boxes = det.get("detections") or []
        if boxes:
            det_hits += 1
            b0 = boxes[0]["bbox_norm"]
            area = max(0.0, (b0[2] - b0[0]) * (b0[3] - b0[1]))
            clf = runtime.classify_image(img_bytes, bbox_norm=b0 if area >= 0.08 else None)
        else:
            clf = runtime.classify_image(img_bytes)
        clf_latencies.append(clf["latency_ms"])
        preds = [p["raw_class"] for p in (clf.get("top5_predictions") or [])]
        if preds and preds[0] == item["label"]:
            top1_hits += 1
        if item["label"] in preds:
            top5_hits += 1

    # Blank / non-product sanity check
    blank = Image.new("RGB", (320, 240), color=(238, 238, 236))
    buf = io.BytesIO()
    blank.save(buf, format="PNG")
    blank_det = runtime.detect_objects(buf.getvalue(), score_threshold=0.45)

    clf_meta = runtime.classifier_meta or {}
    det_meta = runtime.detector_meta or {}
    report = {
        "evaluated_at": datetime.now(UTC).isoformat(),
        "runtime_status": status["vision_runtime"]["status"],
        "device": status["vision_runtime"]["device"],
        "detector": {
            "model_name": det_meta.get("model_name"),
            "version": det_meta.get("model_version"),
            "sample_detection_rate": round(det_hits / max(1, len(sample)), 4),
            "mean_latency_ms": round(float(np.mean(det_latencies)), 2),
            "blank_image_detections": len(blank_det.get("detections") or []),
        },
        "classifier": {
            "model_name": clf_meta.get("model_name"),
            "version": clf_meta.get("model_version"),
            "full_heldout_test_metrics": clf_meta.get("test_evaluation"),
            "pipeline_e2e_sample_size": len(sample),
            "pipeline_e2e_top1_accuracy": round(top1_hits / max(1, len(sample)), 4),
            "pipeline_e2e_top5_accuracy": round(top5_hits / max(1, len(sample)), 4),
            "mean_latency_ms": round(float(np.mean(clf_latencies)), 2),
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
