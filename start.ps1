param(
    [switch]$Install,
    [switch]$Build
)

$ErrorActionPreference = 'Stop'
$launcherArguments = @()
if ($Install) { $launcherArguments += '--install' }
if ($Build) { $launcherArguments += '--build' }
& (Join-Path $PSScriptRoot 'start.cmd') @launcherArguments
exit $LASTEXITCODE
