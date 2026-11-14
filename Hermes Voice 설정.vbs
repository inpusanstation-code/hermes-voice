' Hermes Voice settings panel (no console window)
Option Explicit
Dim sh, appDir
Set sh = CreateObject("WScript.Shell")
appDir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = appDir
sh.Run """" & appDir & "\.venv\Scripts\pythonw.exe"" """ & appDir & "\settings_panel.py""", 0, False
