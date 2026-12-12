import json
from pathlib import Path

from stockmesh.forecasting.models import build_estimators


def _load_estimator(artifact: Path, method: str):
    if method == "random_forest":
        import joblib

        model = joblib.load(artifact)
    elif method == "xgboost":
        from xgboost import XGBRegressor

        model = XGBRegressor()
        model.load_model(artifact)
    else:
        raise ValueError(f"Unsupported persisted model method: {method}")
    if hasattr(model, "n_jobs"):
        model.n_jobs = 1
    return model


def load_selected_model(model_directory: str | Path = "artifacts/models"):
    """Load a local, trusted model artifact and its metadata for inference."""
    directory = Path(model_directory)
    metadata_path = directory / "metadata.json"
    if not metadata_path.exists():
        raise FileNotFoundError(f"Model metadata not found: {metadata_path}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    method = metadata["selected_method"]
    model_file = metadata.get("model_file")
    if method == "moving_average":
        return None, metadata
    if not model_file:
        raise ValueError(f"Selected model {method} has no saved model file")
    artifact = directory / model_file
    if not artifact.is_file():
        raise FileNotFoundError(f"Model artifact not found: {artifact}")
    return _load_estimator(artifact, method), metadata


def load_available_models(model_directory: str | Path = "artifacts/models"):
    """Load all persisted candidate models and metadata for per-group selection."""
    directory = Path(model_directory)
    metadata_path = directory / "metadata.json"
    if not metadata_path.exists():
        return {}, {}
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    models = {}
    model_files = dict(metadata.get("model_files") or {})
    if metadata.get("selected_method") in {"random_forest", "xgboost"} and metadata.get("model_file"):
        model_files.setdefault(metadata["selected_method"], metadata["model_file"])
    for method, filename in model_files.items():
        artifact = directory / filename
        if artifact.is_file():
            models[method] = _load_estimator(artifact, method)
    return models, metadata
