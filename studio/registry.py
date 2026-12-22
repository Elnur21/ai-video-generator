"""Model versions: models/<audios|videos>/<name>/v001, v002, ... A version exists only if it was an improvement."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .common import COMFY_ROOT, KINDS, MODELS, now, read_json, write_json


def versions(kind: str, name: str) -> list[dict[str, Any]]:
    folder = MODELS / kind / name
    found = []
    for path in sorted(folder.glob("v[0-9][0-9][0-9]")):
        meta = read_json(path / "meta.json")
        if meta is not None:
            found.append({**meta, "version": path.name})
    return found


def list_models(kind: str) -> list[dict[str, Any]]:
    folder = MODELS / kind
    if not folder.is_dir():
        return []
    models = [{"name": path.name, "versions": versions(kind, path.name)} for path in sorted(folder.iterdir()) if path.is_dir()]
    return [model for model in models if model["versions"]]


def all_models() -> dict[str, list[dict[str, Any]]]:
    return {kind: list_models(kind) for kind in KINDS}


def latest_dir(kind: str, name: str) -> Path | None:
    found = versions(kind, name)
    return MODELS / kind / name / found[-1]["version"] if found else None


def version_dir(kind: str, name: str, version: str) -> Path:
    if kind not in KINDS or not any(item["version"] == version for item in versions(kind, name)):
        raise ValueError(f"Unknown model version: {name} {version}")
    return MODELS / kind / name / version


def publish(kind: str, name: str, source: Path, meta: dict[str, Any]) -> str:
    """Move a finished candidate folder into the registry as the next version."""
    folder = MODELS / kind / name
    folder.mkdir(parents=True, exist_ok=True)
    numbers = [int(path.name[1:]) for path in folder.glob("v[0-9][0-9][0-9]")]
    version = f"v{max(numbers, default=0) + 1:03d}"
    write_json(source / "meta.json", {**meta, "created_at": now()})
    shutil.move(str(source), str(folder / version))
    return version


def delete_version(kind: str, name: str, version: str) -> None:
    shutil.rmtree(version_dir(kind, name, version))
    if kind == "videos":
        (COMFY_ROOT / "models" / "loras" / f"studio_{name}_{version}.safetensors").unlink(missing_ok=True)


def comfy_lora(source: Path, filename: str) -> str:
    """ComfyUI only loads LoRAs from its own folder, so place a copy there."""
    target = COMFY_ROOT / "models" / "loras" / filename
    if not target.is_file() or target.stat().st_mtime < source.stat().st_mtime:
        shutil.copy2(source, target)
    return filename
