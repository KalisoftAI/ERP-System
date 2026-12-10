param(
    [string]$Port = 'COM3',
    [int]$BaudRate = 9600,
    [int]$DataBits = 8,
    [ValidateSet('None','Even','Odd','Mark','Space')][string]$Parity = 'None',
    [ValidateSet(1,1.5,2)][double]$StopBits = 1,
    [int]$DurationSeconds = 10,
    [string]$OutFile = 'hardware-capture.jsonl',
    [string]$Delimiters = 'CRLF,LF,CR',
    [int]$MaxFrameBytes = 512
)

$parityMap = @{ None = [System.IO.Ports.Parity]::None; Even = [System.IO.Ports.Parity]::Even; Odd = [System.IO.Ports.Parity]::Odd; Mark = [System.IO.Ports.Parity]::Mark; Space = [System.IO.Ports.Parity]::Space }
$stopMap = @{ '1' = [System.IO.Ports.StopBits]::One; '1.5' = [System.IO.Ports.StopBits]::OnePointFive; '2' = [System.IO.Ports.StopBits]::Two }
$delimMap = @{ CRLF = [byte[]](13,10); LF = [byte[]](10); CR = [byte[]](13); NUL = [byte[]](0) }
$delims = @()
foreach ($name in ($Delimiters -split ',')) {
    $key = $name.Trim().ToUpperInvariant()
    if ($delimMap.ContainsKey($key)) { $delims += ,($delimMap[$key]) }
}

function Write-Event {
    param([hashtable]$Record)
    $Record['utc'] = (Get-Date).ToUniversalTime().ToString('o')
    $Record['source'] = 'hardware'
    $Record['port'] = $Port
    $Record['settings'] = "$BaudRate,$DataBits,$($Parity[0]),$StopBits"
    $line = $Record | ConvertTo-Json -Compress -Depth 5
    [System.IO.File]::AppendAllText((Resolve-Path -LiteralPath (Split-Path -Parent $OutFile)).Path + '\' + (Split-Path -Leaf $OutFile), $line + [Environment]::NewLine)
    Write-Host $line
}

$deadline = (Get-Date).AddSeconds($DurationSeconds)
$attempt = 0
while ((Get-Date) -lt $deadline) {
    $attempt++
    $sp = $null
    try {
        $sp = New-Object System.IO.Ports.SerialPort($Port, $BaudRate, $parityMap[$Parity], $DataBits, $stopMap[[string]$StopBits])
        $sp.ReadTimeout = 500
        $sp.Open()
        Write-Event @{ event = 'capture.opened'; attempt = $attempt }
        $buffer = New-Object System.Collections.Generic.List[byte]
        while ((Get-Date) -lt $deadline) {
            try {
                $value = $sp.ReadByte()
                if ($value -lt 0) { continue }
                $buffer.Add([byte]$value)
                $matched = $false
                foreach ($d in $delims) {
                    if ($buffer.Count -lt $d.Count) { continue }
                    $tail = $buffer.GetRange($buffer.Count - $d.Count, $d.Count).ToArray()
                    if ([System.Linq.Enumerable]::SequenceEqual([byte[]]$tail, [byte[]]$d)) {
                        $raw = $buffer.ToArray()
                        Write-Event @{
                            event = 'scan.frame'; frame_length = $raw.Length
                            raw_hex = ([System.BitConverter]::ToString($raw)).Replace('-', '')
                            ascii = [System.Text.Encoding]::ASCII.GetString($raw)
                            delimiter = ([System.BitConverter]::ToString($d)).Replace('-', '')
                        }
                        $buffer.Clear()
                        $matched = $true
                        break
                    }
                }
                if (-not $matched -and $buffer.Count -ge $MaxFrameBytes) {
                    Write-Event @{ event = 'scan.frame.invalid'; reason = 'MAX_FRAME_BYTES'; frame_length = $buffer.Count }
                    $buffer.Clear()
                }
            } catch [System.TimeoutException] {
            } catch [System.InvalidOperationException] {
                Write-Event @{ event = 'capture.disconnected'; error = $_.Exception.Message }
                break
            }
        }
        if ($buffer.Count -gt 0) {
            $raw = $buffer.ToArray()
            Write-Event @{ event = 'scan.frame.partial'; frame_length = $raw.Length; raw_hex = ([System.BitConverter]::ToString($raw)).Replace('-', ''); ascii = [System.Text.Encoding]::ASCII.GetString($raw) }
        }
    } catch {
        Write-Event @{ event = 'capture.open.failed'; attempt = $attempt; error = $_.Exception.Message }
        Start-Sleep -Seconds ([int][Math]::Min(4, [Math]::Pow(2, $attempt - 1)))
    } finally {
        if ($sp -and $sp.IsOpen) { $sp.Close() }
        if ($sp) { $sp.Dispose() }
    }
}
Write-Event @{ event = 'capture.finished' }
