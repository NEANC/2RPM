# 校验本机构建产物并从独立的中文目录执行便携入口。
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ReleaseDir,
    [string]$Sandbox = [IO.Path]::GetTempPath(),
    [ValidatePattern('\A[0-9A-Fa-f]{40}\z')][string]$SigningThumbprint
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$release = (Resolve-Path -LiteralPath $ReleaseDir).Path
$asset = (Get-Content -LiteralPath (Join-Path $release 'releases.win.json') -Raw -Encoding UTF8 | ConvertFrom-Json).Assets[0]
$package = "NEANC.2RPM-$($asset.Version)-full.nupkg"
$portable = 'NEANC.2RPM-win-Portable.zip'
$checksums = @(Get-Content -LiteralPath (Join-Path $release 'SHA256SUMS.txt'))
foreach ($name in @($portable, 'NEANC.2RPM-win-Setup.exe', 'releases.win.json', $package)) {
    $hash = (Get-FileHash -LiteralPath (Join-Path $release $name) -Algorithm SHA256).Hash
    if ($checksums -notcontains "$hash  $name") { throw "文件摘要不匹配 $name" }
}
if ($asset.FileName -ne $package -or $asset.SHA256 -ne $hash) { throw '更新索引不匹配。' }

# 核对两个包中的可执行入口、标准库、业务模块、证书和许可文件。
function Test-RpmArchive([string]$Name, [string]$Prefix) {
    $archive = [IO.Compression.ZipFile]::OpenRead((Join-Path $release $Name))
    try {
        $entries = @($archive.Entries | ForEach-Object { $_.FullName.Replace('\', '/') })
        $required = @('2RPM.exe', '2RPM-GUI.exe', '2RPM-Launcher.exe', 'sq.version', 'python312.dll',
            'LICENSE', 'LICENSE-Velopack.txt', 'python312._pth', 'python/python312.zip', 'python/LICENSE.txt', 'python/_ssl.pyd',
            'python/site-packages/onepush/core.py', 'python/site-packages/certifi/cacert.pem',
            'python/notification/batch.py', 'python/notification/serverchan.py')
        foreach ($file in $required) {
            if ($entries -notcontains "$Prefix$file") { throw "$Name 缺少 $Prefix$file" }
        }
        $license = $archive.GetEntry("${Prefix}LICENSE").Open()
        try {
            $source = Join-Path $PSScriptRoot '..\LICENSE'
            if ((Get-FileHash -InputStream $license).Hash -ne (Get-FileHash -LiteralPath $source).Hash) {
                throw "$Name 中的项目许可证与仓库不一致。"
            }
        } finally {
            $license.Dispose()
        }
        if ($Prefix -eq 'current/') {
            foreach ($file in @('.portable', '2RPM.exe', '2RPM-GUI.exe', 'Update.exe')) {
                if ($entries -notcontains $file) { throw "便携版缺少 $file" }
            }
        }
        if ($entries -match '/python/.*\.exe$|/__pycache__/|\.pyc$|/\.venv/') { throw "$Name 含有额外入口或开发缓存。" }
        if (-not ($entries -match '/onepush-[^/]+\.dist-info/licenses/LICENSE')) { throw '缺少 OnePush 许可。' }
    } finally {
        $archive.Dispose()
    }
}

Test-RpmArchive $portable 'current/'
Test-RpmArchive $package 'lib/app/'
$base = (Resolve-Path -LiteralPath $Sandbox).Path.TrimEnd('\')
$work = Join-Path $base ('便携 测试 ' + [guid]::NewGuid().ToString('N'))
# 构建机的解释器仅运行回环测试服务，被测程序的搜索路径中没有 Python。
$driver = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
& $driver -I -B -X utf8 (Join-Path $PSScriptRoot 'check-velopack.py') (Join-Path $release $package)
if ($LASTEXITCODE -ne 0) { throw '安装器或更新器依赖校验失败。' }
$original = @{}
foreach ($name in @('Path', 'PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV')) {
    $original[$name] = [Environment]::GetEnvironmentVariable($name)
}
try {
    [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $release $portable), $work)
    if ($SigningThumbprint) {
        # 完整包的程序已与便携版逐个比较。运行任何入口前先验签。
        $programs = @((Join-Path $release 'NEANC.2RPM-win-Setup.exe'))
        $programs += (Get-ChildItem -LiteralPath $work -Recurse -File -Filter '*.exe').FullName
        & (Join-Path $PSScriptRoot 'test-signature.ps1') -Path $programs -SigningThumbprint $SigningThumbprint
        Write-Output "已验证 $($programs.Count) 个程序的签名 $SigningThumbprint。"
    }
    $cli = Join-Path $work '2RPM.exe'
    $copy = Join-Path $work 'current\2RPM-Launcher.exe'
    if ((Get-FileHash -LiteralPath $cli).Hash -ne (Get-FileHash -LiteralPath $copy).Hash) {
        throw '启动器与版本目录副本不一致。'
    }
    $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:PYTHONHOME = Join-Path $work '无效 Python 环境'
    $env:PYTHONPATH = $env:PYTHONHOME
    $env:VIRTUAL_ENV = $env:PYTHONHOME
    if ((& $cli --version) -ne "2RPM $($asset.Version)") { throw '便携版版本不符。' }
    $config = Join-Path $work '配置 文件.yaml'
    [IO.File]::WriteAllText($config, 'monitor: {target: sandbox-only.exe}')
    & $cli --check -c '配置 文件.yaml'
    if ($LASTEXITCODE -ne 0) { throw '便携入口不能读取根目录配置。' }
    if ((Test-Path -LiteralPath (Join-Path $work 'logs')) -or (Test-Path -LiteralPath (Join-Path $work 'config.yaml'))) {
        throw '只读检查产生了用户文件。'
    }
    & $driver -I -S -B (Join-Path $PSScriptRoot 'check-delivery.py') $work
    if ($LASTEXITCODE -ne 0) { throw '便携包的通知回环测试失败。' }
    Write-Output "安装包摘要、更新索引、包内容与便携版离线校验通过 $($asset.Version)。"
} finally {
    foreach ($name in $original.Keys) { [Environment]::SetEnvironmentVariable($name, $original[$name]) }
    if (Test-Path -LiteralPath $work) {
        $folder = (Resolve-Path -LiteralPath $work).Path
        if ((Split-Path -Parent $folder).TrimEnd('\') -eq $base -and (Split-Path -Leaf $folder) -match '^便携 测试 [0-9a-f]{32}$') {
            Remove-Item -LiteralPath $folder -Recurse -Force
        }
    }
}
