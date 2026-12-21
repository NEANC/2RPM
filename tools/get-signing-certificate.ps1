# 在当前用户的个人证书库复用 2RPM 自签名证书，只将公开证书写入构建目录。
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$subject = 'CN=2RPM (NEANC)'
$name = '2RPM local code signing'
$now = Get-Date
$cert = Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert |
    Where-Object {
        $_.Subject -eq $subject -and $_.Issuer -eq $subject -and $_.FriendlyName -eq $name -and
        $_.HasPrivateKey -and $_.NotBefore -le $now -and $_.NotAfter -gt $now
    } | Sort-Object NotAfter -Descending | Select-Object -First 1

if (-not $cert) {
    $options = @{
        Type = 'CodeSigningCert'
        Subject = $subject
        FriendlyName = $name
        CertStoreLocation = 'Cert:\CurrentUser\My'
        Provider = 'Microsoft Software Key Storage Provider'
        KeyAlgorithm = 'RSA'
        KeyLength = 3072
        KeyUsage = 'DigitalSignature'
        KeyExportPolicy = 'NonExportable'
        HashAlgorithm = 'SHA256'
        NotAfter = $now.AddYears(3)
    }
    $cert = New-SelfSignedCertificate @options
}

# 同名证书可能由其他工具创建，返回指纹前核对实际私钥的类型、长度和导出策略。
$key = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
try {
    if ($key -isnot [Security.Cryptography.RSACng] -or $key.KeySize -ne 3072 -or
        $key.Key.ExportPolicy -ne [Security.Cryptography.CngExportPolicies]::None) {
        throw "证书 $($cert.Thumbprint) 的密钥不符合要求，请核对个人证书库中的 2RPM 证书。"
    }
} finally {
    if ($key) { $key.Dispose() }
}

$directory = Join-Path (Split-Path -Parent $PSScriptRoot) 'target\signing'
[void][IO.Directory]::CreateDirectory($directory)
[IO.File]::WriteAllBytes((Join-Path $directory '2RPM.cer'), $cert.RawData)
$cert.Thumbprint
