"""Download, verify, and benchmark StockMesh SmartScan retail object detector locally."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import time

from huggingface_hub import snapshot_download
import numpy as np
from PIL import Image, ImageDraw
import torch
from transformers import AutoImageProcessor, DetrForObjectDetection

DETECTOR_REPO_ID = "is36e/detr-resnet-50-sku110k"
DEFAULT_DETECTOR_DIR = Path("artifacts") / "models" / "smartscan_detector"


def main() -> None:
    parser = argparse.ArgumentParser(description="Install & benchmark local retail SKU detector for SmartScan.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_DETECTOR_DIR)
    parser.add_argument("--export-onnx", action="store_true", help="Also attempt ONNX export alongside SafeTensors.")
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {DETECTOR_REPO_ID} (Apache-2.0) into {args.output_dir} ...")
    snapshot_download(
        repo_id=DETECTOR_REPO_ID,
        local_dir=str(args.output_dir),
        allow_patterns=["config.json", "model.safetensors", "preprocessor_config.json"],
    )

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    processor = AutoImageProcessor.from_pretrained(str(args.output_dir), local_files_only=True)
    model = DetrForObjectDetection.from_pretrained(str(args.output_dir), local_files_only=True).to(device).eval()

    # Smoke-test inference & measure latency on a synthetic multi-item RGB image
    img = Image.new("RGB", (640, 480), color=(240, 238, 232))
    draw = ImageDraw.Draw(img)
    draw.rectangle([70, 90, 250, 390], fill=(210, 80, 45), outline=(40, 40, 40), width=4)
    draw.rectangle([360, 110, 560, 380], fill=(35, 110, 175), outline=(40, 40, 40), width=4)

    latencies_ms: list[float] = []
    for _ in range(5):
        inputs = processor(images=img, return_tensors="pt")
        inputs = {k: v.to(device) for k, v in inputs.items()}
        t0 = time.perf_counter()
        with torch.inference_mode():
            outputs = model(**inputs)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    onnx_exported = False
    onnx_file = args.output_dir / "detector.onnx"
    if args.export_onnx:
        try:
            inputs = processor(images=img.resize((640, 640)), return_tensors="pt")
            pixel_values = inputs["pixel_values"].to("cpu")
            pixel_mask = inputs["pixel_mask"].to("cpu")
            cpu_model = model.to("cpu").eval()
            torch.onnx.export(
                cpu_model,
                (pixel_values, pixel_mask),
                str(onnx_file),
                input_names=["pixel_values", "pixel_mask"],
                output_names=["logits", "pred_boxes"],
                dynamic_axes={
                    "pixel_values": {0: "batch", 2: "height", 3: "width"},
                    "pixel_mask": {0: "batch", 1: "height", 2: "width"},
                    "logits": {0: "batch"},
                    "pred_boxes": {0: "batch"},
                },
                opset_version=17,
            )
            onnx_exported = onnx_file.is_file()
        except Exception as exc:
            print(f"Optional DETR ONNX export skipped cleanly ({exc}); using SafeTensors runtime.")

    target_sizes = torch.tensor([img.size[::-1]], device=outputs.logits.device)
    results = processor.post_process_object_detection(outputs, threshold=0.35, target_sizes=target_sizes)[0]

    meta = {
        "model_name": "detr-resnet-50-sku110k",
        "source_repo": DETECTOR_REPO_ID,
        "license": "apache-2.0",
        "model_version": "v1-sku110k",
        "architecture": "DetrForObjectDetection (ResNet-50 + Transformer)",
        "classes": list(model.config.id2label.values()),
        "runtime_backend": "onnxruntime" if onnx_exported else "pytorch_safetensors",
        "onnx_file": onnx_file.name if onnx_exported else None,
        "mean_inference_latency_ms": round(float(np.mean(latencies_ms)), 2),
        "smoke_detections": int(len(results["scores"])),
        "device_tested": str(device),
        "installed_at": datetime.now(UTC).isoformat(),
    }
    meta_path = args.output_dir / "smartscan_detector_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
