//! Server酱三种服务由 SendKey 前缀选择，旧通道名只决定配置字段。

use serde_json::{Value, json};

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

/// 仅复制官方参数。旧 YAML 常将单个通道编号写成整数。
pub(super) fn params(title: &str, desp: &str, options: &Value) -> Result<Value, String> {
    let mut body = json!({"title":title, "desp":desp});
    for name in ["tags", "short", "channel", "openid"] {
        match &options[name] {
            Value::Null => {}
            Value::String(text) if text.is_empty() => {}
            Value::String(text) => body[name] = json!(text),
            Value::Number(id) if name == "channel" && id.is_u64() => {
                body[name] = json!(id.to_string())
            }
            _ => return Err(format!("Server酱参数 {name} 必须是字符串")),
        }
    }
    let noip = &options["noip"];
    if noip == 1 || noip == "1" {
        body["noip"] = json!(1);
    } else if !noip.is_null() && noip != "" {
        return Err("Server酱参数 noip 只能填 1 或留空".into());
    }
    Ok(body)
}

/// HTTP 错误也可能携带完整的 code、message 和 data，原始内容不应写入日志。
pub struct ScSendResponse {
    pub status: reqwest::StatusCode,
    pub body: Value,
}

impl ScSendResponse {
    /// 仅将 HTTP 状态和数字业务码传给 CLI、GUI 及日志。
    pub fn check(&self) -> Result<(), String> {
        let result = super::check_business_response("serverchan", &self.body);
        if self.status.is_success() {
            return result;
        }
        let http = format!("HTTP {}", self.status.as_u16());
        Err(match result {
            Ok(()) => http,
            Err(error) => format!("{http}，{error}"),
        })
    }
}

/// 发送一次 Server酱通知，保留服务端的完整 JSON 回执。
/// 无正文时传空字符串，无可选参数时传空对象。不要将原始回执写入日志。
pub fn sc_send(
    sendkey: &str,
    title: &str,
    desp: &str,
    options: &Value,
) -> Result<ScSendResponse, String> {
    post(&resolve_url(sendkey)?, &params(title, desp, options)?)
}

/// 非 JSON 错误页只保留 HTTP 状态。
fn post(url: &str, body: &Value) -> Result<ScSendResponse, String> {
    let response = super::http_client()?
        .post(url)
        .header(
            reqwest::header::CONTENT_TYPE,
            "application/json;charset=utf-8",
        )
        .json(body)
        .send()
        .map_err(super::network_error)?;
    let status = response.status();
    let body = response.json().map_err(|_| {
        if status.is_success() {
            "Server酱未返回有效发送结果".to_string()
        } else {
            format!("HTTP {}", status.as_u16())
        }
    })?;
    Ok(ScSendResponse { status, body })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::local_server;

    /// 通过回环服务核对请求线、编码、图文内容、白名单参数以及完整回执。
    #[test]
    fn sends_json_with_markdown_and_only_supported_options() {
        let receipt = json!({"code":0, "message":"成功", "data":{"pushid":"demo"}});
        let (url, thread) = local_server("200 OK", &receipt.to_string());
        let options = json!({"provider":"serverchanturbo","sctkey":"private","title":"不能覆盖",
            "tags":"通知|测试","short":"简述","noip":1,"channel":"9|66","openid":"a,b|c"});
        let desp = "中文正文\n\n![测试](https://example.invalid/test.png)";
        let body = params("完成", desp, &options).unwrap();
        let response = post(&format!("{url}/test.send"), &body).unwrap();
        assert_eq!(response.body, receipt);
        response.check().unwrap();
        let request = thread.join().unwrap();
        let (headers, payload) = request.split_once("\r\n\r\n").unwrap();
        assert!(headers.starts_with("POST /test.send HTTP/1.1"));
        assert!(
            headers
                .to_lowercase()
                .contains("content-type: application/json;charset=utf-8")
        );
        assert_eq!(
            serde_json::from_str::<Value>(payload).unwrap(),
            json!({
                "title":"完成","desp":desp,"tags":"通知|测试","short":"简述","noip":1,
                "channel":"9|66","openid":"a,b|c"
            })
        );
    }

    /// 空选项不写入 JSON，表单文本和历史通道编号按协议转换。
    #[test]
    fn normalizes_optional_values() {
        assert_eq!(
            params("T", "", &json!({"noip":"","channel":null,"short":""})).unwrap(),
            json!({"title":"T","desp":""})
        );
        assert_eq!(
            params("T", "", &json!({"noip":"1","channel":9})).unwrap(),
            json!({"title":"T","desp":"","noip":1,"channel":"9"})
        );
    }

    /// 错误页和失败回执均不得将原文返回给 GUI。
    #[test]
    fn redacts_error_bodies_and_keeps_status_and_codes() {
        for (status, body, expected) in [
            (
                "400 Bad Request",
                r#"{"code":40001,"message":"private"}"#,
                "HTTP 400，Server酱返回错误码 40001",
            ),
            (
                "400 Bad Request",
                r#"{"code":0,"data":{"errno":12,"error":"private"}}"#,
                "HTTP 400，Server酱返回错误码 12",
            ),
            ("400 Bad Request", r#"{"code":0}"#, "HTTP 400"),
            ("502 Bad Gateway", "private", "HTTP 502"),
            ("200 OK", "private", "Server酱未返回有效发送结果"),
        ] {
            let (url, thread) = local_server(status, body);
            let result = post(&url, &json!({}));
            if let Ok(json) = serde_json::from_str::<Value>(body) {
                assert_eq!(result.as_ref().unwrap().body, json);
            }
            assert_eq!(
                result.and_then(|response| response.check()).unwrap_err(),
                expected
            );
            thread.join().unwrap();
        }
    }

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
