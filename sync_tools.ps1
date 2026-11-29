[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$toolboxRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$workspaceRoot = [IO.Path]::GetFullPath((Join-Path $toolboxRoot '..'))
$manifestPath = Join-Path $toolboxRoot 'sync_manifest.json'

function Get-FullPath([string]$Base, [string]$RelativePath) {
    return [IO.Path]::GetFullPath((Join-Path $Base $RelativePath))
}

function Test-PathUnder([string]$Path, [string]$Root) {
    $fullPath = [IO.Path]::GetFullPath($Path)
    $trimCharacters = [char[]]@(
        [IO.Path]::DirectorySeparatorChar,
        [IO.Path]::AltDirectorySeparatorChar
    )
    $fullRoot = [IO.Path]::GetFullPath($Root).TrimEnd($trimCharacters)
    $prefix = $fullRoot + [IO.Path]::DirectorySeparatorChar
    return $fullPath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)
}

if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    throw "Sync manifest not found: $manifestPath"
}

$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.version -ne 1 -or @($manifest.entries).Count -ne 5) {
    throw 'Unsupported sync manifest version or entry count.'
}

$expected = @(
    @{ tool = 'FileTidy'; source = '../FileTidy/filetidy.py'; destination = 'filetidy/filetidy.py' },
    @{ tool = 'NoteIndex'; source = '../NoteIndex/noteindex.py'; destination = 'noteindex/noteindex.py' },
    @{ tool = 'SnapBackup'; source = '../SnapBackup/snapbackup.py'; destination = 'snapbackup/snapbackup.py' },
    @{ tool = 'TripDesk'; source = '../TripDesk/tripdesk.py'; destination = 'tripdesk/tripdesk.py' },
    @{ tool = 'VidSlice'; source = '../VidSlice/vidslice.py'; destination = 'vidslice/vidslice.py' }
)

for ($index = 0; $index -lt $expected.Count; $index++) {
    $entry = $manifest.entries[$index]
    $allow = $expected[$index]
    if (
        $entry.tool -ne $allow.tool -or
        $entry.source -ne $allow.source -or
        $entry.destination -ne $allow.destination
    ) {
        throw "Unexpected sync entry at position $($index + 1). Edit the script's allowlist and manifest together if the workspace layout changes."
    }

    $source = Get-FullPath $toolboxRoot $entry.source
    $destination = Get-FullPath $toolboxRoot $entry.destination
    if (-not (Test-PathUnder $source $workspaceRoot)) {
        throw "Source path escapes the workspace: $source"
    }
    if (-not (Test-PathUnder $destination $toolboxRoot)) {
        throw "Destination path escapes Toolbox: $destination"
    }
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "Canonical source file not found: $source"
    }
    if (-not (Test-Path -LiteralPath (Split-Path -Parent $destination) -PathType Container)) {
        throw "Toolbox destination folder not found: $destination"
    }

    Copy-Item -LiteralPath $source -Destination $destination -Force
    $sourceHash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
    $destinationHash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash
    if ($sourceHash -ne $destinationHash) {
        throw "Sync verification failed for $($entry.tool): source and Toolbox copy differ."
    }

    Write-Host ("Synced {0}: {1}" -f $entry.tool, $destination)
}

Write-Host 'All five Toolbox source copies match their standalone canonical files.'
