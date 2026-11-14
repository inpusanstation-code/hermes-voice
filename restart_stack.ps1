# Restart Hermes gateway + Strata game watcher + Hermes Voice once the user is idle.
$vl = 'C:\Users\incho\Documents\Default Project\hermes-voice\logs\hermes-voice.log'
$al = 'C:\Users\incho\AppData\Local\hermes\logs\agent.log'
for ($i = 0; $i -lt 72; $i++) {
    $last = Get-Content $vl -Encoding UTF8 -Tail 300 | Where-Object { $_ -match 'session (start|end)' } | Select-Object -Last 1
    $idleV = ((Get-Date) - (Get-Item $vl).LastWriteTime).TotalSeconds
    $idleA = ((Get-Date) - (Get-Item $al).LastWriteTime).TotalSeconds
    if ($last -match 'session end' -and $idleV -gt 20 -and $idleA -gt 30) { break }
    Start-Sleep 5
}
"idle after $($i * 5)s"

# 1) game watcher (Windows PowerShell 5 process running the .ps1)
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.CommandLine -like '*Strata_GameWatcher.ps1*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; "watcher $($_.ProcessId) stopped" }

# 2) Hermes gateway (Discord + API server)
$gwPid = (Get-Content 'C:\Users\incho\AppData\Local\hermes\gateway.pid' -Raw | ConvertFrom-Json -ErrorAction SilentlyContinue).pid
if (-not $gwPid) { $gwPid = [int](Get-Content 'C:\Users\incho\AppData\Local\hermes\gateway.pid' -Raw) }
if ($gwPid) { Stop-Process -Id $gwPid -Force -ErrorAction SilentlyContinue; "gateway $gwPid stopped" }

# 3) voice app
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*hermes_voice.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; "voice $($_.ProcessId) stopped" }

Start-Sleep 3
Start-Process explorer.exe -ArgumentList '"C:\Users\incho\AppData\Local\hermes\gateway-service\Hermes_Gateway.vbs"'
Start-Process explorer.exe -ArgumentList "`"$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Strata_Server.vbs`""
Start-Process explorer.exe -ArgumentList "`"$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Hermes Voice.lnk`""

for ($j = 0; $j -lt 24; $j++) {
    Start-Sleep 5
    try { Invoke-WebRequest http://127.0.0.1:8642/health -UseBasicParsing -TimeoutSec 3 | Out-Null; break } catch {}
}
"gateway healthy after ~$(($j + 1) * 5)s"
Get-Content 'C:\Users\incho\AppData\Local\Strata\launch\game_watcher.log' -Tail 2
Get-Content $vl -Encoding UTF8 -Tail 30 | Where-Object { $_ -match 'echo cancellation|AEC|Hermes Voice started' } | Select-Object -Last 2
