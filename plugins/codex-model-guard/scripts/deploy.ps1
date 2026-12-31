# Copy only a validated release. Never replace user-edited service files.
function Publish-GuardFiles([object[]]$Items, [string]$BackupRoot) {
    $old = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.0.0.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $previous = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.1.0.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $stable = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.1.1.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $ui = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.1.2.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $publicRelease = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.2.0.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $localPatch = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.2.1.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $dualPlatform = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release-1.3.0.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $known = @{}
    foreach ($row in (@($old.files)+@($previous.files)+@($stable.files)+@($ui.files)+@($publicRelease.files)+@($localPatch.files)+@($dualPlatform.files))) {
        $known[$row.path] = @($known[$row.path]) + $row.sha256
    }
    $plan = @()
    foreach ($item in $Items) {
        $src = $item.Source
        $dst = $item.Target
        $expected = $item.Hash
        $relative = $item.Path
        if ((Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash -ne $expected) { throw "Package check failed: $relative" }
        $original = $null
        if (Test-Path -LiteralPath $dst) {
            $original = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash
            if ($original -eq $expected) { continue }
            if ($known[$relative] -notcontains $original) { throw "Preserving unknown local changes: $dst" }
        }
        $plan += [pscustomobject]@{Source=$src;Target=$dst;Path=$relative;Hash=$expected;Original=$original}
    }
    $backup = Join-Path $BackupRoot ('upgrade-' + [Guid]::NewGuid().ToString('N'))
    foreach ($item in $plan) {
        $dst = $item.Target
        [IO.Directory]::CreateDirectory((Split-Path -Parent $dst)) | Out-Null
        $staged = $dst + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
        [IO.File]::Copy($item.Source, $staged, $false)
        if ((Get-FileHash -LiteralPath $staged).Hash -ne $item.Hash) { throw "Copy failed: $dst" }
        if ($item.Original) {
            if ((Get-FileHash -LiteralPath $dst).Hash -ne $item.Original) { throw "File changed during deployment: $dst" }
            $saved = Join-Path $backup $item.Path
            [IO.Directory]::CreateDirectory((Split-Path -Parent $saved)) | Out-Null
            [IO.File]::Replace($staged, $dst, $saved)
        } else {
            [IO.File]::Move($staged, $dst)
        }
    }
    if (Test-Path -LiteralPath $backup) { Write-Host "Previous files saved at $backup" }
}
