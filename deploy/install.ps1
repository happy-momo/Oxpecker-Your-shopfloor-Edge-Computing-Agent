# Oxpecker — one-command deployment for Windows industrial PCs.
#
#   powershell -ExecutionPolicy Bypass -File deploy\install.ps1
#   ... -Docker            force the Docker Desktop / Compose path
#   ... -Native            force the native venv path (no Docker needed)
#   ... -WithLLM           also deploy local inference (Ollama + model pull)
#   ... -WithSim           also deploy the press-line OPC UA simulator
#   ... -Demo              no PIN generated (loopback-only use)
#   ... -Port 8080
#   ... -NoAutostart       run now, but do not register the logon task
#
# What it does (both paths):
#   1. generates deploy\config.json from config.sample.json (OPC UA sources
#      pointing at the press-line simulator — swap "sources" for real plant
#      connectors later, or use the HMI's configuration editor at runtime);
#   2. generates a random hmi_pin and a Fernet OXPECKER_CREDENTIAL_KEY;
#   3. starts the service, health-checks /api/health, prints URL and PIN.
#
# Native path: venv + pip install + HMI build (Node needed for the build only),
# hidden background process, logon scheduled task for autostart. The win32
# Selector event-loop policy is built into oxpecker.cli — no extra setup.
# Re-running is idempotent: existing config/secret files are never overwritten.
#Requires -Version 5.1

[CmdletBinding()]
param(
    [switch]$Docker,
    [switch]$Native,
    [switch]$WithLLM,
    [switch]$WithSim,
    [switch]$Demo,
    [int]$Port = 8000,
    [switch]$NoAutostart
)

$ErrorActionPreference = 'Stop'
$ScriptDir = $PSScriptRoot
$RepoDir = Split-Path $ScriptDir -Parent
$TaskName = 'Oxpecker'
$Models = @('qwen3.5:4b', 'qwen3:4b-instruct')   # keep in sync with nanobot.runtime.json (thinking + fast)

