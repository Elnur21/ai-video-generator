$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$ComfyPython = Join-Path $ProjectRoot "ComfyUI\.venv\Scripts\python.exe"

if (-not (Test-Path $ComfyPython)) {
    throw "The ComfyUI environment is missing. Run .\setup.ps1 first."
}

$Drive = Get-PSDrive -Name ([System.IO.Path]::GetPathRoot($ProjectRoot).Substring(0, 1))
if (-not (Test-Path (Join-Path $ProjectRoot "models\_base\whisper-large-v3\model.bin")) -and $Drive.Free -lt 12GB) {
    throw "At least 12 GB free space is required for the speech and speaker models."
}

& $ComfyPython -m pip install --disable-pip-version-check faster-whisper==1.2.1
if ($LASTEXITCODE -ne 0) { throw "Could not install faster-whisper." }

& $ComfyPython (Join-Path $ProjectRoot "workers\download.py")
if ($LASTEXITCODE -ne 0) { throw "Downloading the helper models failed. Check the internet connection and run this again." }

Write-Host "Training is ready. Start the studio with .\start.ps1"
