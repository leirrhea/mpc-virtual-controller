' Launch the MPC Virtual Controller without any console window.
Set sh = CreateObject("WScript.Shell")
scriptDir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = scriptDir
exePath = scriptDir & "\release\dist\MPC Virtual Controller.exe"
If CreateObject("Scripting.FileSystemObject").FileExists(exePath) Then
  sh.Run Chr(34) & exePath & Chr(34), 0, False
End If
