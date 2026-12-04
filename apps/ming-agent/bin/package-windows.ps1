#Requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string] $Version,

    [Parameter(Mandatory = $true, Position = 1)]
    [string] $Archives,

    [Parameter(Mandatory = $true, Position = 2)]
    [string] $OutputDirectory
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw 'Version must use MAJOR.MINOR.PATCH format.'
}
if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw 'This packaging script must run on Windows. It does not cross-package Windows binaries.'
}

$archivesPath = (Resolve-Path -LiteralPath $Archives).Path
if (-not (Test-Path -LiteralPath $archivesPath -PathType Container)) {
    throw "Archives must be a directory: $Archives"
}
$outputPath = [System.IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $outputPath) {
    throw "Output path already exists: $outputPath"
}
$nsis = Get-Command makensis.exe -ErrorAction SilentlyContinue
if (-not $nsis) { throw 'makensis.exe is required to produce the native Windows OTA installer.' }

$nodeArchiveName = 'node-v22.19.0-win-x64.zip'
$electronArchiveName = 'electron-v45.4.1-win32-x64.zip'
$requiredFiles = @(
    $nodeArchiveName,
    'node-SHASUMS256.txt',
    $electronArchiveName,
    'electron-SHASUMS256.txt'
)
foreach ($name in $requiredFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $archivesPath $name) -PathType Leaf)) {
        throw "Missing required runtime archive input: $name"
    }
}

function Assert-ArchiveChecksum([string] $ArchiveName, [string] $ManifestName) {
    $manifestPath = Join-Path $archivesPath $ManifestName
    $matches = @(
        Get-Content -LiteralPath $manifestPath | ForEach-Object {
            if ($_ -match '^([0-9a-fA-F]{64})\s+\*?' + [regex]::Escape($ArchiveName) + '$') { $Matches[1].ToLowerInvariant() }
        }
    )
    if ($matches.Count -ne 1) {
        throw "Expected exactly one SHA-256 entry for $ArchiveName in $ManifestName."
    }
    $actual = (Get-FileHash -LiteralPath (Join-Path $archivesPath $ArchiveName) -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $matches[0]) {
        throw "SHA-256 mismatch for $ArchiveName."
    }
}

Assert-ArchiveChecksum $nodeArchiveName 'node-SHASUMS256.txt'
Assert-ArchiveChecksum $electronArchiveName 'electron-SHASUMS256.txt'

$scriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$agentDirectory = (Resolve-Path (Join-Path $scriptDirectory '..')).Path
$repoDirectory = (Resolve-Path (Join-Path $agentDirectory '../..')).Path
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ('ming-tea-windows-' + [guid]::NewGuid().ToString('N'))
$bundle = Join-Path $stage 'Ming Tea'
New-Item -ItemType Directory -Path $bundle -Force | Out-Null

try {
    Expand-Archive -LiteralPath (Join-Path $archivesPath $nodeArchiveName) -DestinationPath (Join-Path $stage 'node')
    $nodeExecutable = Join-Path $stage 'node/node-v22.19.0-win-x64/node.exe'
    if (-not (Test-Path -LiteralPath $nodeExecutable -PathType Leaf)) { throw 'Node archive does not contain the expected x64 executable.' }

    $sourceDirectories = @('lib', '.pi', 'app-chat', 'app-editor')
    foreach ($directory in $sourceDirectories) {
        $sourcePath = Join-Path $agentDirectory $directory
        $destinationPath = Join-Path $bundle ("apps/ming-agent/$directory")
        New-Item -ItemType Directory -Path $destinationPath -Force | Out-Null
        Get-ChildItem -LiteralPath $sourcePath -Force -Recurse | Where-Object {
            $_.FullName -notmatch '[\\/](node_modules|test|tests)([\\/]|$)' -and
            $_.Name -notmatch '\.md$|package-lock\.json$'
        } | ForEach-Object {
            $relative = [System.IO.Path]::GetRelativePath($sourcePath, $_.FullName)
            $target = Join-Path $destinationPath $relative
            if ($_.PSIsContainer) { New-Item -ItemType Directory -Path $target -Force | Out-Null }
            else {
                New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
                Copy-Item -LiteralPath $_.FullName -Destination $target
            }
        }
    }

    New-Item -ItemType Directory -Path (Join-Path $bundle 'apps/ming-agent/bin') -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $agentDirectory '.pi/system-prompt.md') -Destination (Join-Path $bundle 'apps/ming-agent/.pi/system-prompt.md')
    foreach ($file in @('package.json', 'package-lock.json')) {
        Copy-Item -LiteralPath (Join-Path $agentDirectory $file) -Destination (Join-Path $bundle "apps/ming-agent/$file")
    }
    Copy-Item -LiteralPath (Join-Path $repoDirectory 'system/ming-ai/ming_sca.py') -Destination (Join-Path $bundle 'apps/ming-agent/bin/ming_sca.py')
    Copy-Item -LiteralPath $nodeExecutable -Destination (Join-Path $bundle 'apps/ming-agent/bin/node.exe')

    $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $npm) { throw 'npm.cmd is required on the Windows packaging host.' }
    $agentBundle = Join-Path $bundle 'apps/ming-agent'
    & $nodeExecutable (Join-Path $agentDirectory 'bin/write-update-config.mjs') (Join-Path $agentBundle 'app-chat')
    if ($LASTEXITCODE -ne 0) { throw 'Failed to write the release update configuration.' }
    Push-Location $agentBundle
    try { & $npm.Source ci --omit=dev --ignore-scripts --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw 'npm ci failed for ming-agent dependencies.' } }
    finally { Pop-Location }

    $editorBundle = Join-Path $agentBundle 'app-editor'
    Push-Location $editorBundle
    try {
        if (Test-Path -LiteralPath (Join-Path $editorBundle 'package-lock.json') -PathType Leaf) {
            & $npm.Source ci --omit=dev --ignore-scripts --no-audit --no-fund
        } else {
            & $npm.Source install --omit=dev --ignore-scripts --no-audit --no-fund --package-lock=false
        }
        if ($LASTEXITCODE -ne 0) { throw 'npm dependency installation failed for editor dependencies.' }
    }
    finally { Pop-Location }

    $electron = Join-Path $editorBundle 'node_modules/electron'
    $electronDist = Join-Path $electron 'dist'
    New-Item -ItemType Directory -Path $electronDist -Force | Out-Null
    Expand-Archive -LiteralPath (Join-Path $archivesPath $electronArchiveName) -DestinationPath $electronDist
    if (-not (Test-Path -LiteralPath (Join-Path $electronDist 'electron.exe') -PathType Leaf)) { throw 'Electron archive does not contain electron.exe.' }
    Set-Content -LiteralPath (Join-Path $electron 'path.txt') -Value 'electron.exe' -NoNewline

    if (-not (Test-Path -LiteralPath (Join-Path $editorBundle 'dist/editor-ui.js') -PathType Leaf)) {
        throw 'Editor assets are missing. Build app-editor on Windows before packaging.'
    }
    $chatManifestPath = Join-Path $agentBundle 'app-chat/package.json'
    $chatManifest = Get-Content -LiteralPath $chatManifestPath -Raw | ConvertFrom-Json -AsHashtable
    $chatManifest['productName'] = 'Ming Tea'
    $chatManifest['version'] = $Version
    [System.IO.File]::WriteAllText($chatManifestPath, ($chatManifest | ConvertTo-Json -Depth 20), [System.Text.UTF8Encoding]::new($false))

    $launcher = @'
