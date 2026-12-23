<#
  Construit l'installeur Windows de l'agent Help Me et le publie sur le serveur.

  Usage :
    .\scripts\build-agent.ps1 -ServerUrl https://aide.mondomaine.fr -Version 0.2.0
    .\scripts\build-agent.ps1                     # dev : http://127.0.0.1:8077, version inchangée
  Si Windows refuse de lancer le script :
    powershell -ExecutionPolicy Bypass -File scripts\build-agent.ps1 -ServerUrl https://aide.mondomaine.fr

  Il faut Node.js, Rust et les outils C++ de Microsoft (voir README.md).

  L'adresse du serveur est gravée dans l'agent à la compilation (HTTPS obligatoire,
  sauf localhost). L'installeur est copié dans server/data/releases/, d'où le
  dashboard le sert, personnalisé avec un code d'appairage dans son nom.

  Mises à jour : l'installeur est signé avec la clé privée (hors dépôt, par défaut
  %USERPROFILE%\.helpme\updater.key). Les agents déjà installés ne l'installent que si la
  signature correspond à agent/src-tauri/updater.pub. La première fois, si ce fichier n'existe pas,
  la clé est créée. Sauvegardez-la : sans elle, plus aucune mise à jour ne pourra être distribuée
  aux agents existants.

  Installeur téléchargé : il est gardé à part, dans releases\installer\, et ne change pas à chaque version. Windows
  juge un programme sans certificat sur son empreinte exacte : un fichier stable finit par être connu, un fichier neuf
  repart de zéro. Il est remplacé s'il n'existe pas, si l'adresse du serveur a changé, ou avec -NewInstaller (à
  réserver à une correction de l'installation elle-même).
#>
param(
    [string]$ServerUrl = "http://127.0.0.1:8077",
    [string]$Version = "",
    [string]$Releases = (Join-Path $PSScriptRoot "..\server\data\releases"),
    [string]$SigningKey = (Join-Path $env:USERPROFILE ".helpme\updater.key"),
    [switch]$NewInstaller
)
$ErrorActionPreference = "Stop"
$agent = Join-Path $PSScriptRoot "..\agent"
if ($ServerUrl -notmatch '^(https://|http://(127\.0\.0\.1|localhost)(:|/|$))') {
    throw "L'adresse du serveur doit commencer par https:// (sauf sur ce PC : http://127.0.0.1)."
}
foreach ($tool in @(@("npm", "Node.js", "winget install OpenJS.NodeJS.LTS"), @("cargo", "Rust", "winget install Rustlang.Rustup"))) {
    if (-not (Get-Command $tool[0] -ErrorAction SilentlyContinue)) {
        throw "$($tool[1]) est introuvable. Installez-le ($($tool[2])), puis ouvrez une nouvelle fenêtre PowerShell."
    }
}
if (-not (Test-Path (Join-Path $agent "node_modules"))) {
    Push-Location $agent
    try {
        npm ci --no-fund --no-audit
        if ($LASTEXITCODE -ne 0) { throw "L'installation des outils de l'agent (npm ci) a échoué." }
    } finally { Pop-Location }
}

# Clé de signature des mises à jour : créée une seule fois, jamais remplacée
$publicKey = Join-Path $agent "src-tauri\updater.pub"
if (-not (Test-Path $publicKey)) {
    if (-not (Test-Path $SigningKey)) {
        New-Item -ItemType Directory -Force (Split-Path -Parent $SigningKey) | Out-Null
        $keyFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SigningKey)
        Push-Location $agent
        try {
            npx tauri signer generate --ci -w $keyFile | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "La création de la clé de signature a échoué." }
        } finally { Pop-Location }
        Write-Host "Clé de signature créée : $keyFile. Gardez-en une copie : elle signera toutes les mises à jour."
    }
    if (-not (Test-Path "$SigningKey.pub")) { throw "Clé publique introuvable : $SigningKey.pub (elle est créée en même temps que $SigningKey)." }
    Copy-Item "$SigningKey.pub" $publicKey
}
if (-not (Test-Path $SigningKey)) { throw "Clé de signature introuvable : $SigningKey" }
$SigningKey = (Resolve-Path $SigningKey).Path

