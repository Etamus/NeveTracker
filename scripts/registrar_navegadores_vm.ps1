param(
    [string]$ContaServidor,
    [ValidateSet('shopee','mercado_livre')][string]$Loja,
    [switch]$Automatico,
    [switch]$Assistido
)
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$tasks = @{ shopee = 'NeveTracker-DEUSM2-Shopee'; mercado_livre = 'NeveTracker-DEUSM2-MercadoLivre' }
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
if ($Automatico) {
    if (!$Loja) { throw 'A loja e obrigatoria no preparo automatico.' }
    # An existing task may be intentionally disabled or running without a desktop.
    # Only provision a missing task; never replace or enable one on an API request.
    try {
        $existing = $folder.GetTask($tasks[$Loja])
        if (!$existing.Enabled) { exit 23 }
        exit 24
    } catch {
        if ($_.Exception.GetBaseException().HResult -ne -2147024894) { exit 21 }
    }
}
$profileList = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
$desktopProfile = Get-ChildItem $profileList | Where-Object {
    [Environment]::ExpandEnvironmentVariables([string]$_.GetValue('ProfileImagePath')) -eq 'C:\Users\DEUSM2' -and $_.PSChildName -match '^S-1-[0-9-]+$'
} | Select-Object -First 1
if (!$desktopProfile) { if ($Automatico) { exit 22 }; throw 'Entre uma vez na VM como DEUSM2 para criar o perfil.' }
$ownProfile = $identity.User.Value -eq $desktopProfile.PSChildName
if (!$ownProfile -and !$isAdmin) { if ($Automatico) { exit 21 }; throw 'Abra o preparador como administrador da VM.' }
if ($Assistido) {
    $ContaServidor = Read-Host 'Conta Windows da tarefa servidor.bat (Enter para SYSTEM)'
}
$sidType = [Security.Principal.SecurityIdentifier]
$userAccount = [Security.Principal.SecurityIdentifier]::new($desktopProfile.PSChildName).Translate([Security.Principal.NTAccount]).Value
$serverSid = if ($Automatico) { $identity.User } elseif ($ContaServidor) { [Security.Principal.NTAccount]::new($ContaServidor).Translate($sidType) } else { [Security.Principal.SecurityIdentifier]::new('S-1-5-18') }
# Place the task action under Program Files, independent of the service working directory.
$installBase = if ($isAdmin) { $env:ProgramFiles } else { $env:LOCALAPPDATA }
$installDir = Join-Path $installBase 'NeveTracker\BrowserTasks'
$null = New-Item -Path $installDir -ItemType Directory -Force
$helper = Join-Path $installDir 'abrir_navegador_deusm2.ps1'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'abrir_navegador_deusm2.ps1') -Destination $helper -Force
$principal = New-ScheduledTaskPrincipal -UserId $userAccount -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$stores = if ($Loja) { @($Loja) } else { $tasks.Keys }
foreach ($store in $stores) {
    $name = $tasks[$store]
    $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "{0}" -Loja {1} -ServidorSid {2}' -f $helper, $store, $serverSid.Value
    $action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument $arguments
    $null = Register-ScheduledTask -TaskName $name -Action $action -Principal $principal -Settings $settings -Force:(!$Automatico)
    if ($ContaServidor) {
        $task = $folder.GetTask($name)
        $descriptor = [Security.AccessControl.CommonSecurityDescriptor]::new($false, $false, $task.GetSecurityDescriptor(4))
        $descriptor.DiscretionaryAcl.AddAccess('Allow', $serverSid, 0x1200A9, 'None', 'None')
        $task.SetSecurityDescriptor($descriptor.GetSddlForm('Access'), 0)
    }
    Write-Output "Registrada: $name ($userAccount)"
}
