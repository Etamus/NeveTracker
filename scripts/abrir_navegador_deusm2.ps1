param(
    [Parameter(Mandatory)][ValidateSet('shopee', 'mercado_livre')][string]$Loja,
    [Parameter(Mandatory)][ValidatePattern('^S-1-[0-9-]+$')][string]$ServidorSid
)
$ErrorActionPreference = 'Stop'
if ($env:USERPROFILE -ne 'C:\Users\DEUSM2' -or [Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0) {
    throw 'A tarefa precisa da sessao interativa de DEUSM2.'
}
$browserPath = foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LocalAppData)) {
    if (!$base) { continue }
    foreach ($relative in @('Google\Chrome\Application\chrome.exe', 'Microsoft\Edge\Application\msedge.exe')) {
        $candidate = Join-Path $base $relative
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { $candidate }
    }
}
$executable = $browserPath | Select-Object -First 1
if (!$executable) { throw 'Instale Chrome ou Edge na VM.' }
$profileDir = Join-Path $env:USERPROFILE "AppData\Local\NeveTracker\Browsers\$Loja"
$portFile = Join-Path $profileDir 'DevToolsActivePort'
$browserProcess = Start-Process -FilePath $executable -WindowStyle Normal -PassThru -ArgumentList @(
    "--user-data-dir=`"$profileDir`"", '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
    '--no-first-run', '--no-default-browser-check', 'about:blank'
)
# Grant the backend read access to the rendezvous file alone, even when Chrome recreates it.
$serverIdentity = [Security.Principal.SecurityIdentifier]::new($ServidorSid)
$rule = [Security.AccessControl.FileSystemAccessRule]::new($serverIdentity, 'Read', 'Allow')
$deadline = [DateTime]::UtcNow.AddSeconds(17)
do {
    Start-Sleep -Milliseconds 250
    if (Test-Path -LiteralPath $portFile -PathType Leaf) {
        $lines = @(Get-Content -LiteralPath $portFile -ErrorAction SilentlyContinue)
        if ($lines.Count -ne 2 -or $lines[0] -notmatch '^\d{1,5}$' -or $lines[1] -notmatch '^/devtools/browser/[a-fA-F0-9-]{36}$') { continue }
        $address = '127.0.0.1:' + $lines[0]
        try { $version = Invoke-RestMethod "http://$address/json/version" -TimeoutSec 1 -MaximumRedirection 0 } catch { continue }
        if ($version.webSocketDebuggerUrl -ne ('ws://' + $address + $lines[1])) { continue }
        $acl = Get-Acl -LiteralPath $portFile
        $acl.AddAccessRule($rule)
        Set-Acl -LiteralPath $portFile -AclObject $acl
        $browserProcess.WaitForExit()
        exit 0
    }
} while ([DateTime]::UtcNow -lt $deadline)
throw 'O navegador nao disponibilizou DevToolsActivePort no perfil da loja.'
