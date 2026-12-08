Option Explicit
Dim shell, files, base, python, args
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
base = files.GetParentFolderName(WScript.ScriptFullName)
python = "C:\software\miniconda3\pythonw.exe"
If files.FileExists(python) Then
    args = Chr(34) & python & Chr(34) & " " & Chr(34) & base & "\app.py" & Chr(34) & " --open-browser"
    shell.CurrentDirectory = base
    shell.Run args, 0, False
Else
    shell.Run Chr(34) & base & "\start.cmd" & Chr(34), 1, False
End If
