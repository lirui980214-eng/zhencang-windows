Set fso = CreateObject("Scripting.FileSystemObject")
wd  = WScript.Arguments(0)
cmd = fso.OpenTextFile(WScript.Arguments(1), 1, False, -1).ReadAll
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = wd
sh.Run cmd, 0, False
