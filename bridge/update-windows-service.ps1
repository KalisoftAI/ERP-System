param(
    [string]$InstallDir = "C:\Program Files\Kalika\WeighingBridge",
    [string]$DataDir = "C:\ProgramData\Kalika\WeighingBridge",
    [string]$ServiceName = "KalikaWeighingBridge",
    [int]$TcpPort = 8234,
    [int]$HeartbeatTimeoutSeconds = 120,
    [switch]$SkipHeartbeatCheck
)

$ErrorActionPreference = "Stop"

function Assert-Administrator {
    $principal = New-Object Security.Principal.WindowsPrincipal(
        [Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run PowerShell as Administrator to update a Windows Service."
    }
}

function Invoke-Native {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$File failed with exit code $LASTEXITCODE"
    }
}

function Protect-Path {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return
    }
    if (Test-Path -LiteralPath $Path -PathType Container) {
        Invoke-Native "icacls" @($Path, "/inheritance:r", "/grant:r",
            "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F")
    }
    else {
        Invoke-Native "icacls" @($Path, "/inheritance:r", "/grant:r",
            "*S-1-5-18:F", "*S-1-5-32-544:F")
    }
}

function Wait-ServiceStatus {
    param([string]$Name, [string]$Expected, [int]$TimeoutSeconds = 60)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
        if ($null -eq $service) {
            throw "Service '$Name' was not found."
        }
        if ($service.Status -eq $Expected) {
            return
        }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    throw "Service '$Name' did not reach '$Expected' within ${TimeoutSeconds}s (current: $($service.Status))."
}

function Stop-ServiceAndWait {
    param([string]$Name)
    $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($null -eq $service -or $service.Status -eq "Stopped") {
        return
    }
    Stop-Service -Name $Name -Force -ErrorAction Stop
    Wait-ServiceStatus -Name $Name -Expected "Stopped"
}

function Assert-TcpListening {
    param([int]$Port, [int]$TimeoutSeconds = 30)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($listener) {
            return
        }
        Start-Sleep -Seconds 1
    }
    throw "TCP port $Port is not listening after service start."
}

function Assert-HeartbeatDelivered {
    param([string]$DataDir, [datetime]$Since, [int]$TimeoutSeconds = 120)
    $logFile = Join-Path $DataDir "logs\bridge.log"
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $logFile -PathType Leaf) {
            $lines = Get-Content -LiteralPath $logFile -Tail 300 -ErrorAction SilentlyContinue
            foreach ($line in $lines) {
                if ($line -match '^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ .*Heartbeat delivered') {
                    try {
                        $stamp = [datetime]::ParseExact($Matches[1],
                            'yyyy-MM-dd HH:mm:ss', $null)
                    }
                    catch {
                        continue
                    }
                    if ($stamp -ge $Since) {
                        return
                    }
                }
            }
        }
        Start-Sleep -Seconds 3
    }
    throw "No heartbeat delivery logged within ${TimeoutSeconds}s of service start."
}