@echo off
setlocal
set "MING_AGENT_BUNDLED_ELECTRON=%~dp0apps\ming-agent\app-editor\node_modules\electron\dist\electron.exe"
set "MING_AGENT_BUNDLED_NODE=%~dp0apps\ming-agent\bin\node.exe"
"%MING_AGENT_BUNDLED_ELECTRON%" "%~dp0apps\ming-agent\app-chat" %*
'@
    Set-Content -LiteralPath (Join-Path $bundle 'Ming Tea.cmd') -Value $launcher -Encoding ascii

    Copy-Item -LiteralPath (Join-Path $agentDirectory 'bin/launch.mjs') -Destination (Join-Path $bundle 'apps/ming-agent/bin/launch.mjs')
    $entry = @'
import { join } from 'node:path';
process.env.MING_AGENT_BUNDLED_ELECTRON = process.execPath;
process.env.MING_AGENT_BUNDLED_NODE = join(process.resourcesPath, 'app', 'apps', 'ming-agent', 'bin', 'node.exe');
await import('./apps/ming-agent/app-chat/main.mjs');
'@
    [System.IO.File]::WriteAllText((Join-Path $bundle 'entry.mjs'), $entry, [System.Text.UTF8Encoding]::new($false))
    $appManifest = [ordered]@{ name = 'ming-tea'; productName = 'Ming Tea'; version = $Version; type = 'module'; main = 'entry.mjs' }
    [System.IO.File]::WriteAllText((Join-Path $bundle 'package.json'), ($appManifest | ConvertTo-Json), [System.Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath (Join-Path $agentDirectory 'README.md')) {
        Copy-Item (Join-Path $agentDirectory 'README.md') (Join-Path $bundle 'README-ming-agent.md')
    }

    New-Item -ItemType Directory -Path (Split-Path -Parent $outputPath) -Force | Out-Null
    Move-Item -LiteralPath $bundle -Destination $outputPath
    $archiveOutput = Join-Path (Split-Path -Parent $outputPath) ("Ming-Tea-" + $Version + "-windows-x86_64.zip")
    Compress-Archive -LiteralPath $outputPath -DestinationPath $archiveOutput -CompressionLevel Optimal
    $installerStage = Join-Path ([System.IO.Path]::GetTempPath()) ('ming-tea-installer-' + [guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Directory -Path (Join-Path $installerStage 'Ming Tea') -Force | Out-Null
        Get-ChildItem -LiteralPath $outputPath -Force | Copy-Item -Destination (Join-Path $installerStage 'Ming Tea') -Recurse -Force
        Copy-Item -LiteralPath (Join-Path $scriptDirectory 'ming-tea-installer.nsi') -Destination $installerStage
        $installerOutput = Join-Path (Split-Path -Parent $outputPath) ("Ming-Tea-" + $Version + "-windows-x86_64-setup.exe")
        Push-Location $installerStage
        try {
            & $nsis.Source ("-DOUT=" + $installerOutput) (Join-Path $installerStage 'ming-tea-installer.nsi')
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $installerOutput -PathType Leaf)) { throw 'NSIS failed to produce the Windows OTA installer.' }
        } finally { Pop-Location }
    } finally {
        if (Test-Path -LiteralPath $installerStage) { Remove-Item -LiteralPath $installerStage -Recurse -Force }
    }
    Write-Output "Created Windows x86_64 distributable at $outputPath"
    Write-Output "Created Windows OTA archive at $archiveOutput"
    Write-Output "Created Windows OTA installer at $installerOutput"
}
finally {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
