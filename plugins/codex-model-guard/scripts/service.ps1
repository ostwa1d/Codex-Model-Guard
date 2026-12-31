[CmdletBinding()]
param([ValidateSet("Status","Install","Panel","Stop","Start","Remove","Stage","Update")][string]$Action = "Status")
$ErrorActionPreference = 'Stop'
$defaultHome = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.codex'
$profileRoot = if ($env:CODEX_HOME) { [IO.Path]::GetFullPath($env:CODEX_HOME) } else { $defaultHome }
$bundle = Join-Path (Split-Path -Parent $PSScriptRoot) 'runtime'
$legacy = Join-Path $profileRoot 'skills'
$stable = Join-Path $profileRoot 'model-guard\runtime'
$entry = 'codex-model-guard\scripts\schedule.ps1'
$files = @(
    'codex-model-guard\LICENSE', 'codex-nerfed-win\LICENSE-Model-Guard.txt',
    'codex-nerfed-win\LICENSE-is-gpt-nerfed.txt', 'codex-nerfed-win\THIRD_PARTY_NOTICES.md',
    'codex-model-guard\scripts\guard.py', 'codex-model-guard\scripts\dashboard_server.py',
    'codex-model-guard\scripts\panel.html', 'codex-model-guard\scripts\test_panel.py', $entry,
    'codex-nerfed-win\nerfed_win.py', 'codex-nerfed-win\codex_appserver.py',
    'codex-nerfed-win\modeltrace_core.py', 'codex-nerfed-win\LICENSE',
    'codex-nerfed-win\bank\unified_bank.json', 'codex-nerfed-win\bank\provenance.json',
    'codex-nerfed-win\bank\LICENSE-ModelTrace.txt', 'codex-nerfed-win\bank\score.mjs',
    'codex-nerfed-win\bank\fingerprint-core.mjs'
)
if ($Action -ne 'Stage' -and $profileRoot.TrimEnd('\') -ne $defaultHome.TrimEnd('\')) {
    throw 'Windows scheduled tasks require the default user CODEX_HOME.'
}
$existing = Test-Path -LiteralPath (Join-Path $legacy 'codex-model-guard\scripts\guard.py')
if ($existing -and (Test-Path -LiteralPath (Join-Path $stable $entry))) {
    throw 'Two guard runtimes found. Check the scheduled task paths before continuing.'
}
$runtime = if ($existing) { $legacy } else { $stable }
$schedule = Join-Path $runtime $entry
function Get-GuardRuntimeFile([string]$Relative) {
    if ($existing -and $Relative.StartsWith('codex-nerfed-win\')) {
        return Join-Path (Join-Path $profileRoot 'model-guard\detector-v6') $Relative.Substring('codex-nerfed-win\'.Length)
    }
    return Join-Path $runtime $Relative
}
if ($Action -eq 'Update' -and -not (Test-Path -LiteralPath $schedule)) { throw 'No existing guard service to update.' }
if ($Action -eq 'Update' -or (-not $existing -and $Action -in @('Install','Stage'))) {
    . (Join-Path $PSScriptRoot 'deploy.ps1')
    # Source packages carry a checksum manifest. Cached plugin copies have no repository root.
    $manifestPath = Join-Path (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))) 'checksums.json'
    $expected = @{}
    if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($row in $manifest.files) { $expected[$row.path] = $row.sha256 }
    }
    $plan = foreach ($relative in ($files | Sort-Object { if ($_ -like '*\guard.py') { 2 } elseif ($_ -like 'codex-model-guard\*') { 1 } else { 0 } })) {
        $src = Join-Path $bundle $relative
        $pkgPath = 'plugins/codex-model-guard/runtime/'+$relative.Replace('\','/')
        $digest = (Get-FileHash -LiteralPath $src).Hash
        if ($manifest -and $expected[$pkgPath] -ne $digest) { throw "Package check failed: $pkgPath" }
        [pscustomobject]@{
            Source=$src
            Target=(Get-GuardRuntimeFile $relative)
            Path=$pkgPath
            Hash=$digest
        }
    }
    $pythonPath = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
    & $pythonPath -I -B -X utf8 (Join-Path $bundle 'codex-nerfed-win\modeltrace_core.py') --check
    if ($LASTEXITCODE -ne 0) { throw 'Offline fingerprint self-test failed. Check Node.js and the v6 files.' }
    if ($Action -eq 'Update') {
        $task = Get-ScheduledTask -TaskPath '\' -TaskName 'Codex-Sol-Astra-Guard-Panel' -ErrorAction SilentlyContinue
        $scanner = Get-ScheduledTask -TaskPath '\' -TaskName 'Codex-Sol-Astra-Guard' -ErrorAction SilentlyContinue
        $panelScript = Join-Path (Split-Path -Parent $schedule) 'dashboard_server.py'
        $panelArgs = '-I -B -X utf8 "' + $panelScript + '" serve'
        $pyw = Join-Path (Split-Path -Parent $pythonPath) 'pythonw.exe'
        if ($task -and ($task.Actions.Count -ne 1 -or $task.Actions[0].Arguments -ne $panelArgs -or $task.Actions[0].Execute -ne $pyw)) { throw 'Unexpected dashboard task. No changes applied.' }
        if ($scanner -and $scanner.State -eq 'Running') { throw 'Scanner is active. Retry after it completes.' }
        if ($task -and $task.State -eq 'Running') {
            $state = Invoke-RestMethod -Uri 'http://127.0.0.1:18427/api/status' -TimeoutSec 6
            if ((@($state.active)+@($state.recent)) | Where-Object { $_.scanning }) { throw 'A measurement is active. Retry after it completes.' }
        }
    }
    Publish-GuardFiles -Items $plan -BackupRoot (Join-Path $profileRoot 'model-guard\backups')
    if ($Action -eq 'Update') {
        if ($task -and $task.State -eq 'Running') {
            Stop-ScheduledTask -TaskName $task.TaskName -TaskPath '\'
            $deadline = (Get-Date).AddSeconds(15)
            do {
                Start-Sleep -Milliseconds 250
                $task = Get-ScheduledTask -TaskName $task.TaskName -TaskPath '\'
            } while ($task.State -eq 'Running' -and (Get-Date) -lt $deadline)
            if ($task.State -eq 'Running') { throw 'Previous dashboard did not exit.' }
            Start-ScheduledTask -TaskName $task.TaskName -TaskPath '\'
            $ready = $false
            $deadline = (Get-Date).AddSeconds(85)
            do {
                Start-Sleep -Milliseconds 650
                try {
                    $status = Invoke-RestMethod -Uri 'http://127.0.0.1:18427/api/status' -TimeoutSec 4
                    $ready = ($status.panel_version -eq '1.3.1' -and $null -ne $status.settings)
                } catch { $ready = $false }
            } while (-not $ready -and (Get-Date) -lt $deadline)
            if (-not $ready) { throw 'Updated dashboard did not answer the health check. Inspect Service.ps1 Status.' }
            Write-Output 'Dashboard 1.3.1 responded on loopback.'
        }
        Write-Output 'Service files updated. Existing hook definitions and scan preferences preserved.'
        return
    }
}
if (-not (Test-Path -LiteralPath $schedule -PathType Leaf)) {
    if ($Action -eq 'Status') { Write-Output 'Guard service is not configured. Install the service separately to enable monitoring.'; return }
    throw 'No existing guard service. Use Install first.'
}
foreach ($relative in $files) {
    # Old services can still be stopped, inspected or removed before upgrading.
    if ($Action -in @('Stop','Status','Remove') -and $relative -ne $entry -and $relative -notlike '*\guard.py') { continue }
    if (-not (Test-Path -LiteralPath (Get-GuardRuntimeFile $relative) -PathType Leaf)) {
        throw "Incomplete guard installation: $relative"
    }
}
if ($Action -eq 'Stage') { Write-Output $runtime; return }
if ($Action -eq 'Install') {
    $tick = Get-ScheduledTask -TaskPath '\' -TaskName 'Codex-Sol-Astra-Guard' -ErrorAction SilentlyContinue
    $panel = Get-ScheduledTask -TaskPath '\' -TaskName 'Codex-Sol-Astra-Guard-Panel' -ErrorAction SilentlyContinue
    if ($tick) {
        Write-Output 'Existing service detected. Setup skipped. Inspect Status before using Start or Panel.'
        & $schedule Status
        return
    }
    if ($panel) { & $schedule Panel }
}
& $schedule $Action
