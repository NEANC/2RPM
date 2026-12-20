//! Server酱三种服务由 SendKey 前缀选择，旧通道名只决定配置字段。

use serde_json::Value;

/// 保留密钥大小写和 UID 原文，避免解析长数字时溢出或丢失前导零。
pub fn resolve_url(sendkey: &str) -> Result<String, &'static str> {
    let key = sendkey.trim();
    if key.is_empty() {
        return Err("Server酱推送密钥不能为空");
    }
    if let Some(rest) = key.strip_prefix("scx-") {
        let (uid, _) = rest
            .split_once('-')
            .filter(|(uid, token)| {
                (1..=20).contains(&uid.len())
                    && !uid.starts_with('0')
                    && uid.bytes().all(|b| b.is_ascii_digit())
                    && !token.is_empty()
                    && !token.contains(['\r', '\n', '\u{2028}', '\u{2029}'])
            })
            .ok_or("Server酱 Max 密钥格式无效")?;
        return Ok(format!("https://{uid}.max.ft07.com/{key}.send"));
    }
    if let Some(rest) = key.strip_prefix("sctp") {
        let (uid, _) = rest
            .split_once('t')
            .filter(|(uid, _)| !uid.is_empty() && uid.bytes().all(|b| b.is_ascii_digit()))
            .ok_or("Server酱³ 密钥格式无效")?;
        return Ok(format!("https://{uid}.push.ft07.com/send/{key}.send"));
    }
    Ok(format!("https://sctapi.ftqq.com/{key}.send"))
}

/// 延用旧配置中的字段名，防止错误前缀被发送到其他服务。
pub(super) fn sendkey(channel: &Value) -> &str {
    let field = if channel["provider"] == "serverchanturbo" {
        "sctkey"
    } else {
        "sckey"
    };
    channel[field].as_str().unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 前缀区分大小写，Max 支持二十位 UID 和含连字符的密钥主体。
    #[test]
    fn routes_keys_without_rewriting_them() {
        for (key, expected) in [
            (
                "  scx-42-MiX-aB \n",
                "https://42.max.ft07.com/scx-42-MiX-aB.send",
            ),
            (
                "scx-99999999999999999999-T",
                "https://99999999999999999999.max.ft07.com/scx-99999999999999999999-T.send",
            ),
            (
                "sctp007tAbCt",
                "https://007.push.ft07.com/send/sctp007tAbCt.send",
            ),
            (" SCTp1tMixed ", "https://sctapi.ftqq.com/SCTp1tMixed.send"),
            ("SCT-demo", "https://sctapi.ftqq.com/SCT-demo.send"),
        ] {
            assert_eq!(resolve_url(key).unwrap(), expected);
        }
    }
}
