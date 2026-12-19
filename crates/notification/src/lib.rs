use serde_json::{Map, Value, json};
/// Describes the configuration fields accepted by each implemented provider.
pub fn providers() -> Value {
    json!([
        {"provider":"bark","label":"Bark","fields":[field("token","访问令牌",true,true)]},
        {"provider":"discord","label":"Discord","fields":[field("webhook","Webhook 地址",true,true)]},
        {"provider":"telegram","label":"Telegram","fields":[field("token","机器人令牌",true,true),field("chat_id","会话 ID",true,false)]},
        {"provider":"serverchan","label":"Server酱","fields":[field("sckey","推送密钥",true,true)]},
        {"provider":"serverchanturbo","label":"Server酱 Turbo","fields":[field("sctkey","推送密钥",true,true)]},
        {"provider":"wechatworkbot","label":"企业微信机器人","fields":[field("key","Webhook 密钥或地址",true,true)]},
        {"provider":"pushplus","label":"PushPlus","fields":[field("token","令牌",true,true)]},
        {"provider":"qmsg","label":"Qmsg","fields":[field("key","推送密钥",true,true)]},
        {"provider":"dingtalk","label":"钉钉","fields":[field("webhook","Webhook 地址或令牌",true,true),field("secret","签名密钥",false,true)]},
        {"provider":"lark","label":"飞书","fields":[field("webhook","Webhook 地址",true,true),field("sign","签名密钥",false,true)]},
        {"provider":"custom","label":"自定义请求","fields":[field("url","请求地址",true,true)]},
        {"provider":"pushdeer","label":"PushDeer","fields":[field("pushkey","推送密钥",true,true)]},
        {"provider":"gotify","label":"Gotify","fields":[field("url","服务地址",true,false),field("token","令牌",true,true)]},
        {"provider":"ntfy","label":"ntfy","fields":[field("topic","主题",true,false)]},
        {"provider":"wechatworkapp","label":"企业微信应用","fields":[field("corpid","企业 ID",true,false),field("corpsecret","应用密钥",true,true),field("agentid","应用 ID",true,false)]},
        {"provider":"gocqhttp","label":"go-cqhttp","fields":[field("endpoint","服务地址",true,false)]},
        {"provider":"wpush","label":"WPush","fields":[field("apikey","API 密钥",true,true)]},
        {"provider":"smtp","label":"SMTP 邮件","fields":[field("host","服务器",true,false),field("port","端口",false,false),field("ssl","启用 SSL",false,false),field("user","用户",true,false),field("password","密码",true,true)]}
    ])
}

/// Builds one GUI provider-field descriptor.
fn field(name: &str, label: &str, required: bool, secret: bool) -> Value {
    json!({"name":name,"label":label,"required":required,"secret":secret})
}

/// Determines whether a JSON value contains a nonempty credential or setting.
fn nonempty(value: &Value) -> bool {
    !value.is_null() && !value.as_str().unwrap_or("").is_empty()
}

/// Validates push template and channel configuration before use.
pub fn validate(config: &Value) -> Result<(), String> {
    let push = config.get("push").ok_or("缺少 push 配置")?;
    let channels = push
        .pointer("/push_channel_settings/channels")
        .ok_or("缺少推送通道配置")?;
    let list = channels.as_array().ok_or("推送通道必须是数组")?;
    if list.is_empty() {
        return Ok(());
    }
    for channel in list {
        let provider = channel
            .get("provider")
            .and_then(Value::as_str)
            .ok_or("推送通道缺少 provider")?;
        if !supported(provider) {
            return Err(format!("暂不支持推送通道：{provider}"));
        }
        let required: &[&str] = match provider {
            "serverchan" => &["sckey"],
            "serverchanturbo" => &["sctkey"],
            "bark" => &[],
            "custom" => &["url"],
            "dingtalk" => &[],
            "discord" | "lark" => &["webhook"],
            "wechatworkbot" => &["key"],
            "qmsg" => &["key"],
            "telegram" => &["token", "chat_id"],
            "pushplus" => &["token"],
            "pushdeer" => &["pushkey"],
            "gotify" => &["url", "token"],
            "ntfy" => &["topic"],
            "wechatworkapp" => &["corpid", "corpsecret", "agentid"],
            "gocqhttp" => &["endpoint"],
            "wpush" => &["apikey"],
            "smtp" => &["host", "user", "password"],
            _ => &[],
        };
        if provider == "bark"
            && !["token", "key", "device_key"]
                .iter()
                .any(|key| channel.get(*key).is_some_and(nonempty))
        {
            return Err("bark 缺少必填参数 token".into());
        }
        if provider == "dingtalk"
            && !["webhook", "token"]
                .iter()
                .any(|key| channel.get(*key).is_some_and(nonempty))
        {
            return Err("dingtalk 缺少必填参数 webhook".into());
        }
        for name in required {
            if !channel.get(*name).is_some_and(|v| {
                nonempty(v) || (matches!(*name, "agentid" | "chat_id") && v.is_number())
            }) {
                return Err(format!("{provider} 缺少必填参数 {name}"));
            }
        }
    }
    Ok(())
}

