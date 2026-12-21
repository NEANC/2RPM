# 传入可信的旧版便携包与本次构建的更新目录，在独立目录演练升级。
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PreviousZip,
    [Parameter(Mandatory = $true)][string]$ReleaseDir,
    [string]$OlderLauncher = '',
    [switch]$SimulatePreviousLayout
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$repo = Split-Path -Parent $PSScriptRoot
$feed = (Resolve-Path -LiteralPath $ReleaseDir).Path
$old = (Resolve-Path -LiteralPath $PreviousZip).Path
$asset = (Get-Content -LiteralPath (Join-Path $feed 'releases.win.json') -Raw -Encoding UTF8 | ConvertFrom-Json).Assets[0]
$work = Join-Path $repo ('target\upgrade-' + [Guid]::NewGuid().ToString('N'))
$originalRoot = $env:RPM_TEST_PACKAGE_ROOT
$originalFeed = $env:RPM_TEST_PACKAGE_FEED
$originalWeb = $env:WEBVIEW2_USER_DATA_FOLDER

# 调用隐藏的 GUI，覆盖 SDK 快速回调及 Vue 首个快照，限制单次验证时间。
function Invoke-RpmGuiCheck([string]$File, [string]$Arguments) {
    $app = Start-Process -FilePath $File -ArgumentList $Arguments -WindowStyle Hidden -PassThru
    [void]$app.Handle
    if (-not $app.WaitForExit(30000)) { $app.Kill(); throw 'GUI 验证超时。' }
    if ($app.ExitCode -ne 0) { throw "GUI 验证退出码 $($app.ExitCode)。" }
}

