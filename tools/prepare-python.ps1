# 只制备分发运行库，构建机使用 uv 管理 Python 和依赖。
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$target = (New-Item -ItemType Directory -Force -Path (Join-Path $repo 'target')).FullName
$version = '3.12.10'
$name = "python-$version-embed-amd64.zip"
$archive = Join-Path $target $name
$expected = '4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3'
if (-not (Test-Path -LiteralPath $archive)) {
    Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/$version/$name" -OutFile "$archive.part"
    Move-Item -LiteralPath "$archive.part" -Destination $archive -Force
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expected) {
    throw "CPython 校验失败，请移除损坏的缓存 $archive 后重试。"
}

$stage = Join-Path $target ("embed-" + [guid]::NewGuid().ToString('N'))
$runtime = Join-Path $stage 'python'
$packages = Join-Path $runtime 'site-packages'
$requirements = Join-Path $stage 'requirements.txt'
Push-Location -LiteralPath $repo
try {
    Expand-Archive -LiteralPath $archive -DestinationPath $runtime
    # 嵌入时不需要解释器入口，搜索路径由 DLL 同目录的 _pth 限定。
    foreach ($file in @('python.exe', 'pythonw.exe', 'python312._pth', 'python.cat')) {
        Remove-Item -LiteralPath (Join-Path $runtime $file)
    }
    foreach ($file in @('python312.dll', 'python3.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')) {
        Move-Item -LiteralPath (Join-Path $runtime $file) -Destination $stage
    }
    [IO.File]::WriteAllLines((Join-Path $stage 'python312._pth'),
        @('python\python312.zip', 'python', 'python\site-packages'), [Text.Encoding]::ASCII)
    & uv export --locked --no-dev --no-emit-project --no-header --no-annotate --output-file $requirements --quiet
    if ($LASTEXITCODE) { throw 'uv.lock 与项目不一致。' }
    & uv pip install --python 3.12 --target $packages --only-binary :all: --no-deps --require-hashes --link-mode copy -r $requirements
    if ($LASTEXITCODE) { throw '安装推送依赖失败。' }
    Remove-Item -LiteralPath $requirements
    # 只保留宿主需要的运行模块和许可证，不分发依赖的命令行入口或自测。
    foreach ($relative in @('bin', 'Crypto\SelfTest')) {
        $path = Join-Path $packages $relative
        if (Test-Path -LiteralPath $path) {
            $resolved = (Resolve-Path -LiteralPath $path).Path
            if ($resolved -ne "$packages\$relative") { throw "暂存路径异常 $path" }
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
    if (Get-ChildItem -LiteralPath $runtime -File -Recurse -Filter '*.exe') {
        throw '内嵌运行库不允许包含额外可执行入口。'
    }
    $src = Join-Path $repo 'python\notification'
    if (Test-Path -LiteralPath $src) {
        $dest = New-Item -ItemType Directory -Path (Join-Path $runtime 'notification')
        Get-ChildItem -LiteralPath $src -Filter '*.py' -File | Copy-Item -Destination $dest.FullName
    }
    # 同一组文件用于 cargo test、直接运行及发行。仅更新带有官方标准库的生成目录。
    foreach ($profile in @('debug', 'release')) {
        $bin = (New-Item -ItemType Directory -Force -Path (Join-Path $target $profile)).FullName
        $old = Join-Path $bin 'python'
        if (Test-Path -LiteralPath $old) {
            $resolved = (Resolve-Path -LiteralPath $old).Path
            if ($resolved -ne "$target\$profile\python" -or -not (Test-Path -LiteralPath "$resolved\python312.zip")) {
                throw "无法识别已有目录 $old"
            }
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
        Get-ChildItem -LiteralPath $stage | Copy-Item -Destination $bin -Recurse -Force
    }
    Write-Output "已准备 Windows x64 CPython $version。"
} finally {
    Pop-Location
    if ((Test-Path -LiteralPath $stage) -and (Split-Path -Parent (Resolve-Path -LiteralPath $stage).Path) -eq $target) {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
