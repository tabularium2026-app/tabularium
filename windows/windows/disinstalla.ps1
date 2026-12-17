# Rimuove l'avvio automatico di Tabularium. I documenti NON vengono cancellati.
$Radice = 'C:\Tabularium'
Write-Host 'Questo toglie Tabularium dall''avvio di Windows e chiude la porta del telefono.'
Write-Host "I documenti e il database restano in $Radice e in PostgreSQL."
if ((Read-Host 'Scrivi SI per continuare') -ne 'SI') { Write-Host 'Annullato.'; return }
Stop-ScheduledTask -TaskName 'Tabularium' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'Tabularium' -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'Tabularium Backup' -Confirm:$false -ErrorAction SilentlyContinue
Get-NetFirewallRule -DisplayName 'Tabularium' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
$desk = [Environment]::GetFolderPath('CommonDesktopDirectory')
Remove-Item "$desk\Tabularium.url", "$desk\Tabularium - collega il telefono.url" -ErrorAction SilentlyContinue
Write-Host 'Fatto. Per riattivarlo basta rilanciare INSTALLA.BAT.'
