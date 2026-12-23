$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$StudioPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$ComfyRoot = Join-Path $ProjectRoot "ComfyUI"
$ComfyPython = Join-Path $ComfyRoot ".venv\Scripts\python.exe"
$ComfyProcess = $null
$ComfyStartedByScript = $false

if (-not (Test-Path $StudioPython)) {
    throw "The studio environment is missing. Run .\setup.ps1 first."
}
if (-not (Test-Path $ComfyPython)) {
    throw "The ComfyUI environment is missing. Run .\setup.ps1 first."
}

Set-Location $ProjectRoot
Copy-Item (Join-Path $ProjectRoot "comfy_nodes\studio_fast.py") (Join-Path $ComfyRoot "custom_nodes") -Force
try {
    $ComfyReady = $false
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:8189/system_stats" -TimeoutSec 3
        $ComfyReady = $true
    } catch {}

    if (-not $ComfyReady) {
        $PortInUse = Get-NetTCPConnection -LocalPort 8189 -State Listen -ErrorAction SilentlyContinue
        if ($PortInUse) {
            throw "Port 8189 is occupied by a service that is not responding as ComfyUI."
        }

        $Logs = Join-Path $ProjectRoot "logs"
        New-Item -ItemType Directory -Path $Logs -Force | Out-Null
        $Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        $Stdout = Join-Path $Logs "comfyui-$Stamp.log"
        $Stderr = Join-Path $Logs "comfyui-$Stamp-error.log"
        $ComfyProcess = Start-Process `
            -FilePath $ComfyPython `
            -ArgumentList @("main.py", "--listen", "127.0.0.1", "--port", "8189", "--lowvram", "--disable-auto-launch") `
            -WorkingDirectory $ComfyRoot `
            -PassThru `
            -WindowStyle Hidden `
            -RedirectStandardOutput $Stdout `
            -RedirectStandardError $Stderr
        $ComfyStartedByScript = $true

        for ($Attempt = 0; $Attempt -lt 120; $Attempt++) {
            Start-Sleep -Seconds 1
            if (-not (Get-Process -Id $ComfyProcess.Id -ErrorAction SilentlyContinue)) {
                break
            }
            try {
                $null = Invoke-RestMethod -Uri "http://127.0.0.1:8189/system_stats" -TimeoutSec 2
                $ComfyReady = $true
                break
            } catch {}
        }
        if (-not $ComfyReady) {
            $Tail = if (Test-Path $Stderr) { (Get-Content $Stderr -Tail 20) -join "`n" } else { "No startup log was created." }
            throw "ComfyUI did not start. Review $Stderr. $Tail"
        }
    }

    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
    } catch {
        throw "Ollama is not responding at 127.0.0.1:11434. Start Ollama and try again."
    }

    $StudioPort = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
    if ($StudioPort) {
        throw "Port 8765 is already in use. Close the other Local AI Studio instance before starting another."
    }

    Write-Host "Starting Local AI Studio at http://127.0.0.1:8765"
    Write-Host "ComfyUI is available locally at http://127.0.0.1:8189"
    Write-Host "Press Ctrl+C to stop the studio."
    & $StudioPython (Join-Path $ProjectRoot "app.py")
    if ($LASTEXITCODE -ne 0) {
        throw "Local AI Studio exited with code $LASTEXITCODE."
    }
} finally {
    if ($ComfyStartedByScript -and $ComfyProcess) {
        $RunningProcess = Get-Process -Id $ComfyProcess.Id -ErrorAction SilentlyContinue
        if ($RunningProcess) {
            Stop-Process -Id $ComfyProcess.Id
        }
    }
}
