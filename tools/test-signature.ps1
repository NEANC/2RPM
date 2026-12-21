# 核对嵌入式 Authenticode 签名，允许指定的自签证书未加入系统信任库。
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string[]]$Path,
    [Parameter(Mandatory = $true)][ValidatePattern('\A[0-9A-Fa-f]{40}\z')][string]$SigningThumbprint
)

$ErrorActionPreference = 'Stop'
# PowerShell 把 CERT_E_UNTRUSTEDROOT 归为 UnknownError，按系统语言精确匹配此错误。
$untrustedRoot = [ComponentModel.Win32Exception]::new(0x800B0109).Message
$now = Get-Date
foreach ($file in $Path) {
    $signature = Get-AuthenticodeSignature -LiteralPath $file
    $cert = $signature.SignerCertificate
    $selfSigned = $signature.Status -eq 'UnknownError' -and $signature.StatusMessage -eq $untrustedRoot -and
        $cert.Subject -eq $cert.Issuer -and $cert.NotBefore -le $now -and $cert.NotAfter -gt $now
    if ($signature.SignatureType -ne 'Authenticode' -or $cert.Thumbprint -ne $SigningThumbprint -or
        ($signature.Status -ne 'Valid' -and -not $selfSigned)) {
        throw "签名验证失败 $file ($($signature.Status), $($cert.Thumbprint))"
    }
}
