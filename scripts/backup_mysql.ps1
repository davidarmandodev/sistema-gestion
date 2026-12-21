$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$backupDirectory = Join-Path $projectRoot 'backups'
New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null

$timestamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$backupPath = Join-Path $backupDirectory "sistema_gestion_$timestamp.sql"
$originalOutputEncoding = [Console]::OutputEncoding

try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $dumpLines = & docker compose exec -T mysql sh -c 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysqldump --user=root --single-transaction --routines --triggers --default-character-set=utf8mb4 "$MYSQL_DATABASE"'
    $dockerExitCode = $LASTEXITCODE

    if ($dockerExitCode -ne 0) {
        throw "mysqldump terminó con código $dockerExitCode"
    }

    $dumpText = [string]::Join("`n", $dumpLines) + "`n"
    [System.IO.File]::WriteAllText($backupPath, $dumpText, [System.Text.UTF8Encoding]::new($false))
    Write-Output "Copia creada: $backupPath"
}
catch {
    if (Test-Path -LiteralPath $backupPath) {
        Remove-Item -LiteralPath $backupPath -Force
    }
    throw
}
finally {
    [Console]::OutputEncoding = $originalOutputEncoding
}
