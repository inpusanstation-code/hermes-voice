# Restart Hermes Voice only when no conversation is running; never force it.
param([int]$WaitSec = 300)
$vl = 'C:\Users\incho\Documents\Default Project\hermes-voice\logs\hermes-voice.log'

function Get-Idle {
    $lines = Get-Content $vl -Encoding UTF8 -Tail 400
    $stamp = { param($l) [datetime]::ParseExact($l.Substring(0, 19), 'yyyy-MM-dd HH:mm:ss', $null) }
    $start = $lines | Where-Object { $_ -match '^\d{4}-.* session start ' } | Select-Object -Last 1
    $end = $lines | Where-Object { $_ -match '^\d{4}-.* (session end |Hermes Voice started)' } | Select-Object -Last 1
    $quiet = ((Get-Date) - (Get-Item $vl).LastWriteTime).TotalSeconds -gt 20
    if (-not $start) { return $quiet }
    if (-not $end) { return $false }
    return $quiet -and ((& $stamp $end) -ge (& $stamp $start))
}

$deadline = (Get-Date).AddSeconds($WaitSec)
while (-not (Get-Idle)) {
    if ((Get-Date) -gt $deadline) { "NOT restarted: a conversation is still running"; exit 1 }
    Start-Sleep 5
}
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*hermes_voice.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep 2
Start-Process explorer.exe -ArgumentList "`"$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Hermes Voice.lnk`""
Start-Sleep 12
Get-Content $vl -Encoding UTF8 -Tail 8 | Where-Object { $_ -match 'Hermes Voice started|ERROR' } | Select-Object -Last 1
"restarted"
