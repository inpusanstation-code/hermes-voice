param(
    [string]$Mode = "all",
    [string]$Process = "",
    [string]$WindowTitle = "",
    [string]$Name = "",
    [string]$App = "",
    [string]$Query = "",
    [string]$Filter = "",
    [Parameter(ValueFromRemainingArguments = $true)] $Rest
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Mode = $Mode.ToLower()
$target = @($Name, $App, $Query, $Process, $WindowTitle, $Filter, ($Rest -join " ")) | Where-Object { $_ } | Select-Object -First 1
$py = "C:\Users\incho\AppData\Local\hermes\tools\python-3.14.7+20260901-win32-x64\python.exe"
$lister = "C:\Users\incho\Documents\Hermes_Workspace\list_installed.py"
$env:PYTHONIOENCODING = "utf-8"

# Apps & games by their spoken name (메모장, 크롬, 림월드 ...): Windows built-ins, Start-menu apps, Steam/Epic/Xbox.
if ($Mode -in @("open", "launch", "run", "start", "app", "game", "exec")) {
    & $py $lister open "$target"
    exit $LASTEXITCODE
}
# A YouTube channel's newest upload: -Mode latest -Name "위폴" | "@handle" | channel URL (reads the channel's feed)
if ($Mode -in @("shorts", "latest-shorts")) {                # 숏츠: the channel's newest Short
    & $py $lister latest "$target" --kind shorts
    exit $LASTEXITCODE
}
if ($Mode -in @("size", "disk", "gamesize")) {              # 설치된 게임 용량: -Mode size -Name "크림슨 데저트"
    & $py $lister size "$target"
    exit $LASTEXITCODE
}
if ($Mode -in @("channel", "youtube-channel")) {            # 채널 페이지: -Mode channel -Name "위폴" | "@handle"
    & $py $lister channel "$target"
    exit $LASTEXITCODE
}
if ($Mode -in @("latest", "newest", "youtube-latest")) {      # 동영상: newest regular video (no Shorts/lives)
    & $py $lister latest "$target"
    exit $LASTEXITCODE
}
if ($Mode -in @("close", "quit", "exit", "kill", "stop", "shut", "end")) {
    & $py $lister close "$target"                       # browser tab (Ctrl+W) / app or game window (polite close)
    exit $LASTEXITCODE
}
if ($Mode -in @("find", "search", "apps", "programs", "installed", "list") -and $target) {
    & $py $lister open "$target" --dry-run              # what it would open; nothing is started
    if ($LASTEXITCODE -eq 0) { "열려면: -Mode open -Name `"$target`"" }
    exit $LASTEXITCODE
}
if ($Mode -in @("apps", "programs", "installed")) { & $py $lister apps; exit $LASTEXITCODE }
if ($Mode -eq "games") { & $py $lister games; exit $LASTEXITCODE }

$known = @("all", "sysinfo", "topmem", "tabs", "screenshot", "latest", "shorts", "channel", "size")
if ($Mode -notin $known) {
    "알 수 없는 모드 '$Mode'. 사용법: -Mode sysinfo | topmem | tabs | screenshot [-Process firefox] | " +
    "open -Name <앱/게임/사이트 이름> | close -Name <이름> | find -Name <이름> | games | apps"
    exit 2
}

Add-Type @"
using System;
using System.Runtime.InteropServices;

public class Win32Helper {
    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern void SwitchToThisWindow(IntPtr hWnd, bool fAltTab);

    [DllImport("user32.dll")]
    public static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

    public static void ForceForeground(IntPtr hWnd) {
        if (IsIconic(hWnd)) {
            ShowWindow(hWnd, 9); // SW_RESTORE
        } else {
            ShowWindow(hWnd, 5); // SW_SHOW
        }
        keybd_event(0xA4, 0, 0, UIntPtr.Zero);
        SetForegroundWindow(hWnd);
        SwitchToThisWindow(hWnd, true);
        keybd_event(0xA4, 0, 2, UIntPtr.Zero);
    }
}
"@

[Win32Helper]::SetProcessDPIAware() | Out-Null

if ($Mode -eq "sysinfo") {
    Write-Output "=== [SYSTEM HARDWARE & RESOURCE SUMMARY] ==="
    $os = Get-CimInstance Win32_OperatingSystem
    $totMB = [math]::Round($os.TotalVisibleMemorySize / 1KB, 1)
    $freeMB = [math]::Round($os.FreePhysicalMemory / 1KB, 1)
    $usedMB = [math]::Round($totMB - $freeMB, 1)
    $ramPct = [math]::Round(($usedMB / $totMB) * 100, 1)
    $cpuLoad = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average
    Write-Output ("CPU Load: {0}%" -f $cpuLoad)
    Write-Output ("RAM Usage: {0} MB / {1} MB ({2}% used, {3} MB free)" -f $usedMB, $totMB, $ramPct, $freeMB)

    Write-Output "`n=== [DISK DRIVES] ==="
    Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Used -ne $null } | ForEach-Object {
        $uGB = [math]::Round($_.Used / 1GB, 1)
        $fGB = [math]::Round($_.Free / 1GB, 1)
        $tGB = [math]::Round(($_.Used + $_.Free) / 1GB, 1)
        Write-Output ("Drive {0}: Used {1} GB / Total {2} GB (Free: {3} GB)" -f $_.Name, $uGB, $tGB, $fGB)
    }

    Write-Output "`n=== [GPU STATUS] ==="
    nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv
}

if ($Mode -eq "topmem") {
    $os = Get-CimInstance Win32_OperatingSystem
    $totMB = $os.TotalVisibleMemorySize / 1KB
    $freeMB = $os.FreePhysicalMemory / 1KB
    $usedMB = $totMB - $freeMB
    Write-Output ("=== [TOP 15 MEMORY CONSUMING PROCESSES (Total RAM: {0:N0} MB, Used: {1:N0} MB / {2:N1}%)] ===" -f $totMB, $usedMB, (($usedMB/$totMB)*100))
    Get-Process | Group-Object ProcessName | ForEach-Object {
        $sumMB = ($_.Group | Measure-Object WorkingSet64 -Sum).Sum / 1MB
        [PSCustomObject]@{
            ProcessName = $_.Name
            Instances   = $_.Count
            Memory_MB   = [math]::Round($sumMB, 1)
            RAM_Percent = [math]::Round(($sumMB / $totMB) * 100, 2)
        }
    } | Sort-Object Memory_MB -Descending | Select-Object -First 15 | Format-Table -AutoSize
}

if ($Mode -eq "tabs" -or $Mode -eq "all") {
    Write-Output "=== [1] OPEN DESKTOP WINDOWS ==="
    Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } | ForEach-Object {
        Write-Output ("- [{0} (PID:{1})] {2}" -f $_.ProcessName, $_.Id, $_.MainWindowTitle)
    }

    Write-Output "`n=== [2] BROWSER TABS & URLS (Firefox / Chrome / Edge) ==="
    try {
        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes
        $browsers = Get-Process -Name firefox, chrome, msedge, brave -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 }
        foreach ($b in $browsers) {
            Write-Output ("* Browser: {0} (Active Window Title: {1})" -f $b.ProcessName, $b.MainWindowTitle)
            $el = [System.Windows.Automation.AutomationElement]::FromHandle($b.MainWindowHandle)
            
            $tabCond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::TabItem
            )
            $tabs = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCond)
            foreach ($t in $tabs) {
                if ($t.Current.Name) {
                    Write-Output ("  [Tab] " + $t.Current.Name)
                }
            }

            $docCond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::Document
            )
            $docs = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $docCond)
            foreach ($d in $docs) {
                $vp = $null
                if ($d.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
                    $val = $vp.Current.Value
                    if ($val -and $val -ne "about:newtab" -and $val -ne "about:blank") {
                        Write-Output ("  [URL] ({0}) -> {1}" -f $d.Current.Name, $val)
                    }
                }
            }
        }
    } catch {
        Write-Output ("Browser UIAutomation note: " + $_.Exception.Message)
    }
}

