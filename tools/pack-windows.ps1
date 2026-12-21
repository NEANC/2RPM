# 在独立暂存目录中创建安装器、便携包和更新源。传入 vpk.dll 可使用未全局安装的工具。
[CmdletBinding()]
param(
    [string]$Vpk = 'vpk',
    [string]$OutputDir = '',
    [ValidatePattern('\A[0-9A-Fa-f]{40}\z')][string]$SigningThumbprint
)

$ErrorActionPreference = 'Stop'
$env:VPK_DISABLE_TELEMETRY = 'true'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$repo = Split-Path -Parent $PSScriptRoot
if ($SigningThumbprint) {
    $cert = Get-Item -LiteralPath "Cert:\CurrentUser\My\$SigningThumbprint"
    if (-not $cert.HasPrivateKey) { throw '签名证书缺少私钥。' }
    if ($env:VPK_SIGN_TEMPLATE -or $env:VPK_AZURE_TRUSTED_SIGN_FILE) {
        throw '请先取消其他 Velopack 签名方式，再指定证书指纹。'
    }
}
$release = Join-Path $repo 'target\release'
$cli = Join-Path $release '2RPM.exe'
$versionText = & $cli --version
if ($LASTEXITCODE -ne 0 -or $versionText -notmatch '^2RPM ([0-9]+\.[0-9]+\.[0-9]+[-.a-zA-Z0-9]*)$') {
    throw '无法读取 CLI 版本，请先构建完整工作区。'
}
$version = $Matches[1]
if (-not $OutputDir) {
    $OutputDir = Join-Path $repo "target\packages\$version"
}
$stage = Join-Path $repo ('target\pack-' + [Guid]::NewGuid().ToString('N'))
$inputDir = (New-Item -ItemType Directory -Path (Join-Path $stage 'app')).FullName
$output = Join-Path $stage 'out'
foreach ($name in @('2RPM.exe', '2RPM-GUI.exe')) {
    $file = Join-Path $release $name
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
    $check = Start-Process -FilePath $file -ArgumentList "--self-update-verify --expected-version $version --expected-sha256 $hash" -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode -ne 0) { throw "$name 版本或身份不匹配。" }
    Copy-Item -LiteralPath $file -Destination $inputDir
}
$launcher = Join-Path $release '2RPM-Launcher.exe'
Copy-Item -LiteralPath $launcher -Destination $inputDir
foreach ($name in @('python312.dll', 'python3.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'python312._pth', 'python')) {
    Copy-Item -LiteralPath (Join-Path $release $name) -Destination $inputDir -Recurse
}
# 通知代码随版本包一起切换，禁止使用上次构建的模块。
foreach ($src in (Get-ChildItem -LiteralPath (Join-Path $repo 'python\notification') -Filter '*.py' -File)) {
    $copy = Join-Path $inputDir ('python\notification\' + $src.Name)
    if ((Get-FileHash -LiteralPath $src.FullName).Hash -ne (Get-FileHash -LiteralPath $copy).Hash) {
        throw '通知模块已变更，请先重新运行 tools\prepare-python.ps1。'
    }
}
$loader = Join-Path $release 'WebView2Loader.dll'
if (Test-Path -LiteralPath $loader) { Copy-Item -LiteralPath $loader -Destination $inputDir }
Copy-Item -LiteralPath (Join-Path $repo 'LICENSE') -Destination $inputDir
Copy-Item -LiteralPath (Join-Path $repo 'docs\Rust版使用说明.md') -Destination (Join-Path $inputDir 'README.md')

# 仅使用本次构建的辅助程序，保留本机已安装的 vpk 和 NuGet 缓存原样。
if ($Vpk.EndsWith('.dll')) {
    $tool = Get-Item -LiteralPath $Vpk
} else {
    $toolRoot = Split-Path -Parent (Get-Command $Vpk -CommandType Application).Source
    $tool = Get-Item -Path (Join-Path $toolRoot '.store\vpk\*\vpk\*\tools\net10.0\any\vpk.dll')
}
& python -I -B -X utf8 (Join-Path $PSScriptRoot 'build-velopack.py') $stage $tool.VersionInfo.ProductVersion
if ($LASTEXITCODE -ne 0) { throw 'Velopack 辅助程序构建失败。' }
$private = (New-Item -ItemType Directory -Path (Join-Path $stage 'tools\net10.0')).FullName
Copy-Item -LiteralPath $tool.DirectoryName -Destination (Join-Path $private 'any') -Recurse
$vendor = (New-Item -ItemType Directory -Path (Join-Path $stage 'vendor')).FullName
$helpers = Join-Path $repo 'target\velopack-build\x86_64-pc-windows-msvc\release'
foreach ($name in @('setup', 'update', 'stub')) {
    Copy-Item -LiteralPath (Join-Path $helpers "$name.exe") -Destination (Join-Path $vendor "$($name)_x64.exe")
}
Copy-Item -LiteralPath (Join-Path $stage 'velopack\LICENSE') -Destination (Join-Path $inputDir 'LICENSE-Velopack.txt')

# Rust 在 main 中调用 VelopackApp，跳过仅适用于托管程序集的入口检查。
$arguments = @('pack', '--packId', 'NEANC.2RPM', '--packVersion', $version,
    '--packDir', $inputDir, '--mainExe', '2RPM-GUI.exe', '--packTitle', '2RPM-GUI',
    '--packAuthors', 'NEANC', '--runtime', 'win-x64', '--icon', (Join-Path $repo 'apps\gui\icons\icon.ico'),
    '--framework', 'webview2', '--delta', 'None', '--outputDir', $output, '--skipVeloAppCheck')
if ($SigningThumbprint) {
    # /sha1 按指纹选择个人证书，文件摘要使用 SHA-256。保留 Python 和微软运行库原签名。
    $signing = Join-Path $tool.DirectoryName '..\..\..\vendor\signing'
    Copy-Item -LiteralPath $signing -Destination $vendor -Recurse
    $arguments += @('--signParams', "/sha1 $SigningThumbprint /s My /fd SHA256",
        '--signExclude', '(?i)^(?!.*\.exe$)')
}
& dotnet (Join-Path $private 'any\vpk.dll') @arguments
if ($LASTEXITCODE -ne 0) { throw 'Velopack 打包失败。' }
if ($SigningThumbprint) {
    & (Join-Path $PSScriptRoot 'test-signature.ps1') -Path (Join-Path $output 'NEANC.2RPM-win-Setup.exe') -SigningThumbprint $SigningThumbprint
}

# Velopack 为主程序创建 GUI 入口，CLI 入口仅补到便携 ZIP，更新包保留版本化副本。
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$portable = Join-Path $output 'NEANC.2RPM-win-Portable.zip'
$zip = [IO.Compression.ZipFile]::Open($portable, [IO.Compression.ZipArchiveMode]::Update)
try {
    if ($zip.GetEntry('2RPM.exe') -or -not $zip.GetEntry('2RPM-GUI.exe') -or -not $zip.GetEntry('.portable')) {
        throw '无法识别便携版目录结构。'
    }
    # 从最终包复制启动器，避免用签名前的构建产物覆盖签名。
    $source = $zip.GetEntry('current/2RPM-Launcher.exe').Open()
    try {
        $entry = $zip.CreateEntry('2RPM.exe').Open()
        try { $source.CopyTo($entry) } finally { $entry.Dispose() }
    } finally {
        $source.Dispose()
    }
} finally {
    $zip.Dispose()
}

$asset = (Get-Content -LiteralPath (Join-Path $output 'releases.win.json') -Raw -Encoding UTF8 | ConvertFrom-Json).Assets[0]
$package = "NEANC.2RPM-$version-full.nupkg"
if ($asset.FileName -ne $package -or $asset.Version -ne $version -or $asset.PackageId -ne 'NEANC.2RPM' -or
    $asset.SHA256 -ne (Get-FileHash -LiteralPath (Join-Path $output $package) -Algorithm SHA256).Hash) {
    throw '更新索引与完整包不一致。'
}
$destination = (New-Item -ItemType Directory -Force -Path $OutputDir).FullName
$checksums = foreach ($name in @('NEANC.2RPM-win-Setup.exe', 'NEANC.2RPM-win-Portable.zip', $package, 'releases.win.json')) {
    $file = Join-Path $output $name
    Copy-Item -LiteralPath $file -Destination $destination -Force
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $name"
}
[IO.File]::WriteAllLines((Join-Path $destination 'SHA256SUMS.txt'), [string[]]$checksums, [Text.Encoding]::ASCII)
Write-Output "已打包 $version 到 $destination"

# 仅清理本次创建且位于工作区 target 下的暂存目录。
$target = (Resolve-Path -LiteralPath (Join-Path $repo 'target')).Path
$resolved = (Resolve-Path -LiteralPath $stage).Path
if ((Split-Path -Parent $resolved) -eq $target -and (Split-Path -Leaf $resolved) -match '^pack-[a-f0-9]{32}$') {
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
