$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$sources = @(
    (Join-Path $repoRoot 'skills\codex-lan-bridge')
    (Join-Path $repoRoot 'skills\gugu-computer-use')
)

$codexHome = $env:CODEX_HOME
if ([string]::IsNullOrWhiteSpace($codexHome)) {
    $codexHome = Join-Path $HOME '.codex'
}

$skillsRoot = Join-Path $codexHome 'skills'
$skillsRootFull = [System.IO.Path]::GetFullPath($skillsRoot)

New-Item -ItemType Directory -Force -Path $skillsRootFull | Out-Null

foreach ($source in $sources) {
    if (-not (Test-Path -LiteralPath $source)) {
        throw "Skill source not found: $source"
    }
    $target = Join-Path $skillsRoot (Split-Path -Leaf $source)
    $targetFull = [System.IO.Path]::GetFullPath($target)
    if (-not $targetFull.StartsWith($skillsRootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to install outside skills root: $targetFull"
    }
    if (Test-Path -LiteralPath $targetFull) {
        Remove-Item -LiteralPath $targetFull -Recurse -Force
    }
    Copy-Item -Path $source -Destination $targetFull -Recurse -Force
    Write-Host "Installed skill to $targetFull"
}
