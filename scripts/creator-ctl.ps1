#!/usr/bin/env pwsh
# Creator Ops CLI (Windows PowerShell wrapper)
# Usage: .\scripts\creator-ctl.ps1 <subcommand> [options]

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path

$VenvPython = Join-Path $RepoRoot "venv\Scripts\python.exe"
$DotVenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (Test-Path $VenvPython) {
    $PythonExe = $VenvPython
} elseif (Test-Path $DotVenvPython) {
    $PythonExe = $DotVenvPython
} else {
    $PythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonCmd) {
        $PythonExe = $PythonCmd.Source
    } else {
        Write-Error "Python interpreter not found. Please prepare repo venv or install Python 3."
        exit 1
    }
}

$OldPythonPath = $env:PYTHONPATH
if ([string]::IsNullOrWhiteSpace($OldPythonPath)) {
    $env:PYTHONPATH = $RepoRoot
} else {
    $env:PYTHONPATH = "$RepoRoot;$OldPythonPath"
}

try {
    & $PythonExe -m console.creator_ctl @args
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $OldPythonPath
}
