' Silent launcher for the scheduled task.
' Why: with Windows Terminal as the default terminal, "powershell -WindowStyle Hidden"
' still gets a visible window. WshShell.Run with window style 0 keeps it invisible.
Set sh = CreateObject("WScript.Shell")
ps = WScript.Arguments(0)
exe = sh.ExpandEnvironmentStrings("%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe")
cmd = """" & exe & """ -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & ps & """"
sh.Run cmd, 0, False
