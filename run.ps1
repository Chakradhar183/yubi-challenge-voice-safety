<#
.SYNOPSIS
  Windows PowerShell equivalent of the Makefile.

.EXAMPLE
  .\run.ps1 run          # one command, end to end (Docker)
  .\run.ps1 help         # list all commands

  If PowerShell blocks the script ("running scripts is disabled"), run once per terminal:
  Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
#>
param([string]$Command = "help")

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
$DbPort = @("-f", "docker-compose.yml", "-f", "docker-compose.db-port.yml")

function Invoke-Step([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "'$Exe $($Arguments -join ' ')' failed with exit code $LASTEXITCODE" }
}

function Get-Python {
    $venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    if (Test-Path $venv) { return $venv }
    return "python"
}

function Show-Urls {
    Write-Host ""
    Write-Host "Dashboard: http://localhost:8501   API docs: http://localhost:8000/docs" -ForegroundColor Green
}

switch ($Command) {
    # ---------------------------------------------------------------- Docker
    "run" {
        $start = Get-Date
        Invoke-Step docker @("compose", "build", "app")
        Invoke-Step docker @("compose", "run", "--rm", "app")
        Invoke-Step docker @("compose", "up", "-d", "api", "dashboard")
        Show-Urls
        Write-Host ("Finished in {0:N0} s. Stop with: .\run.ps1 down" -f ((Get-Date) - $start).TotalSeconds)
    }
    "build"     { Invoke-Step docker @("compose", "build", "app") }
    "test"      { Invoke-Step docker @("compose", "build", "app"); Invoke-Step docker @("compose", "run", "--rm", "app", "python", "-m", "pytest", "-q") }
    "up"        { Invoke-Step docker @("compose", "build", "app"); Invoke-Step docker @("compose", "up", "-d", "api", "dashboard"); Show-Urls }
    "down"      { Invoke-Step docker @("compose", "down") }
    "clean"     { Invoke-Step docker @("compose", "down", "-v") }
    "logs"      { Invoke-Step docker @("compose", "logs", "--tail", "100", "api", "dashboard") }
    "status"    { Invoke-Step docker @("compose", "ps") }
    "benchmark" { Invoke-Step docker @("compose", "build", "app"); Invoke-Step docker @("compose", "run", "--rm", "app", "python", "-m", "src.benchmarks.run") }

    # ------------------------------------------- local development (VS Code)
    "db"        { Invoke-Step docker (@("compose") + $DbPort + @("up", "-d", "db")); Write-Host "PostgreSQL on 127.0.0.1 (port from POSTGRES_HOST_PORT, default 5432)" }
    "db-stop"   { Invoke-Step docker @("compose", "stop", "db") }
    "init-db"   { Invoke-Step (Get-Python) @("-m", "src.cli", "init-db") }
    "api"       { Invoke-Step (Get-Python) @("-m", "uvicorn", "src.api.app:app", "--host", "127.0.0.1", "--port", "8000") }
    "dashboard" { Invoke-Step (Get-Python) @("-m", "streamlit", "run", "src/dashboard/app.py", "--server.port", "8501") }
    "test-local"{ Invoke-Step (Get-Python) @("-m", "pytest", "-q") }
    "samples"   { Invoke-Step (Get-Python) @("-m", "src.cli", "audit", "--store", "data/samples/conversations.json", "data/samples/conversations.csv", "data/samples/manual_transcript.txt") }
    "evaluate"  { Invoke-Step (Get-Python) @("-m", "src.dataset.evaluate", "--store", "data/evaluation/holdout.jsonl", "data/evaluation/challenge.jsonl") }
    "dataset"   { Invoke-Step (Get-Python) @("-m", "src.dataset.generate") }

    default {
        Write-Host @"
Usage: .\run.ps1 <command>

Docker (needs only Docker Desktop):
  run         build, test invariants, audit samples, evaluate, start API + dashboard
  test        full test suite in Docker
  up          start API + dashboard (data already stored)
  down        stop containers (data is kept)
  clean       stop containers AND delete the database volume
  logs        show recent API / dashboard logs
  status      list containers
  benchmark   run the benchmarks

Local development (Python 3.12 venv in .venv, PostgreSQL in Docker):
  db          start PostgreSQL in Docker, reachable on 127.0.0.1
  db-stop     stop PostgreSQL (data is kept)
  init-db     create the tables
  api         start FastAPI on http://127.0.0.1:8000   (Ctrl+C to stop)
  dashboard   start Streamlit on http://localhost:8501 (Ctrl+C to stop)
  test-local  run all tests with the local Python
  samples     audit + store the sample files
  evaluate    evaluate + store the held-out and challenge sets
  dataset     regenerate the datasets
"@
    }
}