if ($Mode -eq "screenshot" -or $Mode -eq "all") {
    $targetProc = $null
    if ($Process) {
        $targetProc = Get-Process -Name $Process -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    } elseif ($WindowTitle) {
        $targetProc = Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -match $WindowTitle } | Select-Object -First 1
    }

    if ($targetProc) {
        Write-Output ("`nBrought window to foreground: {0} ({1})" -f $targetProc.ProcessName, $targetProc.MainWindowTitle)
        [Win32Helper]::ForceForeground($targetProc.MainWindowHandle)
        Start-Sleep -Milliseconds 700
    }

    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing

    $outDir = "C:\Users\incho\Documents\Hermes_Workspace\screenshots"
    if (-not (Test-Path $outDir)) {
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    }

    $ts = Get-Date -Format "yyyyMMdd_HHmmss"
    $outPath = Join-Path $outDir ("screenshot_{0}.png" -f $ts)

    $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bmp = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height)
    $graphics = [System.Drawing.Graphics]::FromImage($bmp)
    $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
    $bmp.Save($outPath, [System.Drawing.Imaging.ImageFormat]::Png)
    $graphics.Dispose()
    $bmp.Dispose()

    $mediaPath = $outPath -replace "\\", "/"
    Write-Output ("`nScreenshot saved: " + $mediaPath)
    Write-Output ("MEDIA:" + $mediaPath)
}
exit 0
