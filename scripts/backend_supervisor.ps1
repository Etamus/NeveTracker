function Enter-ProjectStartup([string]$Root) {
    $path = Join-Path $Root '.logs\services-startup.lock'
    $deadline = (Get-Date).AddMinutes(4)
    while ($true) {
        try { return [IO.File]::Open($path, 'OpenOrCreate', 'ReadWrite', 'None') }
        catch [IO.IOException] {
            if ((Get-Date) -ge $deadline) { throw "Nao foi possivel aguardar a inicializacao dos servicos em $path." }
            Start-Sleep -Milliseconds 250
        }
    }
}

function Get-ProjectId([string]$Root) {
    $directory = [IO.Path]::GetFullPath($Root).TrimEnd('\','/').Replace('\','/').ToLowerInvariant()
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($directory))).Replace('-','').ToLowerInvariant() }
    finally { $hash.Dispose() }
}

# Before the project identifier was added, Windows launchers started Python
# through the project's virtual environment. The listening PID can be its child.
function Test-LegacyProjectProcess([int]$Port, [string]$Root) {
    $expected = [IO.Path]::GetFullPath((Join-Path $Root 'backend\.venv\Scripts\python.exe'))
    $processId = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty OwningProcess
    for ($i = 0; $processId -and $i -lt 6; $i++) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$processId" -ErrorAction SilentlyContinue
        if (-not $process) { break }
        if ($process.ExecutablePath -eq $expected) { return $true }
        if ($process.ExecutablePath -like '*\backend\.venv\Scripts\python.exe') { return $false }
        $processId = $process.ParentProcessId
    }
    throw "A instancia antiga na porta $Port nao identifica qual banco utiliza. Reinicie essa instancia para atualizar o identificador do projeto."
}

# Both launchers keep serving the interface if the API process exits.
function Update-BackendSupervisor($State, $Process, [string]$Python, [string]$BackendDir, [string]$Logs, [int]$Port) {
    $sharedLogs = Join-Path (Split-Path $BackendDir -Parent) '.logs'
    if (-not $State.NextHeartbeat -or (Get-Date) -ge $State.NextHeartbeat) {
        try {
            [IO.File]::WriteAllText((Join-Path $sharedLogs "backend-supervisor-$Port.alive"), '')
        } catch [IO.IOException] { Write-Verbose 'Heartbeat indisponivel.' }
        $State.NextHeartbeat = (Get-Date).AddSeconds(15)
    }
    $signal = Join-Path $sharedLogs "backend-reconnect-$Port.request"
    $requested = Test-Path -LiteralPath $signal
    if ($requested) { Remove-Item -LiteralPath $signal -ErrorAction SilentlyContinue }
    if ($Process -and -not $Process.HasExited) {
        if (((Get-Date) - $Process.StartTime).TotalMinutes -gt 2) { $State.Failures = 0 }
        return
    }
    if ($State.Lock) { $State.Lock.Dispose(); $State.Lock = $null }
    if (-not $requested -and (Get-Date) -lt $State.RetryAt) { return }
    $client = New-Object Net.Sockets.TcpClient
    try {
        if ($client.ConnectAsync('127.0.0.1', $Port).Wait(350) -and $client.Connected) {
            $State.Failures = 0
            return
        }
    } catch {} finally { $client.Dispose() }

    # Local and LAN launchers can share an API. One launcher owns its replacement.
    try {
        $State.Lock = [IO.File]::Open((Join-Path $sharedLogs "backend-supervisor-$Port.lock"), 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [IO.IOException] { return }
    $State.Failures++
    $State.RetryAt = (Get-Date).AddSeconds([Math]::Min(60, [Math]::Pow(2, [Math]::Min(6, $State.Failures))))
    try {
        Write-Host "Restabelecendo backend na porta $Port..."
        return Start-Process -FilePath $Python -ArgumentList @('-m','uvicorn','main:app','--host','127.0.0.1','--port',"$Port") -WorkingDirectory $BackendDir -WindowStyle Hidden -RedirectStandardOutput (Join-Path $Logs 'backend.recovery.out.log') -RedirectStandardError (Join-Path $Logs 'backend.recovery.error.log') -PassThru
    } catch {
        $State.Lock.Dispose(); $State.Lock = $null
        Write-Warning "Falha ao reiniciar o backend. Nova tentativa agendada. $($_.Exception.Message)"
    }
}
