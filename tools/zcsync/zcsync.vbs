' Start the bundled zcsync helper without a console window.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
base = fso.GetParentFolderName(WScript.ScriptFullName)
tools = fso.GetParentFolderName(base)
app = fso.GetParentFolderName(tools)
node = fso.BuildPath(fso.BuildPath(app, "runtime\node"), "node.exe")
js = fso.BuildPath(base, "zcsync.js")
If fso.FileExists(node) And fso.FileExists(js) Then
  sh.Run """" & node & """ """ & js & """", 0, False
End If
