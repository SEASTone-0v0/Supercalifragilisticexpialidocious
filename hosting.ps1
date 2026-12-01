param([Parameter(Mandatory)][ValidateSet('Install','Uninstall')] [string]$Mode, [switch]$DryRun)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Set-Location -LiteralPath $PSScriptRoot
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA 'Datongling\venv'
$python = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
$pythonw = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\pythonw.exe'
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$name = 'DatonglingAgent'
$action = New-ScheduledTaskAction -Execute $pythonw -Argument '-m datongling serve' -WorkingDirectory $PSScriptRoot
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$task = New-ScheduledTask -Action $action -Principal $principal -Trigger $trigger -Settings $settings
if ($DryRun) {
    $steps = if ($Mode -eq 'Install') { 'Locate/install uv; uv sync --frozen; initialize config.toml and .env; check; register and start' }
             else { 'Request graceful stop; unregister current user task; retain data and venv' }
    [ordered]@{Steps=$steps; Mode=$Mode; Name=$name; Execute=$action.Execute; Arguments=$action.Arguments
        WorkingDirectory=$action.WorkingDirectory; Principal=$principal.UserId; Logon=$principal.LogonType.ToString(); RunLevel=$principal.RunLevel.ToString()
        MultipleInstances=$settings.MultipleInstances.ToString(); RestartInterval=$settings.RestartInterval
        Environment=$env:UV_PROJECT_ENVIRONMENT; PreserveData=$true} | ConvertTo-Json
    exit 0
}
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and $existing.Principal.UserId -notin @($account, [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)) {
    throw 'A task with this name belongs to a different account.'
}
if ($Mode -eq 'Uninstall') {
    if (Test-Path -LiteralPath $python) {
        & $python -m datongling bg stop
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    } elseif ($existing -and $existing.State -eq 'Running') { throw 'Restore the venv to stop this instance safely.' }
    if ($existing) { Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false }
    Write-Output "Data preserved. Environment: $env:UV_PROJECT_ENVIRONMENT"
    exit 0
}
$uv = Get-Command uv.exe -ErrorAction SilentlyContinue
if (!$uv) {
    winget install --id astral-sh.uv --exact --scope user --silent --disable-interactivity --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    $env:Path = (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links') + ';' + $env:Path
    $uv = Get-Command uv.exe
}
& $uv.Source sync --frozen
if ($LASTEXITCODE) { exit $LASTEXITCODE }
foreach ($pair in @(@('config.example.toml','config.toml'), @('.env.example','.env'))) {
    if (!(Test-Path -LiteralPath $pair[1])) { Copy-Item -LiteralPath $pair[0] -Destination $pair[1] }
}
& $python -m datongling check
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Register-ScheduledTask -TaskName $name -TaskPath '\' -InputObject $task -Force | Out-Null
Start-ScheduledTask -TaskName $name -TaskPath '\'
