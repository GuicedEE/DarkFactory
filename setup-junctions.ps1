param(
    [string]$InstallParts = 'C:\Java\install-parts',
    [string]$Application = "$PSScriptRoot\webroot\webroot\darkfactory"
)
$ErrorActionPreference = 'Stop'
$assets = @{
    webawesome = (Resolve-Path -LiteralPath "$InstallParts\webawesome").Path
    fontawesome = (Resolve-Path -LiteralPath "$InstallParts\fontawesome\svgs").Path
}
foreach ($file in 'webawesome.loader.js','components/icon/library.js','styles/webawesome.css',
        'styles/color/palettes/natural.css','styles/themes/mellow.css') {
    Get-Item -LiteralPath (Join-Path $assets.webawesome $file) | Out-Null
}
Get-Item -LiteralPath (Join-Path $assets.fontawesome 'sharp-duotone-regular/house.svg') | Out-Null
Get-Item -LiteralPath "$Application\public\monitor-icons.js" | Out-Null
foreach ($root in "$Application\public", "$Application\dist\jwebmp\browser") {
    if (!(Test-Path -LiteralPath $root -PathType Container)) { continue }
    foreach ($name in $assets.Keys) {
        $path = Join-Path $root $name
        $existing = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if ($existing) {
            if ($existing.LinkType -ne 'Junction' -or $existing.Target -ne $assets[$name]) {
                throw "Refusing to replace $path. Expected a junction to $($assets[$name])."
            }
        } else {
            New-Item -ItemType Junction -Path $path -Target $assets[$name] | Out-Null
        }
        Write-Output "$path -> $($assets[$name])"
    }
}
