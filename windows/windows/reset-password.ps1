# Rimette la password di un utente di Tabularium
$Radice = 'C:\Tabularium'
Get-Content "$Radice\config.env" | Where-Object { $_ -match '^[A-Za-z_]+=' } | ForEach-Object {
    $k, $v = $_ -split '=', 2; Set-Item -Path "Env:\$($k.Trim())" -Value $v.Trim() }
$utente = Read-Host 'Nome utente (per esempio admin)'
$p1 = Read-Host 'Nuova password (almeno 8 caratteri)' -AsSecureString
$pw = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p1))
Set-Location "$Radice\app"
& "$Radice\venv\Scripts\python.exe" reset_password.py $utente $pw
