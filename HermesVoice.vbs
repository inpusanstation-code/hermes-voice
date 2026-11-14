' Hermes Voice — tray voice assistant for the local Hermes agent (no console window)
Option Explicit
Dim sh, appDir
Set sh = CreateObject("WScript.Shell")
appDir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = appDir
sh.Run """" & appDir & "\.venv\Scripts\pythonw.exe"" """ & appDir & "\hermes_voice.py""", 0, False
