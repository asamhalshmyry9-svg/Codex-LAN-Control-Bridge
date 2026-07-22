param(
    [switch]$NoDistInstall
)

$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$repoRootFull = [System.IO.Path]::GetFullPath($repoRoot)
$distRoot = Join-Path $repoRootFull 'dist'
$distRootFull = [System.IO.Path]::GetFullPath($distRoot)
$distApp = Join-Path $distRootFull 'CodexLanBridge'
$distAppFull = [System.IO.Path]::GetFullPath($distApp)
$releaseRoot = Join-Path $repoRootFull 'release'
$releaseRootFull = [System.IO.Path]::GetFullPath($releaseRoot)
$releaseZip = Join-Path $releaseRootFull 'CodexLanBridge-windows-x64.zip'
$stageRoot = Join-Path $repoRootFull '.package-work'
$stageRootFull = [System.IO.Path]::GetFullPath($stageRoot)
$stageDistRoot = Join-Path $stageRootFull 'dist'
$stageBuildRoot = Join-Path $stageRootFull 'build'
$stageApp = Join-Path $stageDistRoot 'CodexLanBridge'

foreach ($path in @($distRootFull, $releaseRootFull, $stageRootFull)) {
    if (-not $path.StartsWith($repoRootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to use path outside repo: $path"
    }
}

Set-Location $repoRootFull

py -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    py -m pip install -e '.[build]'
}

foreach ($path in @($stageRootFull, $releaseRootFull)) {
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Recurse -Force
    }
}

py -m PyInstaller --clean --noconfirm --distpath $stageDistRoot --workpath $stageBuildRoot CodexLanBridge.spec

$scriptsOut = Join-Path $stageApp 'scripts'
New-Item -ItemType Directory -Force -Path $scriptsOut | Out-Null
Copy-Item -LiteralPath (Join-Path $repoRootFull 'README.md') -Destination (Join-Path $stageApp 'README.md') -Force
Copy-Item -LiteralPath (Join-Path $repoRootFull 'docs') -Destination (Join-Path $stageApp 'docs') -Recurse -Force
Copy-Item -LiteralPath (Join-Path $repoRootFull 'skills') -Destination (Join-Path $stageApp 'skills') -Recurse -Force
Copy-Item -LiteralPath (Join-Path $repoRootFull 'scripts\install_skill.ps1') -Destination (Join-Path $scriptsOut 'install_skill.ps1') -Force

$stageExe = Join-Path $stageApp 'CodexLanBridge.exe'
if (-not (Test-Path -LiteralPath $stageExe)) {
    throw "Build did not produce $stageExe"
}

New-Item -ItemType Directory -Force -Path $releaseRootFull | Out-Null
Compress-Archive -LiteralPath $stageApp -DestinationPath $releaseZip -Force
Get-FileHash -Algorithm SHA256 -LiteralPath $releaseZip |
    ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path -Leaf $releaseZip)" } |
    Set-Content -LiteralPath (Join-Path $releaseRootFull 'SHA256SUMS.txt') -Encoding UTF8

$installedDist = $false
if (-not $NoDistInstall) {
    try {
        if (Test-Path -LiteralPath $distAppFull) {
            Remove-Item -LiteralPath $distAppFull -Recurse -Force
        }
        New-Item -ItemType Directory -Force -Path $distRootFull | Out-Null
        Copy-Item -LiteralPath $stageApp -Destination $distRootFull -Recurse -Force
        $installedDist = $true
    } catch {
        Write-Warning "Built release zip, but could not update dist because it may be running: $($_.Exception.Message)"
    }
}

if ($installedDist) {
    Write-Host "Built $distAppFull\CodexLanBridge.exe"
} else {
    Write-Host "Built staged package $stageExe"
}
Write-Host "Release archive $releaseZip"