Push-Location $repo
try {
    $env:RPM_TEST_PACKAGE_FEED = $feed
    foreach ($kind in @('installed', 'portable')) {
        $root = Join-Path $work "沙盒 $kind"
        [IO.Compression.ZipFile]::ExtractToDirectory($old, $root)
        # 无历史产物的 CI 使用当前 ZIP 与合成旧清单，真实升级验收仍传入旧版 ZIP。
        if ($SimulatePreviousLayout) {
            $manifest = Join-Path $root 'current\sq.version'
            $text = [IO.File]::ReadAllText($manifest)
            $oldVersion = '<version>5.0.0-alpha.0</version>'
            $updated = $text.Replace("<version>$($asset.Version)</version>", $oldVersion)
            if ($updated -eq $text) { throw '不能创建旧版测试清单。' }
            [IO.File]::WriteAllText($manifest, $updated)
            Remove-Item -LiteralPath (Join-Path $root 'current\2RPM-Launcher.exe')
        }
        $marker = Join-Path $root '.portable'
        if (-not (Test-Path -LiteralPath $marker)) { throw '旧版包缺少便携标记。' }
        if ($kind -eq 'installed') { Remove-Item -LiteralPath $marker }
        $launcher = Join-Path $root '2RPM.exe'
        $copy = Join-Path $root 'current\2RPM-Launcher.exe'
        # 模拟旧版便携包缺少根入口，改动仅限本次新建的沙盒。
        if (Test-Path -LiteralPath $launcher) { Remove-Item -LiteralPath $launcher }
        $env:RPM_TEST_PACKAGE_ROOT = $root
        $env:WEBVIEW2_USER_DATA_FOLDER = Join-Path $work "web-$kind"
        [IO.File]::WriteAllText((Join-Path $root '.2rpm-test-fixture'), $kind)
        $files = @{
            'config.yaml' = "monitor: {target: sandbox-only.exe}"
            '2RPM-GUI.preferences.json' = '{"theme":"light","auto_save":false}'
            'logs\keep.log' = '保留运行日志'
            'screenshot\v5\keep.jpg' = '保留图片'
        }
        foreach ($key in $files.Keys) {
            $file = Join-Path $root $key
            [void][IO.Directory]::CreateDirectory((Split-Path -Parent $file))
            [IO.File]::WriteAllText($file, $files[$key])
        }
        & cargo test --locked -p rpm-gui --lib update::tests::packaged_upgrade -- --ignored --exact
        if ($LASTEXITCODE -ne 0) { throw "$kind 下载验证失败。" }
        $package = Join-Path (Join-Path $root 'packages') $asset.FileName
        if ($kind -eq 'installed') {
            if ((Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash -ne $asset.SHA256) {
                throw '安装版更新包校验失败。'
            }
            if (Test-Path -LiteralPath $launcher) { throw '安装版不应增加便携入口。' }
            Write-Output '安装版布局的离线检查、下载、校验与取消通过。'
            continue
        }
        $manifest = Join-Path $root 'current\sq.version'
        $deadline = [DateTime]::UtcNow.AddSeconds(90)
        # 清单先于更新回调完成，过早启动的 CLI 会被 Velopack 结束。
        $updater = Join-Path $root 'Update.exe'
        do {
            Start-Sleep -Milliseconds 300
            $ready = (Test-Path -LiteralPath $manifest) -and
                ([IO.File]::ReadAllText($manifest).Contains("<version>$($asset.Version)</version>")) -and
                -not (Get-Process -Name Update -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $updater })
        } until ($ready -or [DateTime]::UtcNow -ge $deadline)
        if (-not $ready) { throw "升级超时，请检查 $work 中的日志。" }
        $cli = Join-Path $root 'current\2RPM.exe'
        $gui = Join-Path $root 'current\2RPM-GUI.exe'
        if ((& $cli --version) -ne "2RPM $($asset.Version)") { throw 'CLI 升级失败。' }
        & $cli --check
        if ($LASTEXITCODE -ne 0) { throw '升级后无法读取原配置。' }
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        while (-not (Test-Path -LiteralPath $launcher) -and [DateTime]::UtcNow -lt $deadline) {
            Start-Sleep -Milliseconds 200
        }
        if (-not (Test-Path -LiteralPath $launcher)) { throw '旧包升级后缺少根目录 CLI。' }
        if ((Get-FileHash -LiteralPath $launcher).Hash -ne (Get-FileHash -LiteralPath $copy).Hash) {
            throw '升级回调未写入当前版本启动器。'
        }
        if (-not (Test-Path -LiteralPath (Join-Path $root '2RPM-GUI.exe'))) { throw 'GUI 入口缺失。' }
        & $launcher --check
        if ($LASTEXITCODE -ne 0) { throw '升级后根目录 CLI 无法读取原配置。' }

        # 即使首次回调被中断，下次启动也补齐；同名用户文件绝不覆盖。
        Remove-Item -LiteralPath $launcher
        Invoke-RpmGuiCheck $gui '--smoke-test'
        $expected = (Get-FileHash -LiteralPath $copy).Hash
        if ((Get-FileHash -LiteralPath $launcher).Hash -ne $expected) { throw '首次启动没有补齐入口。' }
        $hook = "--veloapp-updated $($asset.Version)"
        if ($OlderLauncher) {
            Copy-Item -LiteralPath $OlderLauncher -Destination $launcher -Force
            Invoke-RpmGuiCheck $gui $hook
            if ((Get-FileHash -LiteralPath $launcher).Hash -ne $expected) { throw '识别到旧启动器后没有升级。' }
        }
        [IO.File]::WriteAllText($launcher, 'user-file')
        Invoke-RpmGuiCheck $gui $hook
        if ([IO.File]::ReadAllText($launcher) -cne 'user-file') { throw '用户文件被覆盖。' }
        Remove-Item -LiteralPath $launcher
        Invoke-RpmGuiCheck $gui $hook
        if ((Get-FileHash -LiteralPath $launcher).Hash -ne $expected) { throw '回调无法恢复入口。' }
        foreach ($key in $files.Keys) {
            if ([IO.File]::ReadAllText((Join-Path $root $key)) -cne $files[$key]) { throw "$key 发生变化。" }
        }
        Write-Output "便携版已切换至 $($asset.Version)，CLI、GUI 与用户数据验证通过。"
    }
} finally {
    Pop-Location
    $env:RPM_TEST_PACKAGE_ROOT = $originalRoot
    $env:RPM_TEST_PACKAGE_FEED = $originalFeed
    $env:WEBVIEW2_USER_DATA_FOLDER = $originalWeb
}
