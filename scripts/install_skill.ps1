$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repoRoot 'skills\codex-lan-bridge'

if (-not (Test-Path -LiteralPath $source)) {
    throw "Skill source not found: $source"
}

$codexHome = $env:CODEX_HOME
if ([string]::IsNullOrWhiteSpace($codexHome)) {
    $codexHome = Join-Path $HOME '.codex'
}

$target = Join-Path $codexHome 'skills\codex-lan-bridge'
$skillsRoot = Join-Path $codexHome 'skills'
$skillsRootFull = [System.IO.Path]::GetFullPath($skillsRoot)
$targetFull = [System.IO.Path]::GetFullPath($target)

if (-not $targetFull.StartsWith($skillsRootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to install outside skills root: $targetFull"
}

New-Item -ItemType Directory -Force -Path $skillsRootFull | Out-Null

if (Test-Path -LiteralPath $targetFull) {
    Remove-Item -LiteralPath $targetFull -Recurse -Force
}

Copy-Item -Path $source -Destination $targetFull -Recurse -Force
Write-Host "Installed skill to $targetFull"