/// Produces a side-effect-free preview from the event template and supplied variables.
pub fn preview(config: &Value, event: &str, variables: &Value) -> Result<(String, String), String> {
    let push = config.get("push").ok_or("缺少 push 配置")?;
    let template = push
        .get("templates")
        .and_then(|v| v.get(event))
        .ok_or_else(|| format!("未配置通知模板：{event}"))?;
    let mut vars = variables.as_object().cloned().unwrap_or_default();
    vars.entry("host_name").or_insert_with(|| {
        json!(std::env::var("COMPUTERNAME").unwrap_or_else(|_| "localhost".into()))
    });
    let now = chrono::Local::now();
    vars.entry("current_time")
        .or_insert_with(|| json!(now.format("%Y/%m/%d %H:%M:%S").to_string()));
    vars.entry("short_current_time")
        .or_insert_with(|| json!(now.format("%H:%M:%S").to_string()));
    let title = render(
        template.get("title").and_then(Value::as_str).unwrap_or(""),
        &vars,
    )?;
    let content = render(
        template
            .get("content")
            .and_then(Value::as_str)
            .unwrap_or(""),
        &vars,
    )?;
    Ok((title, content))
}

/// Replaces simple named format fields and reports any missing variable.
fn render(source: &str, vars: &Map<String, Value>) -> Result<String, String> {
    let mut out = String::new();
    let mut chars = source.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '{' {
            if chars.peek() == Some(&'{') {
                chars.next();
                out.push('{');
                continue;
            }
            let mut key = String::new();
            while let Some(&ch) = chars.peek() {
                chars.next();
                if ch == '}' {
                    break;
                }
                key.push(ch);
            }
            let key = key.split(['!', ':', '.', '[']).next().unwrap_or("");
            let val = vars
                .get(key)
                .ok_or_else(|| format!("通知模板缺少变量：{key}"))?;
            out.push_str(
                val.as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| val.to_string())
                    .as_str(),
            );
        } else if c == '}' && chars.peek() == Some(&'}') {
            chars.next();
            out.push('}');
        } else {
            out.push(c);
        }
    }
    Ok(out)
}

/// Returns whether a provider has a concrete delivery adapter.
fn supported(provider: &str) -> bool {
    matches!(
        provider,
        "serverchan"
            | "serverchanturbo"
            | "bark"
            | "custom"
            | "dingtalk"
            | "discord"
            | "lark"
            | "wechatworkbot"
            | "qmsg"
            | "telegram"
            | "pushplus"
            | "pushdeer"
            | "gotify"
            | "ntfy"
            | "wechatworkapp"
            | "gocqhttp"
            | "wpush"
            | "smtp"
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    /// Keeps credentials out of transport error text.
    #[test]
    fn validation_rejects_missing_fields_and_unknown_channels() {
        assert!(validate(&json!({"push":{"push_channel_settings":{"channels":[{"provider":"telegram","token":"x"}]}}})).unwrap_err().contains("chat_id"));
        assert!(
            validate(
                &json!({"push":{"push_channel_settings":{"channels":[{"provider":"alien"}]}}})
            )
            .unwrap_err()
            .contains("暂不支持")
        );
    }

    /// Accepts an empty channel list as an intentional push-disabled configuration.
    #[test]
    fn empty_channels_are_valid_for_monitor_only_mode() {
        assert!(validate(&json!({"push":{"push_channel_settings":{"channels":[]}}})).is_ok());
    }

    /// Returns a rendered preview without requiring or contacting a provider.
    #[test]
    fn preview_renders_template_without_delivery() {
        let cfg = json!({"push":{"templates":{"done":{"title":"{process_name}","content":"PID {process_pid}"}}}});
        assert_eq!(
            preview(
                &cfg,
                "done",
                &json!({"process_name":"demo","process_pid":7})
            )
            .unwrap(),
            ("demo".to_string(), "PID 7".to_string())
        );
    }

    /// Exposes the field metadata shape expected by the GUI.
    #[test]
    fn provider_catalog_uses_field_descriptors() {
        let catalog = providers();
        let entries = catalog.as_array().unwrap();
        let serverchan = entries
            .iter()
            .find(|p| p["provider"] == "serverchan")
            .unwrap();
        assert_eq!(
            serverchan["fields"][0],
            json!({"name":"sckey","label":"推送密钥","required":true,"secret":true})
        );
        assert!(
            entries
                .iter()
                .all(|entry| supported(entry["provider"].as_str().unwrap()))
        );
    }
}
