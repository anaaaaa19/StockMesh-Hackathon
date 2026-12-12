"""Train, evaluate, and export StockMesh SmartScan grocery packaging classifier to ONNX."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import time
from typing import Any

import numpy as np
from PIL import Image
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset
from torchvision import models, transforms

from stockmesh.vision.taxonomy import map_class_to_kirana

DEFAULT_MANIFEST = Path("datasets") / "smartscan" / "splits.json"
DEFAULT_OUTPUT_DIR = Path("artifacts") / "models"
IMAGE_SIZE = 224
IMAGENET_MEAN = [0.485, 0.456, 0.406]
IMAGENET_STD = [0.229, 0.224, 0.225]


class ManifestDataset(Dataset):
    def __init__(self, items: list[dict[str, Any]], transform):
        self.items = items
        self.transform = transform

    def __len__(self) -> int:
        return len(self.items)

    def __getitem__(self, idx: int):
        item = self.items[idx]
        with Image.open(item["path"]) as im:
            rgb = im.convert("RGB")
            tensor = self.transform(rgb)
        return tensor, int(item["label_id"])


def build_model(num_classes: int, pretrained: bool = True) -> nn.Module:
    weights = models.MobileNet_V3_Large_Weights.DEFAULT if pretrained else None
    net = models.mobilenet_v3_large(weights=weights)
    in_features = net.classifier[-1].in_features
    net.classifier[-1] = nn.Linear(in_features, num_classes)
    return net


def evaluate_split(model: nn.Module, loader: DataLoader, device: torch.device, num_classes: int) -> dict[str, Any]:
    model.eval()
    all_logits: list[np.ndarray] = []
    all_targets: list[np.ndarray] = []

    with torch.inference_mode():
        for xb, yb in loader:
            xb = xb.to(device)
            logits = model(xb)
            all_logits.append(logits.cpu().numpy())
            all_targets.append(yb.numpy())

    logits_np = np.concatenate(all_logits, axis=0)
    targets_np = np.concatenate(all_targets, axis=0)
    top1_preds = np.argmax(logits_np, axis=1)
    top1_acc = float(np.mean(top1_preds == targets_np))

    k = min(5, num_classes)
    top_k_idx = np.argsort(logits_np, axis=1)[:, -k:]
    topk_acc = float(np.mean([targets_np[i] in top_k_idx[i] for i in range(len(targets_np))]))

    precision, recall, f1, _ = precision_recall_fscore_support(
        targets_np, top1_preds, average="macro", zero_division=0
    )
    cm = confusion_matrix(targets_np, top1_preds, labels=list(range(num_classes)))

    return {
        "samples": int(len(targets_np)),
        "top1_accuracy": round(top1_acc, 4),
        "top5_accuracy": round(topk_acc, 4),
        "macro_precision": round(float(precision), 4),
        "macro_recall": round(float(recall), 4),
        "macro_f1": round(float(f1), 4),
        "confusion_matrix": cm.tolist(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Train SmartScan packaging classifier on prepared dataset.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--epochs", type=int, default=6)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=3e-4)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    classes: list[str] = manifest["classes"]
    num_classes = len(classes)

    train_tf = transforms.Compose([
        transforms.RandomResizedCrop(IMAGE_SIZE, scale=(0.75, 1.0)),
        transforms.RandomHorizontalFlip(p=0.5),
        transforms.ColorJitter(brightness=0.15, contrast=0.15, saturation=0.15),
        transforms.ToTensor(),
        transforms.Normalize(mean=IMAGENET_MEAN, std=IMAGENET_STD),
    ])
    eval_tf = transforms.Compose([
        transforms.Resize(256),
        transforms.CenterCrop(IMAGE_SIZE),
        transforms.ToTensor(),
        transforms.Normalize(mean=IMAGENET_MEAN, std=IMAGENET_STD),
    ])

    train_ds = ManifestDataset(manifest["splits"]["train"], train_tf)
    val_ds = ManifestDataset(manifest["splits"]["val"], eval_tf)
    test_ds = ManifestDataset(manifest["splits"]["test"], eval_tf)

    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True, num_workers=0)
    val_loader = DataLoader(val_ds, batch_size=args.batch_size, shuffle=False, num_workers=0)
    test_loader = DataLoader(test_ds, batch_size=args.batch_size, shuffle=False, num_workers=0)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = build_model(num_classes, pretrained=True).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, args.epochs))
    criterion = nn.CrossEntropyLoss(label_smoothing=0.05)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    best_ckpt = args.output_dir / "smartscan_classifier_best.pt"
    best_val_acc = -1.0
    history: list[dict[str, float | int]] = []

    print(f"Training MobileNetV3-Large on {len(train_ds)} train / {len(val_ds)} val / {len(test_ds)} test images ({num_classes} classes, device={device})")
    for epoch in range(1, args.epochs + 1):
        model.train()
        running_loss = 0.0
        steps = 0
        for xb, yb in train_loader:
            xb, yb = xb.to(device), yb.to(device)
            optimizer.zero_grad()
            loss = criterion(model(xb), yb)
            loss.backward()
            optimizer.step()
            running_loss += float(loss.item())
            steps += 1
        scheduler.step()

        val_metrics = evaluate_split(model, val_loader, device, num_classes)
        entry = {
            "epoch": epoch,
            "train_loss": round(running_loss / max(1, steps), 4),
            "val_top1_accuracy": val_metrics["top1_accuracy"],
            "val_macro_f1": val_metrics["macro_f1"],
        }
        history.append(entry)
        print(f"Epoch {epoch}/{args.epochs} - loss={entry['train_loss']:.4f} val_top1={entry['val_top1_accuracy']:.4f} val_f1={entry['val_macro_f1']:.4f}")
        if val_metrics["top1_accuracy"] >= best_val_acc:
            best_val_acc = val_metrics["top1_accuracy"]
            torch.save({"model_state": model.state_dict(), "classes": classes}, best_ckpt)

    # Load best validation checkpoint and evaluate once cleanly on held-out test split
    ckpt = torch.load(best_ckpt, map_location=device, weights_only=True)
    model.load_state_dict(ckpt["model_state"])
    model.eval()
    test_metrics = evaluate_split(model, test_loader, device, num_classes)

    # Export to ONNX on CPU and verify ONNX Runtime parity + measure CPU latency
    cpu_model = model.to("cpu").eval()
    dummy = torch.randn(1, 3, IMAGE_SIZE, IMAGE_SIZE, dtype=torch.float32)
    onnx_path = args.output_dir / "smartscan_classifier.onnx"
    torch.onnx.export(
        cpu_model,
        dummy,
        str(onnx_path),
        input_names=["input"],
        output_names=["logits"],
        dynamic_axes={"input": {0: "batch"}, "logits": {0: "batch"}},
        opset_version=18,
    )

    import onnxruntime as ort

    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    with torch.inference_mode():
        pt_out = cpu_model(dummy).numpy()
    ort_out = sess.run(None, {"input": dummy.numpy()})[0]
    max_diff = float(np.max(np.abs(pt_out - ort_out)))

    latencies_ms: list[float] = []
    sample_x = np.random.randn(1, 3, IMAGE_SIZE, IMAGE_SIZE).astype(np.float32)
    for _ in range(15):
        t0 = time.perf_counter()
        sess.run(None, {"input": sample_x})
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    mean_latency_ms = round(float(np.mean(latencies_ms)), 2)

    class_mappings = [map_class_to_kirana(c) for c in classes]
    meta = {
        "model_name": "StockMesh-MobileNetV3-Large-Grocery",
        "model_version": f"v1-{datetime.now(UTC).strftime('%Y%m%d')}",
        "architecture": "mobilenet_v3_large",
        "dataset": manifest.get("source", "GroceryStoreDataset (MIT License) + Custom Kirana Extensions"),
        "onnx_file": onnx_path.name,
        "checkpoint_file": best_ckpt.name,
        "input_size": IMAGE_SIZE,
        "normalization": {"mean": IMAGENET_MEAN, "std": IMAGENET_STD},
        "classes": classes,
        "class_mappings": class_mappings,
        "num_classes": num_classes,
        "splits": manifest["counts"],
        "training_config": {
            "epochs": args.epochs,
            "batch_size": args.batch_size,
            "learning_rate": args.lr,
            "seed": args.seed,
            "trained_on_device": str(device),
        },
        "history": history,
        "test_evaluation": test_metrics,
        "onnx_verification": {
            "max_abs_diff_vs_pytorch": round(max_diff, 6),
            "cpu_mean_latency_ms": mean_latency_ms,
        },
        "trained_at": datetime.now(UTC).isoformat(),
    }
    meta_path = args.output_dir / "smartscan_classifier_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"Saved ONNX classifier to {onnx_path} (test_top1={test_metrics['top1_accuracy']}, latency={mean_latency_ms} ms)")


if __name__ == "__main__":
    main()
