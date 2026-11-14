"""Which commands would Hermes ask approval for / allow without asking (uses Hermes' own approval code)."""
import tools.approval_detection as d
import tools.approval_floors as f

PY = '"C:/Users/incho/AppData/Local/hermes/tools/python-3.14.7+20260901-win32-x64/python.exe"'
cases = [
    f'{PY} "C:/Users/incho/Documents/Hermes_Workspace/list_installed.py" games',
    f'{PY} "C:/Users/incho/Documents/Hermes_Workspace/list_installed.py" launch "RimWorld"',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode sysinfo',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode screenshot -Process firefox',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode open -Process 매모짱',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode open -Process "노트 패드"',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode sysinfo; Remove-Item C:/x',
    'powershell -NoProfile -Command "Get-Process | Stop-Process"',
]
for c in cases:
    dangerous = d.detect_dangerous_command(c)[0]
    allowed = f._command_matches_permanent_allowlist(c)
    verdict = "runs (allowlisted)" if dangerous and allowed else "asks approval" if dangerous else "runs (not risky)"
    print(f"{verdict:20} | {c[-75:]}")
