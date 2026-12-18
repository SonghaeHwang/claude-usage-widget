' Run the widget with no console window (double-click this file).
' Uses the project's .venv pythonw.exe; falls back to "uv run pythonw" if .venv is missing.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = dir
pyw = dir & "\.venv\Scripts\pythonw.exe"
If fso.FileExists(pyw) Then
    sh.Run """" & pyw & """ """ & dir & "\widget.py""", 0, False
Else
    sh.Run "uv run pythonw widget.py", 0, False
End If
