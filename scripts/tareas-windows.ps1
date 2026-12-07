<#
.SYNOPSIS
  Hace que Transcriptor ("vigilar") y Syncthing arranquen con Windows, sin necesidad de iniciar sesión.

.DESCRIPTION
  Crea dos tareas programadas que se ejecutan AL ENCENDER el PC con tu usuario, en segundo plano
  y sin guardar tu contraseña (tipo de inicio S4U). Usan tu config.yaml, tus variables de entorno
  (ANTHROPIC_API_KEY, HF_TOKEN) y tus carpetas, igual que si las abrieras tú.

  - "Transcriptor - vigilar": procesa lo que llegue a la carpeta de entrada y lo de la grabadora USB.
    Su registro queda en registros\transcriptor.log (dentro de esta carpeta del proyecto).
  - "Syncthing - al arrancar": recibe los audios del celular. Reemplaza la tarea
    "Start Syncthing at logon", que solo arrancaba al iniciar sesión.

  Necesita permisos de administrador (Windows lo pedirá).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\tareas-windows.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\tareas-windows.ps1 -Quitar
#>
param(
    [switch]$Quitar,
    [string]$Proyecto = (Split-Path -Parent $PSScriptRoot),
    [string]$Syncthing = (Join-Path $env:LOCALAPPDATA "Programs\Syncthing\syncthing.exe")
)

$ErrorActionPreference = "Stop"
$TareaTranscriptor = "Transcriptor - vigilar"
$TareaSyncthing = "Syncthing - al arrancar"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    throw "Ejecuta este script como administrador (clic derecho en PowerShell > Ejecutar como administrador)."
}

function Quitar-Tarea([string]$nombre) {
    if (Get-ScheduledTask -TaskName $nombre -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $nombre -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $nombre -Confirm:$false
        Write-Host "Quitada la tarea: $nombre"
    }
}

if ($Quitar) {
    Quitar-Tarea $TareaTranscriptor
    Quitar-Tarea $TareaSyncthing
    Write-Host "Listo. Para que Syncthing vuelva a arrancar al iniciar sesión, ejecuta (sin administrador):"
    Write-Host "  cscript `"$(Split-Path $Syncthing)\SyncthingLogonTask.js`" /create"
    return
}

$python = Join-Path $Proyecto ".venv\Scripts\python.exe"
$config = Join-Path $Proyecto "config.yaml"
$registro = Join-Path $Proyecto "registros\transcriptor.log"
foreach ($ruta in @($python, $config, $Syncthing)) {
    if (-not (Test-Path $ruta)) { throw "No existe: $ruta" }
}

# El usuario que corre este script (con UAC sigue siendo el mismo usuario, ahora elevado)
$usuario = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $usuario -LogonType S4U -RunLevel Limited
$ajustes = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

function Crear-Tarea([string]$nombre, [string]$descripcion, $accion, [int]$retrasoSegundos) {
    $disparador = New-ScheduledTaskTrigger -AtStartup
    $disparador.Delay = "PT${retrasoSegundos}S"  # deja que la red y los USB terminen de arrancar
    Quitar-Tarea $nombre
    Register-ScheduledTask -TaskName $nombre -Description $descripcion -Action $accion `
        -Trigger $disparador -Principal $principal -Settings $ajustes | Out-Null
    Write-Host "Creada la tarea: $nombre"
}

$accionSyncthing = New-ScheduledTaskAction -Execute $Syncthing -Argument "serve --no-browser"
Crear-Tarea $TareaSyncthing "Syncthing en segundo plano, sin iniciar sesión (recibe los audios del celular)." `
    $accionSyncthing 30

$argumentos = "-m transcriptor --config `"$config`" --registro `"$registro`" vigilar"
$accionTranscriptor = New-ScheduledTaskAction -Execute $python -Argument $argumentos -WorkingDirectory $Proyecto
Crear-Tarea $TareaTranscriptor "Transcriptor: procesa la carpeta de entrada y la grabadora USB, sin iniciar sesión." `
    $accionTranscriptor 60

# La tarea vieja de Syncthing solo arrancaba al iniciar sesión (y se detenía con batería)
Get-ScheduledTask | Where-Object { $_.TaskName -like "Start Syncthing at logon*" } | ForEach-Object {
    Unregister-ScheduledTask -TaskName $_.TaskName -Confirm:$false
    Write-Host "Quitada la tarea vieja: $($_.TaskName)"
}

# Arrancarlas ya, sin esperar a reiniciar: primero se cierra el Syncthing que está abierto en la sesión
Get-Process syncthing -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
Start-ScheduledTask -TaskName $TareaSyncthing
Start-ScheduledTask -TaskName $TareaTranscriptor
Write-Host ""
Write-Host "Listo. Ambas tareas están corriendo y arrancarán solas cada vez que se encienda el PC."
Write-Host "Registro de Transcriptor: $registro"
