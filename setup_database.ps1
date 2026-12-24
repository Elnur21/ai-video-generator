$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$StudioPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$Folder = Join-Path $ProjectRoot "mongodb"
$Server = Join-Path $Folder "mongod.exe"
$Archive = "mongodb-windows-x86_64-9.0.9.zip"
$Sha256 = "ca8fc7941378a7a18aeffcdf02761b13da0d5affc87972354e42fcdb4463efb8"

if (-not (Test-Path $StudioPython)) { throw "The studio environment is missing. Run .\setup.ps1 first." }
& $StudioPython -m pip install --disable-pip-version-check -r (Join-Path $ProjectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Installing the studio dependencies failed." }

# A private copy for this project: no Windows service, no administrator rights.
if (-not (Test-Path $Server)) {
    $Drive = Get-PSDrive -Name ([System.IO.Path]::GetPathRoot($ProjectRoot).Substring(0, 1))
    if ($Drive.Free -lt 3GB) { throw "At least 3 GB free space is required for MongoDB." }
    New-Item -ItemType Directory -Path $Folder -Force | Out-Null
    $Download = Join-Path $Folder $Archive
    Write-Host "Downloading MongoDB (about 1 GB; only the server is kept)..."
    & curl.exe -L --fail --silent --show-error --retry 3 -C - -o $Download "https://fastdl.mongodb.org/windows/$Archive"
    if ($LASTEXITCODE -ne 0) { throw "Downloading MongoDB failed. Run setup_database.ps1 again to resume." }
    if ((Get-FileHash $Download -Algorithm SHA256).Hash -ne $Sha256) {
        Remove-Item -LiteralPath $Download
        throw "The MongoDB download is damaged. Run setup_database.ps1 again."
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Zip = [System.IO.Compression.ZipFile]::OpenRead($Download)
    try {
        $Entry = $Zip.Entries | Where-Object { $_.FullName -like "*/bin/mongod.exe" } | Select-Object -First 1
        if (-not $Entry) { throw "The MongoDB archive does not contain the server." }
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, "$Server.part", $true)
        $Zip.Entries | Where-Object { $_.Name -like "LICENSE*" } | Select-Object -First 1 |
            ForEach-Object { [System.IO.Compression.ZipFileExtensions]::ExtractToFile($_, (Join-Path $Folder $_.Name), $true) }
    } finally { $Zip.Dispose() }
    Move-Item -LiteralPath "$Server.part" -Destination $Server
    Remove-Item -LiteralPath $Download
}

Write-Host "The database is ready. Start the studio with .\start.ps1"
