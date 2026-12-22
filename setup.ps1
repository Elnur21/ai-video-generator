$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot
$ComfyRoot = Join-Path $ProjectRoot "ComfyUI"
$ComfyVersion = "v0.3.28"
$ComfyCommit = "a14c2fc3565277dfe8ab0ecb22a86c1d0a1f72cf"
$PreviousComfyVersion = "v0.3.27"
$PreviousComfyCommit = "75c1c757d90ca891eff823893248ef8b51d31d01"
$ComfyPython = Join-Path $ComfyRoot ".venv\Scripts\python.exe"
$CheckpointName = "v1-5-pruned-emaonly-fp16.safetensors"
$CheckpointPath = Join-Path $ComfyRoot "models\checkpoints\$CheckpointName"

function Test-Command {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Update-ProcessPath {
    $MachinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$MachinePath;$UserPath"
}

function Get-ProjectDriveFreeBytes {
    $DriveRoot = [System.IO.Path]::GetPathRoot($ProjectRoot)
    $Drive = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($DriveRoot.TrimEnd('\'))'"
    if (-not $Drive) {
        throw "Could not check free disk space on $DriveRoot."
    }
    return [long]$Drive.FreeSpace
}

function Install-WithWinget {
    param([string]$PackageId)
    if (-not (Test-Command "winget")) {
        throw "winget is not available. Install $PackageId manually, then run setup.ps1 again."
    }
    Write-Host "Installing $PackageId with winget..."
    & winget install --id $PackageId --exact --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "winget could not install $PackageId (exit code $LASTEXITCODE)."
    }
    Update-ProcessPath
}

function Test-ComfyApi {
    try {
        $script:ComfyStats = Invoke-RestMethod -Uri "http://127.0.0.1:8189/system_stats" -TimeoutSec 3
        return $true
    } catch {
        return $false
    }
}

Write-Host "=== Local Story Studio setup ==="

if (-not (Test-Command "python")) {
    throw "Python 3.10 or newer is required. Install Python and run setup.ps1 again."
}
$PythonVersion = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ($LASTEXITCODE -ne 0) {
    throw "Could not run Python."
}
$VersionParts = $PythonVersion.Trim().Split(".")
if ([int]$VersionParts[0] -lt 3 -or ([int]$VersionParts[0] -eq 3 -and [int]$VersionParts[1] -lt 10)) {
    throw "Python 3.10 or newer is required. Found Python $PythonVersion."
}
Write-Host "Python $PythonVersion found."
if ((Get-ProjectDriveFreeBytes) -lt 30GB) {
    throw "At least 30 GB free space on the project drive is required for ComfyUI, PyTorch, and the image model."
}

if (-not (Test-Command "ffmpeg")) {
    Install-WithWinget "Gyan.FFmpeg.Shared"
}
if (-not (Test-Command "ffmpeg")) {
    throw "FFmpeg is not available in this PowerShell session. Open a new PowerShell window and rerun setup.ps1."
}
Write-Host "FFmpeg found."

if (-not (Test-Command "ollama")) {
    Install-WithWinget "Ollama.Ollama"
}
if (-not (Test-Command "ollama")) {
    throw "Ollama is not available in this PowerShell session. Open a new PowerShell window and rerun setup.ps1."
}
Write-Host "Ollama found."

$SpeechVoices = & powershell.exe -NoProfile -NonInteractive -Command "Add-Type -AssemblyName System.Speech; `$voices = @(New-Object System.Speech.Synthesis.SpeechSynthesizer | ForEach-Object { `$_.GetInstalledVoices() }); if (`$voices.Count -eq 0) { exit 1 }; `$voices | ForEach-Object { `$_.VoiceInfo.Name }"
if ($LASTEXITCODE -ne 0 -or -not $SpeechVoices) {
    throw "No offline Windows speech voice was found. Install a Windows speech voice before setting up the studio."
}
Write-Host "Offline speech voices found: $($SpeechVoices -join ', ')"

$StudioPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $StudioPython)) {
    Write-Host "Creating an isolated studio Python environment..."
    & python -m venv (Join-Path $ProjectRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the studio Python virtual environment."
    }
}
& $StudioPython -m pip install --disable-pip-version-check -r (Join-Path $ProjectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Studio Python dependency installation failed."
}

if (-not (Test-Command "git")) {
    Install-WithWinget "Git.Git"
}
if (-not (Test-Command "git")) {
    throw "Git is not available in this PowerShell session. Open a new PowerShell window and rerun setup.ps1."
}

if (Test-Path $ComfyRoot) {
    if (-not (Test-Path (Join-Path $ComfyRoot ".git"))) {
        throw "$ComfyRoot already exists but is not a Git checkout. Setup will not overwrite it."
    }
} else {
    Write-Host "Cloning official ComfyUI $ComfyVersion into $ComfyRoot..."
    & git clone --depth 1 --branch $ComfyVersion --single-branch https://github.com/Comfy-Org/ComfyUI.git $ComfyRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Could not clone the official ComfyUI $ComfyVersion release."
    }
}

