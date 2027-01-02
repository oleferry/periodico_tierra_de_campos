# Crea (o rehace) la tarea semanal que trae, redacta y publica las actas de pleno.
# Solo en UN equipo: en dos, la misma acta se pagaría dos veces.
#   powershell -ExecutionPolicy Bypass -File scripts\programar_plenos.ps1
# Para quitarla:  Unregister-ScheduledTask -TaskName "El Terracampino - plenos semanal"
$nombre = "El Terracampino - plenos semanal"
$cmd = Join-Path $PSScriptRoot "plenos_semanal.cmd"
$accion = New-ScheduledTaskAction -Execute $cmd
$cuando = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At 10:00
# Si el lunes a las 10 está apagado, se hace al encenderlo; si no hay red, espera.
$ajustes = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 45) -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $nombre -Action $accion -Trigger $cuando -Settings $ajustes -Force `
    -Description "Trae las actas de pleno autorizadas, redacta las nuevas y publica data/plenos.json. Registro: data/cache/plenos_semanal.log" | Out-Null
Get-ScheduledTaskInfo -TaskName $nombre | Select-Object TaskName, NextRunTime