if ($Version) {
    # même numéro dans tauri.conf.json et Cargo.toml (l'agent compare avec CARGO_PKG_VERSION)
    $conf = Join-Path $agent "src-tauri\tauri.conf.json"
    $cargo = Join-Path $agent "src-tauri\Cargo.toml"
    $utf8 = New-Object Text.UTF8Encoding $false
    $c = [IO.File]::ReadAllText($conf) -replace '"version": "[^"]+"', "`"version`": `"$Version`""
    [IO.File]::WriteAllText($conf, $c, $utf8)
    $t = [IO.File]::ReadAllText($cargo) -replace '(?m)^version = "[^"]+"', "version = `"$Version`""
    [IO.File]::WriteAllText($cargo, $t, $utf8)
}

$env:HELPME_SERVER_URL = $ServerUrl
Push-Location $agent
try {
    npx tauri build
    if ($LASTEXITCODE -ne 0) {
        throw ("La compilation de l'agent a échoué. S'il est question de « link.exe », il manque les outils C++ de Microsoft : " +
               "winget install Microsoft.VisualStudio.2022.BuildTools --override `"--wait --passive --add " +
               "Microsoft.VisualStudio.Workload.VCTools --includeRecommended`"")
    }
} finally {
    Pop-Location
    Remove-Item Env:HELPME_SERVER_URL -ErrorAction SilentlyContinue
}

$version = (Get-Content (Join-Path $agent "src-tauri\tauri.conf.json") -Raw | ConvertFrom-Json).version
$setup = Get-ChildItem (Join-Path $agent "src-tauri\target\release\bundle\nsis\*_$version*-setup.exe") |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw "Installeur introuvable dans target\release\bundle\nsis." }

# Signature minisign (le commentaire signé contient le nom du fichier, donc la version)
Push-Location $agent
try {
    $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = ""
    npx tauri signer sign -f $SigningKey $setup.FullName | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "La signature de l'installeur a échoué." }
} finally {
    Pop-Location
    Remove-Item Env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD -ErrorAction SilentlyContinue
}
$signature = (Get-Content "$($setup.FullName).sig" -Raw).Trim()

# Le programme seul (mises à jour du module administrateur, service Windows), signé de la même façon
$exe = Join-Path $agent "src-tauri\target\release\helpme-agent.exe"
$signedExe = Join-Path $agent "src-tauri\target\release\helpme-agent_$($version)_x64.exe"
Copy-Item $exe $signedExe -Force
Push-Location $agent
try {
    npx tauri signer sign -f $SigningKey $signedExe | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "La signature du programme a échoué." }
} finally { Pop-Location }
$agentSignature = (Get-Content "$signedExe.sig" -Raw).Trim()

New-Item -ItemType Directory -Force $Releases | Out-Null
Copy-Item $setup.FullName (Join-Path $Releases "helpme-setup.exe") -Force
Copy-Item $signedExe (Join-Path $Releases "helpme-agent.exe") -Force
$meta = @{ version = $version; server = $ServerUrl; built_at = (Get-Date).ToString("o");
           signature = $signature; agent_signature = $agentSignature } | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $Releases "latest.json"), $meta, (New-Object Text.UTF8Encoding $false))

$kept = Join-Path $Releases "installer"
$keptMeta = Join-Path $kept "latest.json"
$keptServer = if (Test-Path $keptMeta) { (Get-Content $keptMeta -Raw | ConvertFrom-Json).server } else { "" }
if ($NewInstaller -or $keptServer -ne $ServerUrl -or -not (Test-Path (Join-Path $kept "helpme-setup.exe"))) {
    New-Item -ItemType Directory -Force $kept | Out-Null
    Copy-Item $setup.FullName (Join-Path $kept "helpme-setup.exe") -Force
    Copy-Item (Join-Path $Releases "latest.json") $keptMeta -Force
    Write-Host "Installeur à télécharger : remplacé par la version $version"
} else {
    $keptVersion = (Get-Content $keptMeta -Raw | ConvertFrom-Json).version
    Write-Host "Installeur à télécharger : inchangé ($keptVersion), il se mettra à jour une fois installé"
}

Write-Host "Mise à jour $version publiée : $(Join-Path $Releases 'helpme-setup.exe') ($([math]::Round($setup.Length / 1MB, 1)) Mo)"