Push-Location $ComfyRoot
try {
    $CheckedOutCommit = (& git rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read the ComfyUI Git revision."
    }
    if ($CheckedOutCommit -eq $PreviousComfyCommit) {
        $TrackedChanges = & git status --porcelain --untracked-files=no
        if ($LASTEXITCODE -ne 0) {
            throw "Could not check the ComfyUI worktree."
        }
        if ($TrackedChanges) {
            throw "ComfyUI has tracked local changes. They were preserved; review them before moving to $ComfyVersion."
        }
        Write-Host "Updating the clean failed-setup checkout from $PreviousComfyVersion to $ComfyVersion..."
        & git fetch --depth 1 origin "refs/tags/$ComfyVersion`:refs/tags/$ComfyVersion"
        if ($LASTEXITCODE -ne 0) {
            throw "Could not fetch official ComfyUI tag $ComfyVersion."
        }
        & git checkout --detach $ComfyCommit
        if ($LASTEXITCODE -ne 0) {
            throw "Could not switch the clean ComfyUI checkout to $ComfyVersion."
        }
        $CheckedOutCommit = (& git rev-parse HEAD).Trim()
    }
    if ($CheckedOutCommit -ne $ComfyCommit) {
        throw "ComfyUI at $ComfyRoot is not the pinned $ComfyVersion release. It was preserved; use a fresh folder or inspect it manually."
    }
} finally {
    Pop-Location
}

if (-not (Test-Path $ComfyPython)) {
    Write-Host "Creating an isolated ComfyUI Python environment..."
    & python -m venv (Join-Path $ComfyRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the ComfyUI Python environment."
    }
}

Write-Host "Installing the CUDA 12.4 PyTorch build for the detected NVIDIA GPU..."
& $ComfyPython -m pip install --disable-pip-version-check torch==2.6.0 torchvision==0.21.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124
if ($LASTEXITCODE -ne 0) {
    throw "Could not install the CUDA 12.4 PyTorch environment."
}
& $ComfyPython -m pip install --disable-pip-version-check -r (Join-Path $ComfyRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "ComfyUI dependency installation failed. Review the error before rerunning setup."
}
Write-Host "Installing the ComfyUI server dependency omitted from this release's requirements..."
& $ComfyPython -m pip install --disable-pip-version-check requests
if ($LASTEXITCODE -ne 0) {
    throw "Could not install the ComfyUI server dependency requests."
}

$CudaCheck = & $ComfyPython -c "import torch; print(torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none'); print(torch.cuda.get_device_capability(0) if torch.cuda.is_available() else 'none')"
if ($LASTEXITCODE -ne 0 -or $CudaCheck.Count -lt 3 -or $CudaCheck[0].Trim() -ne "True") {
    throw "PyTorch cannot use the NVIDIA GPU. ComfyUI was not configured for CPU fallback."
}
Write-Host "CUDA GPU detected by PyTorch: $($CudaCheck[1]) (compute $($CudaCheck[2]))"
$RequestsCheck = & $ComfyPython -c "import requests; print(requests.__version__)"
if ($LASTEXITCODE -ne 0) {
    throw "The ComfyUI server dependency requests is not importable."
}
Write-Host "ComfyUI server dependency requests $($RequestsCheck.Trim()) verified."