function Say([string]$m)  { Write-Host "[install] $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "[install] $m" -ForegroundColor Yellow }
function Die([string]$m)  { Write-Host "[install] $m" -ForegroundColor Red; exit 1 }

function Have([string]$cmd) {
    return [bool](Get-Command $cmd -ErrorAction SilentlyContinue)
}

# The repo venv's python — cryptography is a hard dependency of oxpecker, so
# once the venv exists it can generate keys and patch JSON (Windows has no
# python3 alias and the system python may lack the dependency).
function VenvPython {
    $p = Join-Path $RepoDir '.venv\Scripts\python.exe'
    if (Test-Path $p) { return $p }
    return $null
}

function New-Pin {
    -join (1..6 | ForEach-Object { Get-Random -Minimum 0 -Maximum 10 })
}

function New-FernetKey {
    $py = VenvPython
    if ($py) {
        $k = & $py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
        if ($LASTEXITCODE -eq 0 -and $k) { return $k.Trim() }
    }
    # Fernet key = urlsafe-base64 of 32 random bytes; no dependency needed
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
}

# ---------------------------------------------------------------- config --
function Ensure-Config([string]$Dest) {
    if ((Test-Path $Dest) -and (Get-Item $Dest).Length -gt 0) {
        Say "config exists, kept: $Dest"
        return
    }
    Copy-Item (Join-Path $RepoDir 'config.sample.json') $Dest
    # defaults.config_path resolves relative to the config file's directory —
    # the runtime config must sit next to it (same rule as the Dockerfile).
    Copy-Item (Join-Path $RepoDir 'nanobot.runtime.json') (Join-Path $ScriptDir 'nanobot.runtime.json') -Force
    $cfg = Get-Content $Dest -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Demo) {
        Warn "-Demo: no PIN; keep the service loopback-only or behind a proxy"
        $cfg.hmi_pin = 'none'
        $cfg.hmi_host = '127.0.0.1'
    } else {
        $pin = New-Pin
        $cfg.hmi_pin = $pin
        Say "hmi_pin generated: $pin  (also readable in $Dest)"
    }
    $cfg.hmi_port = $Port
    # PS 5.1's `-Encoding UTF8` writes a BOM, which python's json.load rejects
    # — write UTF-8 without BOM explicitly.
    $json = $cfg | ConvertTo-Json -Depth 20
    [System.IO.File]::WriteAllText($Dest, $json, (New-Object System.Text.UTF8Encoding($false)))
    Say "config written: $Dest (OPC UA sources -> press-line simulator; edit `"sources`" for real plant connectors)"
}

function Ensure-EnvFile([string]$Path, [string]$Key) {
    # docker compose .env / native launcher secret — never committed
    if ((Test-Path $Path) -and (Get-Item $Path).Length -gt 0) {
        Say "secrets file exists, kept: $Path"
        return
    }
    @(
        '# Oxpecker deploy secrets — keep out of any backup that leaves the host'
        "OXPECKER_CREDENTIAL_KEY=$Key"
        "OXPECKER_PORT=$Port"
    ) | Set-Content $Path -Encoding ascii
    Say "Fernet credential key generated: $Path"
}

function Wait-Healthy([int]$Port, [int]$Tries = 60) {
    Say "waiting for /api/health..."
    for ($i = 0; $i -lt $Tries; $i++) {
        try {
            $r = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 4
            if ($r) { return $true }
        } catch { Start-Sleep 2 }
    }
    return $false
}

function Show-Summary([string]$Pin, [string]$Data, [string]$Logs, [string]$StopCmd) {
    Write-Host ''
    Write-Host '──────────────────────────────────────────────────────────────'
    Write-Host '  Oxpecker is up.'
    Write-Host "    URL:      http://<host-ip>:$Port/"
    Write-Host "    PIN:      $Pin"
    Write-Host "    data:     $Data"
    Write-Host "    logs:     $Logs"
    Write-Host "    stop:     $StopCmd"
    Write-Host '──────────────────────────────────────────────────────────────'
}

# ------------------------------------------------------------------ llm --
# Native -WithLLM: Ollama for Windows on the host; the runtime config's
# 127.0.0.1:11434 default then just works. Pulls run in a background job —
# GBs on first run; the agent degrades gracefully until the models land.
function Setup-OllamaNative {
    if (-not (Have 'ollama')) {
        if (Have 'winget') {
            Say 'installing Ollama via winget...'
            winget install --id Ollama.Ollama --silent --accept-source-agreements --accept-package-agreements
            $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                        [Environment]::GetEnvironmentVariable('Path', 'User')
        }
        if (-not (Have 'ollama')) {
            Die 'Ollama not found — install from https://ollama.com/download/windows then re-run with -WithLLM'
        }
    } else {
        Say 'ollama already installed'
    }
    $up = $false
    try { Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 | Out-Null; $up = $true } catch {}
    if (-not $up) {
        Say 'starting ollama serve...'
        Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden
        for ($i = 0; $i -lt 30; $i++) {
            try { Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 | Out-Null; $up = $true; break }
            catch { Start-Sleep 2 }
        }
    }
    if (-not $up) { Die 'ollama not answering on 127.0.0.1:11434 — start it manually, then re-run' }
    $pullLog = Join-Path $ScriptDir 'ollama-pull.log'
    Say "pulling models in the background: $($Models -join ', ') (log: $pullLog)"
    Start-Job -Name 'oxpecker-ollama-pull' -ScriptBlock {
        param($models, $log)
        foreach ($m in $models) { & ollama pull $m *>> $log }
    } -ArgumentList $Models, $pullLog | Out-Null
}

# ------------------------------------------------------------------- sim --
# Native -WithSim: the press-line simulator as a hidden background process
# from the repo venv, loopback-only — the sample config's
# opc.tcp://127.0.0.1:4840 sources then just work. A logon task reproduces it
# after reboot (same pattern as the agent itself).
function Setup-SimNative {
    $simTask = 'OxpeckerSim'
    $simLauncher = Join-Path $ScriptDir 'run-pressline-sim.cmd'
    @"
@echo off
rem Generated by deploy\install.ps1 — press-line OPC UA simulator (evaluation).
cd /d "$RepoDir"
".venv\Scripts\python.exe" -m simulation.pressline --bind 127.0.0.1 --port 4840 >> "$ScriptDir\pressline-sim.log" 2>> "$ScriptDir\pressline-sim.err.log"
"@ | Set-Content $simLauncher -Encoding ascii

    # stop a previous simulator on 4840 (idempotent re-run)
    $old = @(Get-NetTCPConnection -State Listen -LocalPort 4840 -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($procId in $old) {
        if ($procId -gt 0) {
            Warn "port 4840 busy (pid $procId) — stopping the previous simulator"
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
    if ($old) { Start-Sleep 1 }
    Start-Process -FilePath $simLauncher -WindowStyle Hidden
    Say 'press-line simulator starting: opc.tcp://127.0.0.1:4840'

    if (-not $NoAutostart) {
        $action = New-ScheduledTaskAction -Execute $simLauncher
        $trigger = New-ScheduledTaskTrigger -AtLogOn
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName $simTask -Action $action -Trigger $trigger `
            -Settings $settings -Force | Out-Null
        Say "simulator autostart registered: scheduled task '$simTask'"
    }
    Say 'point HMI sources at opc.tcp://127.0.0.1:4840 (node table: simulation/README.md)'
}

