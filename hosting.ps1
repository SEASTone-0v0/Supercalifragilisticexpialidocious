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
    throw '同名计划任务属于其他账户。'
}
if ($Mode -eq 'Uninstall') {
    Write-Host "正在停止服务并移除当前账户的登录任务…"
    if (Test-Path -LiteralPath $python) {
        & $python -m datongling bg stop
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    } elseif ($existing -and $existing.State -eq 'Running') { throw '请先恢复虚拟环境，以便正常停止服务。' }
    if ($existing) { Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false }
    Write-Output "已保留数据与环境 $env:UV_PROJECT_ENVIRONMENT"
    exit 0
}
$uv = Get-Command uv.exe -ErrorAction SilentlyContinue
if (!$uv) {
    winget install --id astral-sh.uv --exact --scope user --silent --disable-interactivity --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    $env:Path = (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links') + ';' + $env:Path
    $uv = Get-Command uv.exe
}
Write-Host "正在同步依赖并初始化配置…"
& $uv.Source sync --frozen
if ($LASTEXITCODE) { exit $LASTEXITCODE }
foreach ($pair in @(@('config.example.toml','config.toml'), @('.env.example','.env'))) {
    if (!(Test-Path -LiteralPath $pair[1])) { Copy-Item -LiteralPath $pair[0] -Destination $pair[1] }
}
Write-Host "正在运行离线体检…"
& $python -m datongling check
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Write-Host "正在注册并启动登录任务…"
Register-ScheduledTask -TaskName $name -TaskPath '\' -InputObject $task -Force | Out-Null
Start-ScheduledTask -TaskName $name -TaskPath '\'
$deadline = (Get-Date).AddSeconds(20)
do {
    & $python -m datongling bg status | Out-Null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Milliseconds 300
} while ((Get-Date) -lt $deadline)
if ($LASTEXITCODE) { throw '工作台未能启动，请查看 data/logs/app.log。' }
Write-Host "正在打开工作台…"
Start-Process "http://127.0.0.1:18765"