$DriveRoot = [System.IO.Path]::GetPathRoot($ProjectRoot)
$Drive = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($DriveRoot.TrimEnd('\'))'"
if ($Drive -and $Drive.FreeSpace -lt 20GB) {
    throw "At least 20 GB free space is required for the image checkpoint and ComfyUI dependencies."
}

New-Item -ItemType Directory -Path (Split-Path -Parent $CheckpointPath) -Force | Out-Null
if (Test-Path $CheckpointPath) {
    $Model = Get-Item $CheckpointPath
    if ($Model.Length -lt 1GB) {
        throw "The existing image model file appears incomplete. It was preserved; inspect it before rerunning setup."
    }
} else {
    $PartialCheckpoint = "$CheckpointPath.download"
    if (Test-Path $PartialCheckpoint) {
        throw "An incomplete model download exists at $PartialCheckpoint. It was preserved; inspect or remove it manually before retrying."
    }
    Write-Host "Downloading official Stable Diffusion 1.5 FP16 weights (about 2 GB)..."
    Invoke-WebRequest `
        -Uri "https://huggingface.co/Comfy-Org/stable-diffusion-v1-5-archive/resolve/main/$CheckpointName" `
        -OutFile $PartialCheckpoint `
        -MaximumRedirection 10
    if (-not (Test-Path $PartialCheckpoint) -or (Get-Item $PartialCheckpoint).Length -lt 1GB) {
        throw "The downloaded Stable Diffusion file is incomplete. It was preserved at $PartialCheckpoint."
    }
    Move-Item -LiteralPath $PartialCheckpoint -Destination $CheckpointPath
}

New-Item -ItemType Directory -Path (Join-Path $ProjectRoot "output") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $ProjectRoot "logs") -Force | Out-Null

$ComfyProcess = $null
$ComfyStartedBySetup = $false
try {
    if (-not (Test-ComfyApi)) {
        $PortInUse = Get-NetTCPConnection -LocalPort 8189 -State Listen -ErrorAction SilentlyContinue
        if ($PortInUse) {
            throw "Port 8189 is occupied by a service that is not responding as ComfyUI. Resolve this before continuing."
        }
        $Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        $Stdout = Join-Path $ProjectRoot "logs\comfyui-setup-$Stamp.log"
        $Stderr = Join-Path $ProjectRoot "logs\comfyui-setup-$Stamp-error.log"
        Write-Host "Starting ComfyUI on localhost for verification..."
        $ComfyProcess = Start-Process `
            -FilePath $ComfyPython `
            -ArgumentList @("main.py", "--listen", "127.0.0.1", "--port", "8189", "--lowvram", "--cpu-vae", "--disable-auto-launch") `
            -WorkingDirectory $ComfyRoot `
            -PassThru `
            -WindowStyle Hidden `
            -RedirectStandardOutput $Stdout `
            -RedirectStandardError $Stderr
        $ComfyStartedBySetup = $true
        $ComfyReady = $false
        for ($Attempt = 0; $Attempt -lt 120; $Attempt++) {
            Start-Sleep -Seconds 1
            if (Get-Process -Id $ComfyProcess.Id -ErrorAction SilentlyContinue) {
                if (Test-ComfyApi) {
                    $ComfyReady = $true
                    break
                }
            } else {
                break
            }
        }
        if (-not $ComfyReady) {
            $Tail = if (Test-Path $Stderr) { (Get-Content $Stderr -Tail 20) -join "`n" } else { "No startup log was created." }
            throw "ComfyUI did not start. Review $Stderr. $Tail"
        }
    }

    $Devices = @($script:ComfyStats.devices)
    $CudaDevices = @($Devices | Where-Object { $_.type -eq "cuda" -and $_.vram_total -gt 0 })
    if (-not $CudaDevices) {
        throw "ComfyUI is running but did not report a CUDA GPU."
    }
    Write-Host "ComfyUI CUDA device verified: $($CudaDevices[0].name)"

    Write-Host "Checking Ollama API..."
    $ApiReady = $false
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
        $ApiReady = $true
    } catch {
        $PortInUse = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
        if ($PortInUse) {
            throw "Port 11434 is occupied but the Ollama API did not respond."
        }
        Write-Host "Starting Ollama locally..."
        $OllamaPath = (Get-Command ollama).Source
        Start-Process -FilePath $OllamaPath -ArgumentList "serve" -WindowStyle Hidden
        for ($Attempt = 0; $Attempt -lt 30; $Attempt++) {
            Start-Sleep -Seconds 1
            try {
                $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
                $ApiReady = $true
                break
            } catch {}
        }
    }
    if (-not $ApiReady) {
        throw "Ollama did not start its local API at 127.0.0.1:11434."
    }

    $Models = & ollama list
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read the installed Ollama models."
    }
    $HasDefaultModel = $false
    foreach ($Line in ($Models | Select-Object -Skip 1)) {
        if ($Line -match "^\s*qwen3\.5:4b(?:\s|$)") {
            $HasDefaultModel = $true
            break
        }
    }
    if (-not $HasDefaultModel) {
        if ((Get-ProjectDriveFreeBytes) -lt 8GB) {
            throw "At least 8 GB free space on the project drive is required before downloading qwen3.5:4b."
        }
        Write-Host "Downloading the Qwen 3.5 4B model (about 3.3 GB)..."
        & ollama pull qwen3.5:4b
        if ($LASTEXITCODE -ne 0) {
            throw "Could not download qwen3.5:4b. Check internet access and rerun setup.ps1."
        }
    }

    Write-Host "Checking the completed installation..."
    & $StudioPython (Join-Path $ProjectRoot "app.py") --check
    if ($LASTEXITCODE -ne 0) {
        throw "The setup check failed. Review the messages above before starting the studio."
    }
} finally {
    if ($ComfyStartedBySetup -and $ComfyProcess) {
        $RunningProcess = Get-Process -Id $ComfyProcess.Id -ErrorAction SilentlyContinue
        if ($RunningProcess) {
            Stop-Process -Id $ComfyProcess.Id
        }
    }
}

Write-Host ""
Write-Host "Setup complete. Start the app with:"
Write-Host "  .\start.ps1"
Write-Host "Then open http://127.0.0.1:8765"
