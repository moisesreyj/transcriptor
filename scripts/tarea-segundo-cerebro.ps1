<#
.SYNOPSIS
  Deja el segundo cerebro disponible para otro PC de tu Tailscale (p. ej. el del trabajo).

.DESCRIPTION
  Crea la tarea "Segundo cerebro - red", que arranca AL ENCENDER el PC con tu usuario, en segundo plano
  y sin guardar tu contraseña. El servidor escucha solo en 127.0.0.1; "tailscale serve" lo publica
  dentro de tu red de Tailscale, nunca en internet. Pide una clave y solo muestra los temas de "mcp_red".

  Necesita permisos de administrador.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\tarea-segundo-cerebro.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\tarea-segundo-cerebro.ps1 -Quitar
#>
param(
    [switch]$Quitar,
    [string]$Proyecto = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
$Tarea = "Segundo cerebro - red"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    throw "Ejecuta este script como administrador (clic derecho en PowerShell > Ejecutar como administrador)."
}

if (Get-ScheduledTask -TaskName $Tarea -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $Tarea -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $Tarea -Confirm:$false
    Write-Host "Quitada la tarea: $Tarea"
}
if ($Quitar) {
    Write-Host "Para dejar de publicarlo en Tailscale: tailscale serve --tcp=8765 off"
    return
}

$python = Join-Path $Proyecto ".venv\Scripts\python.exe"
$config = Join-Path $Proyecto "config.yaml"
$registro = Join-Path $Proyecto "registros\segundo-cerebro-red.log"
foreach ($ruta in @($python, $config)) {
    if (-not (Test-Path $ruta)) { throw "No existe: $ruta" }
}

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
$ajustes = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
$disparador = New-ScheduledTaskTrigger -AtStartup
$disparador.Delay = "PT30S"  # deja que la red termine de arrancar
$accion = New-ScheduledTaskAction -Execute $python -WorkingDirectory $Proyecto `
    -Argument "-m transcriptor.mcp_servidor --red --config `"$config`" --registro `"$registro`""

Register-ScheduledTask -TaskName $Tarea -Description "Segundo cerebro para otro PC, por Tailscale (solo temas de trabajo)." `
    -Action $accion -Trigger $disparador -Principal $principal -Settings $ajustes | Out-Null
Start-ScheduledTask -TaskName $Tarea
Write-Host "Creada y en marcha la tarea: $Tarea"
Write-Host "Registro: $registro"
