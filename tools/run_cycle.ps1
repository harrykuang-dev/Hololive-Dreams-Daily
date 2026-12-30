param([switch]$Check)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$logs = Join-Path $root 'work\cycles'
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$now = [DateTimeOffset]::Now
$log = Join-Path $logs ($now.ToString('yyyyMMdd-HHmmss') + '.log')
try {
    $shell = New-Object -ComObject WScript.Shell
    $desktop = [Environment]::GetFolderPath('Desktop')
    $links = @(Get-ChildItem -LiteralPath $desktop -Filter 'v*(*).lnk' | ForEach-Object {
        $link = $shell.CreateShortcut($_.FullName)
        if ($link.WorkingDirectory -like "$root\outputs\Daily-v*" -and
            $link.TargetPath -eq "$($link.WorkingDirectory)\runtime\python\pythonw.exe") {
            $link.WorkingDirectory
        }
    })
    if ($links.Count -ne 1) { throw 'Expected one active Daily shortcut' }
    $bundle = (Resolve-Path -LiteralPath $links[0]).Path
    if ((Split-Path $bundle) -ne "$root\outputs") { throw 'Unexpected bundle path' }
    Set-Location -LiteralPath $bundle
    $python = "$bundle\runtime\python\python.exe"
    $env:PYTHONIOENCODING = 'utf-8'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
    "$now $bundle" | Out-File $log -Encoding utf8
    if ($Check) {
        & $python -I -B -X utf8 agent/scheduled.py --check-cycle 2>&1 | Out-File $log -Append -Encoding utf8
        if ($LASTEXITCODE -ne 0 -or !(Select-String -LiteralPath $log -SimpleMatch 'Cycle ready')) { throw 'Cycle unavailable' }
    } else {
        $slot = @('04:10','11:40','19:10') | ForEach-Object { [DateTimeOffset]::ParseExact(
            ($now.ToString('yyyy-MM-dd') + 'T' + $_ + ':00+08:00'), 'yyyy-MM-ddTHH:mm:sszzz', $null)
        } | Where-Object { $_ -le $now -and ($now - $_).TotalMinutes -lt 15 }
        if (!$slot) { throw 'Outside scheduled start window' }
        if (Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
            $_.ExecutablePath -eq $python -and $_.CommandLine -match 'agent[/\\]main\.py'
        }) {
            throw 'Daily desktop agent is active'
        }
        & $python -I -B -X utf8 agent/scheduled.py --cycle --at $slot.ToString('o') 2>&1 | Out-File $log -Append -Encoding utf8
        if ($LASTEXITCODE -ne 0) { throw "Cycle failed $LASTEXITCODE" }
    }
    'OK' | Out-File $log -Append -Encoding utf8
} catch {
    "$_" | Out-File $log -Append -Encoding utf8
    exit 1
}