function Copy-Contents {
    param([string]$Source, [string]$Destination)
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    Get-ChildItem -LiteralPath $Source -Force | Copy-Item `
        -Destination $Destination -Recurse -Force -ErrorAction Stop
}

Assert-Administrator

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SourcePackage = Join-Path $SourceDir "kalika_weighing_bridge"
$DestPackage = Join-Path $InstallDir "kalika_weighing_bridge"
$VenvPython = Join-Path $InstallDir ".venv\Scripts\python.exe"
$Requirements = Join-Path $InstallDir "requirements.txt"

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    throw "Bridge installation not found: $InstallDir"
}
if (-not (Test-Path -LiteralPath $SourcePackage -PathType Container)) {
    throw "Bridge package not found: $SourcePackage"
}
if (-not (Test-Path -LiteralPath $DataDir -PathType Container)) {
    throw "Bridge data directory not found: $DataDir"
}

$ConfigPath = $env:KALIKA_BRIDGE_CONFIG
if ([string]::IsNullOrWhiteSpace($ConfigPath)) {
    $ConfigPath = [Environment]::GetEnvironmentVariable("KALIKA_BRIDGE_CONFIG", "Machine")
}
if ([string]::IsNullOrWhiteSpace($ConfigPath) -or
    -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "KALIKA_BRIDGE_CONFIG is not set to an existing config file."
}

$service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
$serviceExists = $null -ne $service
if (-not $serviceExists) {
    throw "Service '$ServiceName' is not installed. Run install-windows-service.ps1 first."
}
$wasRunning = $service.Status -eq "Running"
$updateStart = Get-Date

# Backup root is a sibling of DataDir so copying DataDir cannot include itself.
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$BackupRoot = Join-Path (Split-Path -Parent $DataDir) ("WeighingBridge-backup-" + $stamp)
$BackupData = Join-Path $BackupRoot "data"
$BackupPackage = Join-Path $BackupRoot "installed-package"
New-Item -ItemType Directory -Force -Path $BackupRoot | Out-Null

$originalError = $null
try {
    Stop-ServiceAndWait -Name $ServiceName

    # Stop first, then copy WAL/SHM together with the main SQLite file.
    Copy-Item -LiteralPath $DataDir -Destination $BackupData -Recurse -Force -ErrorAction Stop
    if (Test-Path -LiteralPath $DestPackage -PathType Container) {
        Copy-Item -LiteralPath $DestPackage -Destination $BackupPackage -Recurse -Force -ErrorAction Stop
    }
    if (Test-Path -LiteralPath $Requirements -PathType Leaf) {
        Copy-Item -LiteralPath $Requirements -Destination (Join-Path $BackupRoot "requirements.txt") -Force -ErrorAction Stop
    }

    Remove-Item -LiteralPath $DestPackage -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Item -LiteralPath $SourcePackage -Destination $DestPackage -Recurse -Force -ErrorAction Stop
    Copy-Item -LiteralPath (Join-Path $SourceDir "requirements.txt") `
        -Destination $Requirements -Force -ErrorAction Stop

    Invoke-Native $VenvPython @("-m", "pip", "install", "-r", $Requirements)
    if ($serviceExists) {
        Invoke-Native $VenvPython @("-m", "kalika_weighing_bridge",
            "--config", $ConfigPath, "update")
    }

    Protect-Path $InstallDir
    Protect-Path $DataDir
    Protect-Path $ConfigPath

    Invoke-Native $VenvPython @("-m", "kalika_weighing_bridge",
        "--config", $ConfigPath, "status")

    if ($wasRunning) {
        Start-Service -Name $ServiceName -ErrorAction Stop
        Wait-ServiceStatus -Name $ServiceName -Expected "Running"
        Assert-TcpListening -Port $TcpPort
        if (-not $SkipHeartbeatCheck) {
            Assert-HeartbeatDelivered -DataDir $DataDir `
                -Since $updateStart -TimeoutSeconds $HeartbeatTimeoutSeconds
        }
    }
    else {
        Wait-ServiceStatus -Name $ServiceName -Expected "Stopped"
    }
}
catch {
    $originalError = $_

    try {
        Stop-ServiceAndWait -Name $ServiceName

        if (Test-Path -LiteralPath $BackupPackage -PathType Container) {
            Remove-Item -LiteralPath $DestPackage -Recurse -Force -ErrorAction SilentlyContinue
            Copy-Item -LiteralPath $BackupPackage -Destination $DestPackage -Recurse -Force -ErrorAction Stop
        }
        $savedRequirements = Join-Path $BackupRoot "requirements.txt"
        if (Test-Path -LiteralPath $savedRequirements -PathType Leaf) {
            Copy-Item -LiteralPath $savedRequirements -Destination $Requirements -Force -ErrorAction Stop
        }
        if (Test-Path -LiteralPath $BackupData -PathType Container) {
            Get-ChildItem -LiteralPath $DataDir -Force | Remove-Item -Recurse -Force
            Copy-Contents -Source $BackupData -Destination $DataDir
        }
        if ($serviceExists) {
            Invoke-Native $VenvPython @("-m", "kalika_weighing_bridge",
                "--config", $ConfigPath, "update")
        }
        if ($wasRunning) {
            Start-Service -Name $ServiceName -ErrorAction Stop
            Wait-ServiceStatus -Name $ServiceName -Expected "Running"
        }
    }
    catch {
        Write-Error "Rollback also failed: $($_.Exception.Message)"
    }

    throw $originalError
}

Write-Host "Kalika Bridge update completed. Backup: $BackupRoot"
