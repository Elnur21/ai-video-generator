"""Download the helper models once (about 6 GB). Run with the ComfyUI Python. Everything is offline afterwards."""
from pathlib import Path

from huggingface_hub import hf_hub_download, snapshot_download

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "models" / "_base"

SNAPSHOTS = {
    "whisper-turbo": ("deepdml/faster-whisper-large-v3-turbo-ct2", None),
    "whisper-large-v3": ("Systran/faster-whisper-large-v3", None),
    "speaker-encoder": ("microsoft/wavlm-base-plus-sv", ["config.json", "preprocessor_config.json", "pytorch_model.bin"]),
}

if __name__ == "__main__":
    for folder, (repo, files) in SNAPSHOTS.items():
        print(f"Downloading {repo} ...", flush=True)
        snapshot_download(repo, local_dir=BASE / folder, allow_patterns=files)
    print("Downloading the Azerbaijani voice discriminator ...", flush=True)
    hf_hub_download("facebook/mms-tts", "full_models/azj-script_latin/D_100000.pth", local_dir=BASE / "mms-discriminator")
    print("All helper models are ready.", flush=True)
