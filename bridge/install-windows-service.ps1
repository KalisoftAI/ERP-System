param(
    [Parameter(Mandatory = $true)][string]$ConfigPath,
    [string]$PythonExe = "python",
    [string]$InstallDir = "C:\Program Files\Kalika\WeighingBridge",
    [string]$DataDir = "C:\ProgramData\Kalika\WeighingBridge",
    [string]$ServiceName = "KalikaWeighingBridge",
    [string]$TokenEnvVar = "KALIKA_BRIDGE_TOKEN",
    [SecureString]$BridgeToken
)

$ErrorActionPreference = "Stop"

function Assert-Administrator {
    $principal = New-Object Security.Principal.WindowsPrincipal(
        [Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run PowerShell as Administrator to install a Windows Service."
    }
}

function Invoke-Native {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$File failed with exit code $LASTEXITCODE"
    }
}

function Convert-SecureStringToText {
    param([SecureString]$Secret)
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secret)
    try {
        [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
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

Assert-Administrator

if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Bridge config not found: $ConfigPath"
}
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SourcePackage = Join-Path $SourceDir "kalika_weighing_bridge"
if (-not (Test-Path -LiteralPath $SourcePackage -PathType Container)) {
    throw "Bridge package not found: $SourcePackage"
}

$pythonCommand = Get-Command $PythonExe -ErrorAction Stop
$PythonExe = $pythonCommand.Source

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $DataDir "logs") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $DataDir "data") | Out-Null

Copy-Item -LiteralPath (Join-Path $SourceDir "requirements.txt") `
    -Destination (Join-Path $InstallDir "requirements.txt") -Force

$DestPackage = Join-Path $InstallDir "kalika_weighing_bridge"
if (Test-Path -LiteralPath $DestPackage) {
    Remove-Item -LiteralPath $DestPackage -Recurse -Force
}
Copy-Item -LiteralPath $SourcePackage -Destination $DestPackage -Recurse -Force

$VenvDir = Join-Path $InstallDir ".venv"
if (-not (Test-Path -LiteralPath $VenvDir)) {
    Invoke-Native $PythonExe @("-m", "venv", $VenvDir)
}
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    throw "Virtual environment Python not found: $VenvPython"
}
Invoke-Native $VenvPython @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Native $VenvPython @("-m", "pip", "install", "-r",
    (Join-Path $InstallDir "requirements.txt"))

# The Windows Service reads the config path from a machine-level variable.
[Environment]::SetEnvironmentVariable("KALIKA_BRIDGE_CONFIG", $ConfigPath, "Machine")
$env:KALIKA_BRIDGE_CONFIG = $ConfigPath

if ($PSBoundParameters.ContainsKey("BridgeToken")) {
    # Interactive SecureString avoids placing the secret in shell history.
    $plainToken = Convert-SecureStringToText -Secret $BridgeToken
    [Environment]::SetEnvironmentVariable($TokenEnvVar, $plainToken, "Machine")
    Set-Item -Path "Env:$TokenEnvVar" -Value $plainToken
    $plainToken = $null
}
elseif ([string]::IsNullOrWhiteSpace(
        [Environment]::GetEnvironmentVariable($TokenEnvVar, "Machine"))) {
    Write-Warning "No machine-level $TokenEnvVar is set. The Bridge will receive and queue weights, but ERP forwarding will retry until the credential is configured."
}

# LocalSystem service identity; remove inherited broad ProgramData permissions.
Protect-Path $InstallDir
Protect-Path $DataDir
Protect-Path (Join-Path $DataDir "logs")
Protect-Path (Join-Path $DataDir "data")
Protect-Path $ConfigPath

Push-Location $InstallDir
try {
    $existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($null -eq $existing) {
        Invoke-Native $VenvPython @("-m", "kalika_weighing_bridge",
            "--config", $ConfigPath, "install")
    }
    else {
        # Refresh the PythonClass string and auto-start configuration.
        Invoke-Native $VenvPython @("-m", "kalika_weighing_bridge",
            "--config", $ConfigPath, "update")
    }

    Invoke-Native "sc.exe" @("failure", $ServiceName, "reset=", "86400",
        "actions=", "restart/5000/restart/10000/restart/30000")

    $service = Get-Service -Name $ServiceName -ErrorAction Stop
    if ($service.Status -ne "Running") {
        Start-Service -Name $ServiceName -ErrorAction Stop
    }
    Wait-ServiceStatus -Name $ServiceName -Expected "Running"

    # CLI status must also succeed; otherwise the install is not healthy.
    Invoke-Native $VenvPython @("-m", "kalika_weighing_bridge",
        "--config", $ConfigPath, "status")
    Wait-ServiceStatus -Name $ServiceName -Expected "Running"
}
finally {
    Pop-Location
}

Write-Host "Kalika Bridge service installed and verified as Running."