# ---------------------------------------------------------------- docker --
function Deploy-Docker {
    if (-not (Have 'docker')) { Die 'docker not found — install Docker Desktop, or re-run with -Native' }
    & docker compose version *> $null
    if ($LASTEXITCODE -ne 0) { Die 'docker compose plugin missing — update Docker Desktop' }

    $cfgPath = Join-Path $ScriptDir 'config.json'
    $envPath = Join-Path $ScriptDir '.env'
    Ensure-Config $cfgPath
    Ensure-EnvFile $envPath (New-FernetKey)

    $composeArgs = @('compose')
    if ($WithLLM) {
        $envContent = Get-Content $envPath -Raw
        if ($envContent -notmatch 'OXPECKER_OLLAMA_API_BASE=') {
            Add-Content $envPath 'OXPECKER_OLLAMA_API_BASE=http://ollama:11434/v1' -Encoding ascii
        }
        $composeArgs += @('--profile', 'llm')
    }
    if ($WithSim) {
        # standalone simulator container; the agent reaches it by compose
        # service name (its own loopback is NOT the host's), so rewrite the
        # fresh sample config's endpoint accordingly
        $composeArgs += @('--profile', 'sim')
        $rewrite = @'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1])
c = json.loads(p.read_text(encoding="utf-8"))
for s in c.get("sources", []):
    if s.get("url", "").startswith("opc.tcp://127.0.0.1:4840"):
        s["url"] = "opc.tcp://pressline-sim:4840"
p.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
'@
        $py = VenvPython
        if ($py) {
            $rewrite | & $py - $cfgPath
            if ($LASTEXITCODE -ne 0) { Die 'config endpoint rewrite failed' }
        } else {
            # python-free hosts: the sample URLs are plain text, safe to swap
            $raw = [System.IO.File]::ReadAllText($cfgPath)
            $raw = $raw.Replace('opc.tcp://127.0.0.1:4840', 'opc.tcp://pressline-sim:4840')
            [System.IO.File]::WriteAllText($cfgPath, $raw, (New-Object System.Text.UTF8Encoding($false)))
        }
        Say 'config sources repointed to opc.tcp://pressline-sim:4840 (compose network)'
    }

    New-Item -ItemType Directory -Force (Join-Path $ScriptDir 'data') | Out-Null
    Say 'building & starting (first build compiles the HMI — a few minutes)...'
    Push-Location $ScriptDir
    try {
        & docker @composeArgs up -d --build
        if ($LASTEXITCODE -ne 0) { Die 'docker compose up failed — see the output above' }
    } finally { Pop-Location }
    if ($WithLLM) {
        Say 'model pull runs in the background (GBs on first run): docker logs -f oxpecker-ollama-init'
    }

    if (-not (Wait-Healthy $Port)) { Die 'health check failed — run: docker logs oxpecker' }
    $pin = (Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json).hmi_pin
    Show-Summary $pin (Join-Path $ScriptDir 'data') 'docker logs -f oxpecker' `
        "(cd $ScriptDir; docker compose down)"
}

# ---------------------------------------------------------------- native --
function Find-Python {
    # prefer the repo venv; else a system python 3.11/3.12 (py launcher first)
    $py = VenvPython
    if ($py) { return $py }
    foreach ($cand in @('py -3.11', 'py -3.12', 'python')) {
        $parts = $cand.Split(' ')
        $exe = $parts[0]
        if (-not (Have $exe)) { continue }
        # no embedded double quotes in the probe: PS 5.1 strips them when
        # passing args to native exes, which turned the code into invalid
        # python and failed the probe on machines that DO have 3.11/3.12
        $args = @($parts | Select-Object -Skip 1) + @('-c', 'import sys; print(chr(46).join(str(x) for x in sys.version_info[:2]))')
        $ver = & $exe @args 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -match '^3\.(11|12)$') { return $cand }
    }
    return $null
}

function Deploy-Native {
    $py = Find-Python
    if (-not $py) { Die 'python 3.11/3.12 not found — install from python.org (check "Add to PATH"), then re-run' }

    $venvPy = VenvPython
    if (-not $venvPy) {
        Say "creating venv (base: $py)..."
        $parts = $py.Split(' ')
        $exe = $parts[0]
        $args = @($parts | Select-Object -Skip 1) + @('-m', 'venv', (Join-Path $RepoDir '.venv'))
        & $exe @args
        if ($LASTEXITCODE -ne 0) { Die 'venv creation failed' }
        $venvPy = VenvPython
    }
    Say 'installing python package (first run downloads dependencies)...'
    & $venvPy -m pip install -q -e $RepoDir
    if ($LASTEXITCODE -ne 0) { Die 'pip install failed — see the output above' }

    # HMI bundle — Node is needed for the build only, never at runtime.
    # Always rebuild when npm exists: a previously-built dist goes stale the
    # moment hmi/src moves (upgrade, git pull), and the SPA has no banner that
    # would reveal it. Keeping the old bundle here shipped an outdated UI.
    $dist = Join-Path $RepoDir 'hmi\dist'
    if (Have 'npm') {
        Say 'building HMI bundle (npm ci + build)...'
        Push-Location (Join-Path $RepoDir 'hmi')
        try {
            & cmd /c 'npm ci --no-audit --no-fund && npm run build'
            if ($LASTEXITCODE -ne 0) { Die 'HMI build failed — see the output above' }
        } finally { Pop-Location }
    } elseif ((Test-Path $dist) -and (Get-ChildItem $dist -ErrorAction SilentlyContinue)) {
        Warn "npm not found — keeping the existing (possibly stale) bundle: $dist"
        Warn '  install Node 20, then re-run this installer to rebuild it'
    } else {
        Warn 'npm not found — the HMI will serve the frontend-not-built hint'
        Warn '  install Node 20, then: cd hmi; npm ci; npm run build'
    }

    $cfgPath = Join-Path $ScriptDir 'config.json'
    Ensure-Config $cfgPath
    $keyPath = Join-Path $ScriptDir 'credential.key'
    if ((Test-Path $keyPath) -and (Get-Item $keyPath).Length -gt 0) {
        Say "credential key exists, kept: $keyPath"
    } else {
        New-FernetKey | Set-Content $keyPath -Encoding ascii -NoNewline
        Say "Fernet credential key generated: $keyPath"
    }

    # launcher cmd — the scheduled task and the immediate start share it, so
    # a reboot reproduces exactly this environment (key, timeout, log files)
    $launcher = Join-Path $ScriptDir 'run-oxpecker.cmd'
    @"
@echo off
rem Generated by deploy\install.ps1 — starts Oxpecker with the deploy secrets.
set OXPECKER_CREDENTIAL_KEY=$(Get-Content $keyPath -Raw)
set NANOBOT_OPENAI_COMPAT_TIMEOUT_S=280
cd /d "$RepoDir"
".venv\Scripts\python.exe" -m oxpecker.cli web "$cfgPath" >> "$ScriptDir\oxpecker.log" 2>> "$ScriptDir\oxpecker.err.log"
"@ | Set-Content $launcher -Encoding ascii
    Say "launcher written: $launcher"

    # stop a previous instance on the same port (idempotent re-run)
    $old = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($procId in $old) {
        if ($procId -gt 0) {
            Warn "port $Port busy (pid $procId) — stopping the previous instance"
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
    if ($old) { Start-Sleep 2 }
    Start-Process -FilePath $launcher -WindowStyle Hidden
    Say 'service starting (hidden background process)...'

    if (-not $NoAutostart) {
        # logon task: survives reboot without a service manager (NSSM); runs
        # only when the deploying user logs on — for headless boots configure
        # "run whether user is logged on or not" in Task Scheduler manually.
        $action = New-ScheduledTaskAction -Execute $launcher
        $trigger = New-ScheduledTaskTrigger -AtLogOn
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
            -Settings $settings -Force | Out-Null
        Say "logon autostart registered: scheduled task '$TaskName' (remove: Unregister-ScheduledTask $TaskName)"
    }

    if ($WithLLM) { Setup-OllamaNative }
    if ($WithSim) { Setup-SimNative }

    if (-not (Wait-Healthy $Port)) {
        Die "health check failed — inspect: $ScriptDir\oxpecker.err.log"
    }
    $pin = (Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json).hmi_pin
    Show-Summary $pin (Join-Path $ScriptDir 'data') "Get-Content $ScriptDir\oxpecker.log -Wait" `
        "Stop-ScheduledTask $TaskName; (Get-NetTCPConnection -State Listen -LocalPort $Port).OwningProcess | ForEach-Object { Stop-Process -Id `$_ -Force }"
}

# ------------------------------------------------------------------- main --
if ($Docker -and $Native) { Die '-Docker and -Native are mutually exclusive' }
function Test-DockerCompose {
    if (-not (Have 'docker')) { return $false }
    & docker compose version *> $null
    return ($LASTEXITCODE -eq 0)
}
$mode = 'auto'
if ($Docker) { $mode = 'docker' }
elseif ($Native) { $mode = 'native' }
elseif (Test-DockerCompose) {
    $mode = 'docker'; Say 'docker detected → compose path (force the other: -Native)'
} else {
    $mode = 'native'; Say 'no docker → native venv path (force the other: -Docker)'
}

switch ($mode) {
    'docker' { Deploy-Docker }
    'native' { Deploy-Native }
}