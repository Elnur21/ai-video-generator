$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot
$ComfyRoot = Join-Path $ProjectRoot "ComfyUI"
$ComfyVersion = "v0.3.50"
$ComfyPython = Join-Path $ComfyRoot ".venv\Scripts\python.exe"
$StudioPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

function Test-Command([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Install-IfMissing([string]$Command, [string]$PackageId) {
    if (Test-Command $Command) { return }
    if (-not (Test-Command "winget")) { throw "Install $PackageId manually, then run setup.ps1 again." }
    & winget install --id $PackageId --exact --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not (Test-Command $Command)) { throw "$Command is not available yet. Open a new PowerShell window and run setup.ps1 again." }
}

function Assert-LastCommand([string]$Message) { if ($LASTEXITCODE -ne 0) { throw $Message } }

Write-Host "=== Local AI Studio setup ==="
if (-not (Test-Command "python")) { throw "Python 3.10 or newer is required." }
& python -c "import sys; sys.exit(sys.version_info < (3, 10))"
Assert-LastCommand "Python 3.10 or newer is required."

Install-IfMissing "ffmpeg" "Gyan.FFmpeg.Shared"
Install-IfMissing "ollama" "Ollama.Ollama"
Install-IfMissing "git" "Git.Git"

if (-not (Test-Path $StudioPython)) {
    & python -m venv (Join-Path $ProjectRoot ".venv")
    Assert-LastCommand "Could not create the studio Python environment."
}
& $StudioPython -m pip install --disable-pip-version-check -r (Join-Path $ProjectRoot "requirements.txt")
Assert-LastCommand "Installing the studio dependencies failed."
& (Join-Path $ProjectRoot "setup_database.ps1")

# An existing ComfyUI folder is used as it is and never overwritten.
if (-not (Test-Path (Join-Path $ComfyRoot "main.py"))) {
    & git clone --depth 1 --branch $ComfyVersion --single-branch https://github.com/Comfy-Org/ComfyUI.git $ComfyRoot
    Assert-LastCommand "Could not clone ComfyUI $ComfyVersion."
}
if (-not (Test-Path $ComfyPython)) {
    & python -m venv (Join-Path $ComfyRoot ".venv")
    Assert-LastCommand "Could not create the ComfyUI Python environment."
}
& $ComfyPython -m pip install --disable-pip-version-check torch==2.6.0 torchvision==0.21.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124
Assert-LastCommand "Could not install PyTorch with CUDA."
& $ComfyPython -m pip install --disable-pip-version-check -r (Join-Path $ComfyRoot "requirements.txt") requests scipy soundfile
Assert-LastCommand "Installing the ComfyUI dependencies failed."
& $ComfyPython -c "import torch, sys; sys.exit(not torch.cuda.is_available())"
Assert-LastCommand "PyTorch cannot use the NVIDIA GPU. Check the driver."

$Wan = "https://huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files"
$Models = @{
    "diffusion_models\wan2.1_vace_1.3B_fp16.safetensors" = "$Wan/diffusion_models/wan2.1_vace_1.3B_fp16.safetensors"
    "text_encoders\umt5_xxl_fp8_e4m3fn_scaled.safetensors" = "$Wan/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"
    "vae\wan_2.1_vae.safetensors" = "$Wan/vae/wan_2.1_vae.safetensors"
    "loras\Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors" = "https://huggingface.co/Kijai/WanVideo_comfy/resolve/main/Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors"
}
foreach ($Entry in $Models.GetEnumerator()) {
    $Target = Join-Path $ComfyRoot "models\$($Entry.Key)"
    if (Test-Path $Target) { continue }
    $Drive = Get-PSDrive -Name ([System.IO.Path]::GetPathRoot($ProjectRoot).Substring(0, 1))
    if ($Drive.Free -lt 15GB) { throw "At least 15 GB free space is required for the video models." }
    New-Item -ItemType Directory -Path (Split-Path -Parent $Target) -Force | Out-Null
    Write-Host "Downloading $($Entry.Key)..."
    # curl.exe resumes a partial download if setup is run again.
    & curl.exe -L --fail --retry 3 -C - -o "$Target.download" $Entry.Value
    Assert-LastCommand "Downloading $($Entry.Key) failed. Run setup.ps1 again to resume."
    Move-Item -LiteralPath "$Target.download" -Destination $Target
}

foreach ($Voice in "azj-script_latin", "tur", "rus", "fra") {
    $Folder = Join-Path $ProjectRoot "tts_models\$Voice"
    if (Test-Path (Join-Path $Folder "model.safetensors")) { continue }
    & $ComfyPython -c "import sys; from huggingface_hub import snapshot_download; snapshot_download(sys.argv[1], local_dir=sys.argv[2], allow_patterns=['*.json', 'model.safetensors'])" "facebook/mms-tts-$Voice" $Folder
    Assert-LastCommand "Downloading the $Voice voice failed."
}

New-Item -ItemType Directory -Path (Join-Path $ProjectRoot "output"), (Join-Path $ProjectRoot "logs") -Force | Out-Null

try { $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 }
catch { throw "Start Ollama, then run setup.ps1 again." }
if (-not (& ollama list | Select-String "^qwen3\.5:4b\s")) {
    & ollama pull qwen3.5:4b
    Assert-LastCommand "Could not download qwen3.5:4b."
}

Write-Host ""
Write-Host "Setup complete. Next:"
Write-Host "  .\setup_training.ps1   (once, for AI model training)"
Write-Host "  .\start.ps1            then open http://127.0.0.1:8765"
