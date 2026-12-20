//! Rust notification rendering, provider metadata, and delivery.

pub mod bridge;
mod embedded;
pub mod serverchan;

use base64::Engine;
use native_tls::TlsConnector;
use reqwest::blocking::Client;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::TcpStream,
    time::Duration,
};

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
            "serverchan" | "serverchanturbo" => {
                serverchan::resolve_url(serverchan::sendkey(channel))?;
                serverchan::params("", "", channel)?;
                &[]
            }
            "bark" => &[],
            "custom" => &["url"],
            "dingtalk" => &[],
            "discord" | "lark" => &["webhook"],
            "wechatworkbot" => &["key"],
            "qmsg" => &["key"],
            "telegram" => &["token"],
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
        if provider == "dingtalk" && dingtalk_address(channel).is_empty() {
            return Err("dingtalk 缺少必填参数 webhook".into());
        }
        if provider == "telegram"
            && !["chat_id", "userid"].iter().any(|key| {
                channel
                    .get(*key)
                    .is_some_and(|id| nonempty(id) || id.is_i64() || id.is_u64())
            })
        {
            return Err("telegram 缺少必填参数 chat_id".into());
        }
        for name in required {
            if !channel
                .get(*name)
                .is_some_and(|v| nonempty(v) || (*name == "agentid" && v.is_number()))
            {
                return Err(format!("{provider} 缺少必填参数 {name}"));
            }
        }
    }
    Ok(())
}

/// Renders event templates, enriches host and time variables, then sends each configured channel.
pub fn send(config: &Value, event: &str, variables: &Value) -> Result<(), String> {
    let push = &config["push"];
    let template = push
        .get("templates")
        .and_then(|v| v.get(event))
        .ok_or_else(|| format!("未配置通知模板：{event}"))?;
    if template.get("enable").and_then(Value::as_bool) == Some(false) {
        return Ok(());
    }
    let channels = push
        .pointer("/push_channel_settings/channels")
        .and_then(Value::as_array)
        .ok_or("推送通道必须是数组")?;
    if channels.is_empty() {
        return Ok(());
    }
    validate(config)?;
    let (title, content) = preview(config, event, variables)?;
    let retry = push.get("retry").unwrap_or(&Value::Null);
    let count = retry
        .get("max_count")
        .and_then(Value::as_u64)
        .unwrap_or(3)
        .max(1);
    let interval = retry
        .get("interval")
        .and_then(Value::as_str)
        .and_then(parse_duration)
        .unwrap_or(Duration::from_secs(3));
    let mut failures = Vec::new();
    for channel in channels {
        let provider = channel["provider"].as_str().unwrap_or("unknown");
        let mut last = Err("发送失败".to_string());
        for attempt in 0..count {
            last = deliver(provider, channel, &title, &content);
            if last.is_ok() {
                break;
            }
            if attempt + 1 < count {
                std::thread::sleep(interval);
            }
        }
        if let Err(reason) = last {
            failures.push(format!("{provider}：{reason}"));
        }
    }
    if failures.is_empty() {
        Ok(())
    } else {
        Err(failures.join("；"))
    }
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
    let mut screenshots = vec!["screenshot".to_owned()];
    if let Some(targets) = config
        .pointer("/push/screenshot/targets")
        .and_then(Value::as_array)
    {
        for (i, target) in targets.iter().enumerate() {
            screenshots.push(
                target["out"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned)
                    .unwrap_or_else(|| format!("screenshot_{}", i + 1)),
            );
        }
    }
    let mut lookup = |name: &str, conversion, specification: &str| {
        let screenshot = screenshots.iter().any(|key| key == name)
            || name.strip_prefix("screenshot_").is_some_and(|number| {
                !number.is_empty() && number.bytes().all(|b| b.is_ascii_digit())
            });
        if screenshot && template["capture_screenshot"] == false {
            return Ok(String::new());
        }
        if let Some(v) = vars.get(name) {
            return format_template_value(v, conversion, specification);
        }
        if screenshot {
            return format_template_value(
                &json!("截图失败：未配置该截图目标"),
                conversion,
                specification,
            );
        }
        Err(format!("通知模板缺少变量：{name}"))
    };
    Ok((
        expand(template["title"].as_str().unwrap_or(""), &mut lookup)?,
        expand(template["content"].as_str().unwrap_or(""), &mut lookup)?,
    ))
}

/// 仅列出参与插值的变量，不把转义后的字面文本当作截图指令。
pub fn references(template: &Value) -> Result<Vec<String>, String> {
    let mut names = Vec::new();
    for field in ["title", "content"] {
        let mut lookup = |name: &str, _: Option<char>, _: &str| {
            names.push(name.to_owned());
            Ok(String::new())
        };
        expand(template[field].as_str().unwrap_or(""), &mut lookup)?;
    }
    Ok(names)
}

type TemplateLookup<'a> = dyn FnMut(&str, Option<char>, &str) -> Result<String, String> + 'a;

/// 预览、发送和截图触发均使用同一个严格的命名占位符解析器。
fn expand(source: &str, lookup: &mut TemplateLookup<'_>) -> Result<String, String> {
    let mut out = String::new();
    let mut chars = source.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '{' | '}' if chars.peek() == Some(&c) => {
                chars.next();
                out.push(c);
            }
            '{' => {
                let mut name = String::new();
                while let Some(&ch) = chars.peek() {
                    if ch == '!' || ch == ':' || ch == '}' {
                        break;
                    }
                    if ch == '_' || ch.is_ascii_alphanumeric() {
                        name.push(ch);
                        chars.next();
                    } else {
                        return Err("通知模板中的变量或花括号无效".into());
                    }
                }
                if name.is_empty() {
                    return Err("通知模板中的变量或花括号无效".into());
                }
                let mut conversion = None;
                if chars.peek() == Some(&'!') {
                    chars.next();
                    conversion = chars.next();
                    if !matches!(conversion, Some('s' | 'r' | 'a')) {
                        return Err("通知模板转换符无效".into());
                    }
                }
                let mut specification = String::new();
                if chars.peek() == Some(&':') {
                    chars.next();
                    let mut depth = 0usize;
                    loop {
                        match chars.next() {
                            Some('{') => {
                                depth += 1;
                                specification.push('{');
                            }
                            Some('}') if depth > 0 => {
                                depth -= 1;
                                specification.push('}');
                            }
                            Some('}') => break,
                            Some(ch) => specification.push(ch),
                            None => return Err("通知模板中的花括号未配对".into()),
                        }
                    }
                } else if chars.next() != Some('}') {
                    return Err("通知模板中的花括号未配对".into());
                }
                let specification = expand(&specification, lookup)?;
                out.push_str(&lookup(&name, conversion, &specification)?);
            }
            '}' => return Err("通知模板中的花括号未配对".into()),
            _ => out.push(c),
        }
    }
    Ok(out)
}

/// Applies the common Python format conversions and width rules used by templates.
fn format_template_value(
    value: &Value,
    conversion: Option<char>,
    specification: &str,
) -> Result<String, String> {
    let mut rendered = match (conversion, value) {
        (Some('r'), Value::String(text)) => format!(
            "'{}'",
            text.replace('\\', "\\\\")
                .replace('\'', "\\'")
                .replace('\n', "\\n")
        ),
        (Some('a'), Value::String(text)) => text
            .chars()
            .map(|ch| {
                if ch.is_ascii() {
                    ch.to_string()
                } else {
                    format!("\\u{{{:x}}}", ch as u32)
                }
            })
            .collect(),
        (_, _) => value_string(value),
    };
    if specification.is_empty() {
        return Ok(rendered);
    }
    let mut chars = specification.chars();
    let (fill, align, rest) = match (chars.next(), chars.next()) {
        (Some(fill), Some(align @ ('<' | '>' | '^'))) => (fill, align, chars.as_str()),
        (Some(align @ ('<' | '>' | '^')), _) => (' ', align, &specification[1..]),
        _ => (' ', '>', specification),
    };
    if rest.contains('{') || rest.contains('}') {
        return Err("通知模板格式无效".into());
    }
    let mut width_text = rest.trim_start_matches('0');
    let zero_pad = rest.starts_with('0');
    let format_type = width_text
        .chars()
        .last()
        .filter(|ch| ch.is_ascii_alphabetic());
    if let Some(kind) = format_type {
        width_text = &width_text[..width_text.len() - kind.len_utf8()];
    }
    let width = width_text.parse::<usize>().unwrap_or(0);
    if let Some(kind) = format_type {
        if matches!(kind, 'd' | 'x' | 'X' | 'o' | 'b') {
            let signed = value.as_i64();
            let unsigned = value.as_u64();
            rendered = match (kind, signed, unsigned) {
                ('d', Some(n), _) => n.to_string(),
                ('d', _, Some(n)) => n.to_string(),
                ('x', Some(n), _) => format!("{:x}", n),
                ('x', _, Some(n)) => format!("{:x}", n),
                ('X', Some(n), _) => format!("{:X}", n),
                ('X', _, Some(n)) => format!("{:X}", n),
                ('o', Some(n), _) => format!("{:o}", n),
                ('o', _, Some(n)) => format!("{:o}", n),
                ('b', Some(n), _) => format!("{:b}", n),
                ('b', _, Some(n)) => format!("{:b}", n),
                _ => return Err("通知模板数字格式与变量类型不匹配".into()),
            };
        } else if kind != 's' {
            return Err("通知模板格式类型无效".into());
        }
    }
    if width <= rendered.chars().count() {
        return Ok(rendered);
    }
    let pad_count = width - rendered.chars().count();
    let padding = if zero_pad { '0' } else { fill }
        .to_string()
        .repeat(pad_count);
    match align {
        '<' => rendered.push_str(&padding),
        '^' => {
            let left = pad_count / 2;
            rendered = format!(
                "{}{}{}",
                fill.to_string().repeat(left),
                rendered,
                fill.to_string().repeat(pad_count - left)
            );
        }
        _ if zero_pad => {
            if rendered.starts_with('-') {
                rendered = format!("-{}{}", padding, &rendered[1..]);
            } else {
                rendered = format!("{padding}{rendered}");
            }
        }
        _ => rendered = format!("{padding}{rendered}"),
    }
    Ok(rendered)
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

/// 新输入框支持完整地址和令牌，旧文档仍可使用 token 字段。
fn dingtalk_address(channel: &Value) -> &str {
    channel
        .get("webhook")
        .or_else(|| channel.get("token"))
        .and_then(Value::as_str)
        .unwrap_or_default()
        .trim()
}

/// 先将令牌编码为单个查询参数，再按需追加钉钉签名。
fn dingtalk_endpoint(channel: &Value) -> Result<reqwest::Url, String> {
    let address = dingtalk_address(channel);
    let mut endpoint = if address.contains("://") {
        reqwest::Url::parse(address)
    } else {
        reqwest::Url::parse_with_params(
            "https://oapi.dingtalk.com/robot/send",
            [("access_token", address)],
        )
    }
    .map_err(|_| "钉钉地址无效".to_string())?;
    if let Some(secret) = channel["secret"].as_str().filter(|s| !s.is_empty()) {
        let timestamp = chrono::Utc::now().timestamp_millis().to_string();
        let signature = base64::engine::general_purpose::STANDARD.encode(hmac_sha256(
            secret.as_bytes(),
            format!("{timestamp}\n{secret}").as_bytes(),
        ));
        endpoint
            .query_pairs_mut()
            .append_pair("timestamp", &timestamp)
            .append_pair("sign", &signature);
    }
    Ok(endpoint)
}

/// 各 HTTP 通道使用相同的单次等待时限。
fn http_client() -> Result<Client, String> {
    Client::builder()
        .timeout(Duration::from_secs(15))
        .build()
        .map_err(|_| "HTTP 客户端初始化失败".to_string())
}

/// 网络错误对象可能包含带有密钥的请求地址，仅返回故障类别。
fn network_error(error: reqwest::Error) -> String {
    if error.is_timeout() {
        "网络请求超时，未确认是否送达"
    } else if error.is_connect() {
        "无法连接推送服务"
    } else {
        "网络请求失败"
    }
    .to_string()
}

/// Sends one HTTP request using provider-specific payload conventions.
fn deliver(provider: &str, c: &Value, title: &str, content: &str) -> Result<(), String> {
    if provider == "smtp" {
        return deliver_smtp(c, title, content);
    }
    if matches!(provider, "serverchan" | "serverchanturbo") {
        return serverchan::sc_send(serverchan::sendkey(c), title, content, c)?.check();
    }
    let client = http_client()?;
    let s = |k: &str| c.get(k).and_then(Value::as_str).unwrap_or("");
    let (url, method, body, headers) = match provider {
        "bark" => (
            format!(
                "{}/push",
                match s("base_url").trim_end_matches('/') {
                    "" => "https://api.day.app",
                    url => url,
                }
            ),
            "POST",
            json!({"device_key":if !s("token").is_empty(){s("token")}else if !s("key").is_empty(){s("key")}else{s("device_key")},"title":title,"body":content}),
            vec![],
        ),
        "custom" => {
            let data = c
                .get("data")
                .cloned()
                .unwrap_or(json!({"title":title,"content":content}));
            let method = match s("method").to_ascii_uppercase().as_str() {
                "GET" => "GET",
                "PUT" => "PUT",
                "DELETE" => "DELETE",
                _ => "POST",
            };
            (s("url").to_string(), method, data, vec![])
        }
        "dingtalk" => {
            let endpoint = dingtalk_endpoint(c)?.into();
            let payload = if c.get("markdown").and_then(Value::as_bool) == Some(true) {
                json!({"msgtype":"markdown","markdown":{"title":title,"text":content}})
            } else {
                json!({"msgtype":"text","text":{"content":format!("{title}\n\n{content}")}})
            };
            (endpoint, "POST", payload, vec![])
        }
        "discord" => (
            s("webhook").to_string(),
            "POST",
            json!({"embeds":[{"title":title,"description":content,"color":16478873}]}),
            vec![],
        ),
        "lark" => {
            let mut payload =
                json!({"msg_type":"text","content":{"text":format!("{title}\n\n{content}")}});
            if !s("sign").is_empty() {
                let timestamp = chrono::Utc::now().timestamp().to_string();
                let signature = base64::engine::general_purpose::STANDARD.encode(hmac_sha256(
                    format!("{timestamp}\n{}", s("sign")).as_bytes(),
                    b"",
                ));
                payload["timestamp"] = json!(timestamp);
                payload["sign"] = json!(signature);
            }
            (s("webhook").to_string(), "POST", payload, vec![])
        }
        "wechatworkbot" => (
            if s("key").starts_with("http://") || s("key").starts_with("https://") {
                s("key").to_string()
            } else {
                format!(
                    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={}",
                    s("key")
                )
            },
            "POST",
            json!({"msgtype":"markdown","markdown":{"content":format!("# {title}\n\n{content}")}}),
            vec![],
        ),
        "qmsg" => (
            format!(
                "https://qmsg.zendee.cn/{}/{}",
                c.get("mode").and_then(Value::as_str).unwrap_or("send"),
                s("key")
            ),
            "POST",
            json!({"msg":format!("{title}\n\n{content}"),"qq":c.get("qq")}),
            vec![],
        ),
        "gocqhttp" => {
            let endpoint = s("endpoint");
            let endpoint = if endpoint.starts_with("http://") || endpoint.starts_with("https://") {
                endpoint.to_string()
            } else {
                format!("http://{endpoint}")
            };
            let endpoint = format!(
                "{}{}",
                endpoint.trim_end_matches('/'),
                c.get("path").and_then(Value::as_str).unwrap_or("/send_msg")
            );
            let mut url =
                reqwest::Url::parse(&endpoint).map_err(|_| "go-cqhttp 地址无效".to_string())?;
            let message = format_message(title, content);
            {
                let mut pairs = url.query_pairs_mut();
                for key in [
                    "token",
                    "message_type",
                    "user_id",
                    "group_id",
                    "auto_escape",
                ] {
                    if let Some(value) = c.get(key) {
                        pairs.append_pair(
                            match key {
                                "token" => "access_token",
                                _ => key,
                            },
                            &value_string(value),
                        );
                    }
                }
                pairs.append_pair("message", &message);
            }
            (url.into(), "GET", Value::Null, vec![])
        }
        "wechatworkapp" => {
            let base = c
                .get("custom_url")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or("https://qyapi.weixin.qq.com")
                .trim_end_matches('/');
            let token_url = format!("{base}/cgi-bin/gettoken");
            let token_response = client
                .get(token_url)
                .query(&[("corpid", s("corpid")), ("corpsecret", s("corpsecret"))])
                .send()
                .map_err(|_| "企业微信认证请求失败".to_string())?;
            if !token_response.status().is_success() {
                return Err(format!("HTTP {}", token_response.status().as_u16()));
            }
            let token_json: Value = token_response
                .json()
                .map_err(|_| "企业微信认证响应无效".to_string())?;
            check_business_response("wechatworkapp", &token_json)?;
            let access_token = token_json
                .get("access_token")
                .and_then(Value::as_str)
                .ok_or("企业微信认证响应缺少访问令牌")?;
            let message = if c
                .get("media_id")
                .and_then(Value::as_str)
                .is_some_and(|v| !v.is_empty())
            {
                json!({"touser":c.get("touser").and_then(Value::as_str).unwrap_or("@all"),"msgtype":"mpnews","agentid":c["agentid"],"mpnews":{"articles":[{"title":title,"thumb_media_id":c["media_id"],"content_source_url":"","content":content.replace('\n',"<br/>"),"digest":content}]},"safe":0})
            } else {
                let msgtype = if c.get("markdown").and_then(Value::as_bool) == Some(true) {
                    "markdown"
                } else {
                    "text"
                };
                json!({"touser":c.get("touser").and_then(Value::as_str).unwrap_or("@all"),"msgtype":msgtype,"agentid":c["agentid"],msgtype:{"content":format_message(title,content)}})
            };
            (
                format!("{base}/cgi-bin/message/send?access_token={access_token}"),
                "POST",
                message,
                vec![],
            )
        }
        "wpush" => (
            "https://api.wpush.cn/api/v1/send".into(),
            "POST",
            json!({"apikey":s("apikey"),"title":if title.is_empty(){content}else{title},"content":content,"channel":c.get("channel").and_then(Value::as_str).unwrap_or("wechat"),"topic_code":c.get("topic_code")}),
            vec![],
        ),
        "telegram" => (
            format!(
                "{}/bot{}/sendMessage",
                c.get("api_url")
                    .and_then(Value::as_str)
                    .filter(|v| !v.is_empty())
                    .unwrap_or("https://api.telegram.org")
                    .trim_end_matches('/'),
                s("token")
            ),
            "POST",
            json!({"chat_id":c.get("chat_id").filter(|v| !v.is_null()).unwrap_or(&c["userid"]),"text":format!("{title}\n\n{content}"),"disable_web_page_preview":true}),
            vec![],
        ),
        "pushplus" => (
            "https://www.pushplus.plus/send".into(),
            "POST",
            json!({"token":s("token"),"title":title,"content":content}),
            vec![],
        ),
        "pushdeer" => (
            format!(
                "{}/message/push",
                if s("base_url").is_empty() {
                    "https://api2.pushdeer.com"
                } else {
                    s("base_url")
                }
            ),
            "POST",
            json!({"pushkey":s("pushkey"),"text":title,"desp":content,"type":"markdown"}),
            vec![],
        ),
        "gotify" => (
            format!(
                "{}/message?token={}",
                s("url").trim_end_matches('/'),
                s("token")
            ),
            "POST",
            json!({"title":title,"message":content,"priority":c.get("priority").and_then(Value::as_i64).unwrap_or(5)}),
            vec![],
        ),
        "ntfy" => (
            format!(
                "{}/{}",
                c.get("url")
                    .and_then(Value::as_str)
                    .unwrap_or("https://ntfy.sh")
                    .trim_end_matches('/'),
                s("topic")
            ),
            "POST",
            json!(content),
            vec![("Title", title.to_string())],
        ),
        _ => return Err(format!("暂不支持推送通道：{provider}")),
    };
    let mut req = match method {
        "GET" => client.get(url),
        "PUT" => client.put(url),
        "DELETE" => client.delete(url),
        _ => client.post(url),
    };
    for (k, v) in headers {
        req = req.header(k, v);
    }
    let response = if method == "GET" {
        req.send()
    } else if body.is_string() {
        req.body(body.as_str().unwrap_or("").to_owned()).send()
    } else {
        req.json(&body).send()
    }
    .map_err(network_error)?;
    if !response.status().is_success() {
        return Err(format!("HTTP {}", response.status().as_u16()));
    }
    let text = response.text().unwrap_or_default();
    if let Ok(v) = serde_json::from_str::<Value>(&text) {
        check_business_response(provider, &v)?;
    } else if provider == "dingtalk" {
        return Err("服务端未返回有效发送结果".into());
    }
    Ok(())
}

/// 只提取数字回执，不将服务端正文、请求地址或凭据带入诊断。
fn check_receipt(service: &str, code: &Value) -> Result<(), String> {
    match code.as_i64().or_else(|| code.as_str()?.parse::<i64>().ok()) {
        Some(0) => Ok(()),
        Some(number) => Err(format!("{service}返回错误码 {number}")),
        None => Err(format!("{service}未返回有效回执")),
    }
}

/// Rejects provider business errors without returning response bodies or credentials.
fn check_business_response(provider: &str, value: &Value) -> Result<(), String> {
    if matches!(provider, "serverchan" | "serverchanturbo") {
        check_receipt("Server酱", &value["code"])?;
        if let Some(errno) = value.pointer("/data/errno") {
            check_receipt("Server酱", errno)?;
        }
    }
    if provider == "dingtalk" {
        check_receipt("钉钉", &value["errcode"])?;
    }
    if provider == "wpush" {
        if value.get("code").and_then(Value::as_i64) != Some(0) {
            return Err("服务端拒绝请求".into());
        }
        return Ok(());
    }
    if value
        .get("errcode")
        .and_then(Value::as_i64)
        .is_some_and(|code| code != 0)
        || value
            .get("code")
            .and_then(Value::as_i64)
            .is_some_and(|code| code != 0 && code != 200)
        || value
            .get("retcode")
            .and_then(Value::as_i64)
            .is_some_and(|code| code != 0)
        || value.get("success") == Some(&Value::Bool(false))
        || value
            .get("status")
            .and_then(Value::as_str)
            .is_some_and(|status| status.eq_ignore_ascii_case("failed"))
    {
        return Err("服务端拒绝请求".into());
    }
    Ok(())
}

/// Computes HMAC-SHA256 for signed webhook payloads.
fn hmac_sha256(key: &[u8], message: &[u8]) -> [u8; 32] {
    let mut normalized = [0u8; 64];
    if key.len() > 64 {
        normalized[..32].copy_from_slice(&Sha256::digest(key));
    } else {
        normalized[..key.len()].copy_from_slice(key);
    }
    let mut inner = Vec::with_capacity(64 + message.len());
    let mut outer = Vec::with_capacity(96);
    for byte in normalized {
        inner.push(byte ^ 0x36);
        outer.push(byte ^ 0x5c);
    }
    inner.extend_from_slice(message);
    outer.extend_from_slice(&Sha256::digest(inner));
    Sha256::digest(outer).into()
}

/// Joins title and message using OnePush's standard message convention.
fn format_message(title: &str, content: &str) -> String {
    match (title.is_empty(), content.is_empty()) {
        (false, false) => format!("{title}\n\n{content}"),
        (false, true) => title.to_string(),
        _ => content.to_string(),
    }
}

/// Converts a JSON scalar into the query-string representation used by go-cqhttp.
fn value_string(value: &Value) -> String {
    value
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| value.to_string())
}

/// Sends a message over SMTP with optional implicit TLS or STARTTLS.
fn deliver_smtp(config: &Value, title: &str, content: &str) -> Result<(), String> {
    let host = config["host"].as_str().unwrap_or("");
    let user = config["user"].as_str().unwrap_or("");
    let password = config["password"].as_str().unwrap_or("");
    let port = config["port"]
        .as_u64()
        .unwrap_or_else(|| if config["ssl"] == true { 465 } else { 25 }) as u16;
    let ssl = config
        .get("ssl")
        .and_then(Value::as_bool)
        .unwrap_or(port == 465);
    let starttls = config
        .get("starttls")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let sender = config
        .get("From")
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .unwrap_or(user);
    let recipients = config
        .get("To")
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .unwrap_or(user);
    let recipient_list = recipients
        .split([',', ';'])
        .map(str::trim)
        .filter(|v| !v.is_empty())
        .collect::<Vec<_>>();
    let message = config.get("msg").and_then(Value::as_str).map(str::to_owned).unwrap_or_else(|| {
        format!("From: {}\r\nTo: {}\r\nSubject: {}\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{}\r\n",
            safe_header(sender), safe_header(recipients), safe_header(config.get("subject").and_then(Value::as_str).unwrap_or(title)), content.replace('\n', "\r\n"))
    });
    let tcp = TcpStream::connect((host, port)).map_err(|_| "SMTP 连接失败".to_string())?;
    tcp.set_read_timeout(Some(Duration::from_secs(15)))
        .map_err(|_| "SMTP 连接失败".to_string())?;
    tcp.set_write_timeout(Some(Duration::from_secs(15)))
        .map_err(|_| "SMTP 连接失败".to_string())?;
    let connector = TlsConnector::new().map_err(|_| "SMTP TLS 初始化失败".to_string())?;
    if ssl {
        let tls = connector
            .connect(host, tcp)
            .map_err(|_| "SMTP TLS 握手失败".to_string())?;
        smtp_session(
            &mut BufReader::new(tls),
            user,
            password,
            sender,
            &recipient_list,
            &message,
            false,
        )
    } else if starttls {
        let mut plain = BufReader::new(tcp);
        smtp_expect(&mut plain, &[220])?;
        smtp_command(&mut plain, &format!("EHLO {}", hostname()), &[250])?;
        smtp_command(&mut plain, "STARTTLS", &[220])?;
        let tcp = plain.into_inner();
        let tls = connector
            .connect(host, tcp)
            .map_err(|_| "SMTP TLS 握手失败".to_string())?;
        smtp_session(
            &mut BufReader::new(tls),
            user,
            password,
            sender,
            &recipient_list,
            &message,
            true,
        )
    } else {
        smtp_session(
            &mut BufReader::new(tcp),
            user,
            password,
            sender,
            &recipient_list,
            &message,
            false,
        )
    }
}

/// Implements authenticated SMTP commands over either a plain or TLS stream.
fn smtp_session<S: Read + Write>(
    stream: &mut BufReader<S>,
    user: &str,
    password: &str,
    sender: &str,
    recipients: &[&str],
    message: &str,
    greeting_consumed: bool,
) -> Result<(), String> {
    if !greeting_consumed {
        smtp_expect(stream, &[220])?;
    }
    smtp_command(stream, &format!("EHLO {}", hostname()), &[250])?;
    smtp_command(stream, "AUTH LOGIN", &[334])?;
    let engine = base64::engine::general_purpose::STANDARD;
    smtp_command(stream, &engine.encode(user), &[334])?;
    smtp_command(stream, &engine.encode(password), &[235])?;
    smtp_command(
        stream,
        &format!("MAIL FROM:<{}>", safe_header(sender)),
        &[250],
    )?;
    let mut accepted = false;
    for recipient in recipients {
        if smtp_command(
            stream,
            &format!("RCPT TO:<{}>", safe_header(recipient)),
            &[250, 251],
        )
        .is_ok()
        {
            accepted = true;
        }
    }
    if !accepted {
        return Err("SMTP 收件人均被拒绝".into());
    }
    smtp_command(stream, "DATA", &[354])?;
    let escaped = message
        .replace("\r\n", "\n")
        .replace("\n.", "\n..")
        .replace('\n', "\r\n");
    let data = format!("{}\r\n.\r\n", escaped.trim_end_matches(['\r', '\n']));
    stream
        .get_mut()
        .write_all(data.as_bytes())
        .map_err(|_| "SMTP 发送失败".to_string())?;
    stream
        .get_mut()
        .flush()
        .map_err(|_| "SMTP 发送失败".to_string())?;
    smtp_expect(stream, &[250])?;
    let _ = smtp_command(stream, "QUIT", &[221]);
    Ok(())
}

/// Writes one SMTP command and checks the server's numeric response code.
fn smtp_command<S: Read + Write>(
    stream: &mut BufReader<S>,
    command: &str,
    expected: &[u16],
) -> Result<(), String> {
    stream
        .get_mut()
        .write_all(format!("{command}\r\n").as_bytes())
        .map_err(|_| "SMTP 发送失败".to_string())?;
    stream
        .get_mut()
        .flush()
        .map_err(|_| "SMTP 发送失败".to_string())?;
    smtp_expect(stream, expected)
}

/// Reads a complete SMTP response and validates its code without exposing server text.
fn smtp_expect<S: Read>(stream: &mut BufReader<S>, expected: &[u16]) -> Result<(), String> {
    let mut line = String::new();
    let code = loop {
        line.clear();
        if stream
            .read_line(&mut line)
            .map_err(|_| "SMTP 响应读取失败".to_string())?
            == 0
        {
            return Err("SMTP 响应中断".into());
        }
        let code = line
            .get(..3)
            .and_then(|v| v.parse::<u16>().ok())
            .unwrap_or(0);
        if line.as_bytes().get(3) != Some(&b'-') {
            break code;
        }
    };
    if expected.contains(&code) {
        Ok(())
    } else {
        Err("SMTP 服务拒绝请求".into())
    }
}

/// Removes line breaks from values placed in SMTP headers.
fn safe_header(value: &str) -> String {
    value.replace(['\r', '\n'], " ")
}

/// Returns the current system hostname for SMTP EHLO.
fn hostname() -> String {
    std::env::var("COMPUTERNAME")
        .or_else(|_| std::env::var("HOSTNAME"))
        .unwrap_or_else(|_| "localhost".into())
}

/// Parses common duration strings into a retry delay.
fn parse_duration(s: &str) -> Option<Duration> {
    let mut input = s.trim();
    if input.is_empty() {
        return None;
    }
    let mut total = 0u64;
    while !input.is_empty() {
        let split = input.find(|c: char| !c.is_ascii_digit())?;
        let amount = input[..split].parse::<u64>().ok()?;
        input = &input[split..];
        let unit_end = input
            .find(|c: char| c.is_ascii_digit())
            .unwrap_or(input.len());
        let unit = &input[..unit_end];
        let multiplier = match unit {
            "s" | "sec" | "seconds" => 1,
            "m" | "min" | "minutes" => 60,
            "h" | "hr" | "hours" => 3600,
            "d" | "days" => 86400,
            _ => return None,
        };
        total = total.checked_add(amount.checked_mul(multiplier)?)?;
        input = &input[unit_end..];
    }
    Some(Duration::from_secs(total))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{Read, Write},
        net::TcpListener,
        thread,
    };

    /// Starts a loopback HTTP server that captures one request and returns a fixed response.
    pub(super) fn local_server(
        status: &str,
        response_body: &str,
    ) -> (String, thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let status = status.to_string();
        let response_body = response_body.to_string();
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            // 请求头和正文可能分包到达，按字节长度读完 UTF-8 正文。
            let mut reader = BufReader::new(&stream);
            let mut req = String::new();
            while !req.ends_with("\r\n\r\n") {
                assert_ne!(reader.read_line(&mut req).unwrap(), 0);
            }
            let len = req
                .lines()
                .filter_map(|line| line.split_once(':'))
                .find(|(name, _)| name.eq_ignore_ascii_case("content-length"))
                .map_or(0, |(_, value)| value.trim().parse().unwrap());
            let mut buf = vec![0; len];
            reader.read_exact(&mut buf).unwrap();
            req.push_str(&String::from_utf8_lossy(&buf));
            write!(
                stream,
                "HTTP/1.1 {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                status,
                response_body.len(),
                response_body
            )
            .unwrap();
            req
        });
        (format!("http://{addr}"), handle)
    }

    /// Starts a local HTTP server that returns a token response followed by an API response.
    fn local_two_response_server() -> (String, thread::JoinHandle<Vec<String>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let handle = thread::spawn(move || {
            let mut captured = Vec::new();
            for body in [
                r#"{"errcode":0,"access_token":"loopback-token"}"#,
                r#"{"errcode":0}"#,
            ] {
                let (mut stream, _) = listener.accept().unwrap();
                let mut buf = [0; 8192];
                let n = stream.read(&mut buf).unwrap();
                captured.push(String::from_utf8_lossy(&buf[..n]).into_owned());
                write!(
                    stream,
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                )
                .unwrap();
            }
            captured
        });
        (format!("http://{addr}"), handle)
    }

    /// Starts a minimal local SMTP server that accepts AUTH LOGIN and one message.
    fn local_smtp_server() -> (u16, thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let handle = thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream);
            let mut message = String::new();
            let mut receiving_body = false;
            reader.get_mut().write_all(b"220 local smtp\r\n").unwrap();
            loop {
                let mut line = String::new();
                assert_ne!(reader.read_line(&mut line).unwrap(), 0);
                let command = line.trim_end().to_string();
                if receiving_body && command != "." {
                    message.push_str(&line);
                    continue;
                }
                let reply = if command.starts_with("EHLO") {
                    "250-local\r\n250 AUTH LOGIN\r\n"
                } else if command == "AUTH LOGIN" {
                    "334 user\r\n"
                } else if command == base64::engine::general_purpose::STANDARD.encode("local-user")
                {
                    "334 password\r\n"
                } else if command
                    == base64::engine::general_purpose::STANDARD.encode("local-password")
                {
                    "235 authenticated\r\n"
                } else if command.starts_with("MAIL FROM:") || command.starts_with("RCPT TO:") {
                    "250 accepted\r\n"
                } else if command == "DATA" {
                    receiving_body = true;
                    "354 continue\r\n"
                } else if command == "." {
                    receiving_body = false;
                    "250 queued\r\n"
                } else if command == "QUIT" {
                    "221 bye\r\n"
                } else {
                    "250 ok\r\n"
                };
                if command != "." && command != "QUIT" && !command.starts_with("EHLO") {
                    message.push_str(&line);
                }
                reader.get_mut().write_all(reply.as_bytes()).unwrap();
                if command == "QUIT" {
                    break;
                }
            }
            message
        });
        (port, handle)
    }

    /// Confirms rendered content reaches a local custom endpoint.
    #[test]
    fn custom_provider_posts_rendered_body_to_localhost() {
        let (url, handle) = local_server("200 OK", "{}");
        let cfg = json!({"push":{"templates":{"done":{"title":"Hello {process_name}","content":"Ended"}},"push_channel_settings":{"channels":[{"provider":"custom","url":url,"method":"POST"}]},"retry":{"max_count":1}}});
        send(&cfg, "done", &json!({"process_name":"demo.exe"})).unwrap();
        let req = handle.join().unwrap();
        assert!(req.contains("Hello demo.exe"));
        assert!(req.contains("Ended"));
    }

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

    /// Telegram 群组编号可为负整数，历史字段和现行字段都需要保留类型。
    #[test]
    fn telegram_accepts_numeric_chat_ids() {
        for key in ["chat_id", "userid"] {
            let mut channel = json!({"provider":"telegram","token":"fixture"});
            channel[key] = json!(-1001234567890_i64);
            assert!(
                validate(&json!({"push":{"push_channel_settings":{"channels":[channel]}}})).is_ok()
            );
        }
    }

    /// Preserves legacy Telegram userid and api_url aliases on a local server.
    #[test]
    fn telegram_uses_legacy_userid_and_api_url_fields() {
        let (url, handle) = local_server("200 OK", "{}");
        let api_url = url;
        let cfg = json!({"push":{"templates":{"done":{"title":"Title","content":"Body"}},"push_channel_settings":{"channels":[{"provider":"telegram","token":"local-token","userid":"local-user","api_url":api_url}]},"retry":{"max_count":1}}});
        send(&cfg, "done", &json!({})).unwrap();
        let request = handle.join().unwrap();
        assert!(request.starts_with("POST /botlocal-token/sendMessage"));
        assert!(request.contains("\"chat_id\":\"local-user\""));
    }

    /// Stops before template rendering when notifications are intentionally disabled by an empty channel list.
    #[test]
    fn no_channels_skip_missing_template_variables() {
        let cfg = json!({"push":{"templates":{"done":{"title":"{missing}","content":""}},"push_channel_settings":{"channels":[]}}});
        assert!(send(&cfg, "done", &json!({})).is_ok());
    }

    /// 多字节填充符的对齐说明必须在字符边界切分。
    #[test]
    fn supports_unicode_padding() {
        assert_eq!(
            format_template_value(&json!("测"), None, "星>3").unwrap(),
            "星星测"
        );
    }

    /// Supports Python-style integer format specifications in notification templates.
    #[test]
    fn templates_support_integer_width_formatting() {
        let cfg = json!({"push":{"templates":{"done":{"title":"PID {process_pid:05d}","content":"{process_name!r}"}}}});
        let rendered = preview(
            &cfg,
            "done",
            &json!({"process_pid":42,"process_name":"demo","width":8}),
        )
        .unwrap();
        assert_eq!(rendered, ("PID 00042".to_string(), "'demo'".to_string()));
        let nested =
            json!({"push":{"templates":{"done":{"title":"{process_name:>{width}}","content":""}}}});
        assert_eq!(
            preview(&nested, "done", &json!({"process_name":"demo","width":8}))
                .unwrap()
                .0,
            "    demo"
        );
    }

    /// Parses the compound hour, minute, and second retry syntax used by Python configuration.
    #[test]
    fn parses_compound_retry_intervals() {
        assert_eq!(parse_duration("1h30m5s"), Some(Duration::from_secs(5405)));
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

    /// 禁用截图时常用占位符为空，损坏的模板和属性访问应直接报错。
    #[test]
    fn template_syntax_and_disabled_capture() {
        let mut cfg = json!({"push":{"templates":{"event":{"title":"{{screenshot}}","content":"开始{custom_shot}{screenshot_5}{screenshot}结束","capture_screenshot":false}},"screenshot":{"targets":[{"out":"custom_shot"}]}}});
        assert_eq!(
            preview(&cfg, "event", &json!({})).unwrap(),
            ("{screenshot}".to_owned(), "开始结束".to_owned())
        );
        for text in [
            "{process_name",
            "}",
            "{process_name.bad}",
            "{screenshot[0]}",
        ] {
            cfg["push"]["templates"]["event"]["content"] = json!(text);
            assert!(
                preview(
                    &cfg,
                    "event",
                    &json!({"process_name":"demo.exe","screenshot":"fake"})
                )
                .is_err()
            );
        }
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

    /// Rejects an HTTP 200 business failure without exposing the response body.
    #[test]
    fn http_business_failure_is_safe_and_not_reported_as_success() {
        let (url, handle) =
            local_server("200 OK", r#"{"errcode":400,"errmsg":"credential-secret"}"#);
        let cfg = json!({"push":{"templates":{"done":{"title":"T","content":"C"}},"push_channel_settings":{"channels":[{"provider":"custom","url":url}]},"retry":{"max_count":1}}});
        let error = send(&cfg, "done", &json!({})).unwrap_err();
        assert!(error.contains("服务端拒绝请求"));
        assert!(!error.contains("credential-secret"));
        let _request = handle.join().unwrap();
    }

    /// Delivers webhook providers to loopback servers and checks their JSON payloads.
    #[test]
    fn webhook_providers_send_to_local_http_receivers() {
        for (provider, field_name, expected) in [
            ("dingtalk", "webhook", "markdown"),
            ("discord", "webhook", "embeds"),
            ("lark", "webhook", "msg_type"),
            ("wechatworkbot", "key", "markdown"),
        ] {
            let (url, handle) = local_server("200 OK", r#"{"errcode":0}"#);
            let mut channel = serde_json::Map::new();
            channel.insert("provider".into(), json!(provider));
            channel.insert(field_name.into(), json!(url));
            channel.insert("markdown".into(), json!(true));
            let config = json!({
                "push": {
                    "templates": {"done": {"title":"Loopback", "content":"Local only"}},
                    "push_channel_settings": {"channels":[Value::Object(channel)]},
                    "retry": {"max_count":1}
                }
            });
            send(&config, "done", &json!({})).unwrap();
            let request = handle.join().unwrap();
            assert!(
                request.contains(expected),
                "{provider} payload missing {expected}"
            );
            assert!(request.contains("Local only"));
        }
    }

    /// Uses only loopback requests for go-cqhttp and the two-step WeCom API.
    #[test]
    fn gocqhttp_and_wecom_app_use_local_http_endpoints() {
        let (url, handle) = local_server("200 OK", r#"{"status":"ok","retcode":0}"#);
        let config = json!({"push":{"templates":{"done":{"title":"Title","content":"Body"}},"push_channel_settings":{"channels":[{"provider":"gocqhttp","endpoint":url,"token":"local-token","user_id":7}]},"retry":{"max_count":1}}});
        send(&config, "done", &json!({})).unwrap();
        let request = handle.join().unwrap();
        assert!(request.starts_with("GET /send_msg?"));
        assert!(request.contains("access_token=local-token"));
        assert!(request.contains("message=Title"));

        let (url, handle) = local_two_response_server();
        let config = json!({"push":{"templates":{"done":{"title":"Title","content":"Body"}},"push_channel_settings":{"channels":[{"provider":"wechatworkapp","corpid":"local-corp","corpsecret":"local-secret","agentid":12,"custom_url":url}]},"retry":{"max_count":1}}});
        send(&config, "done", &json!({})).unwrap();
        let requests = handle.join().unwrap();
        assert!(
            requests[0].contains("/cgi-bin/gettoken?corpid=local-corp&corpsecret=local-secret")
        );
        assert!(requests[1].contains("access_token=loopback-token"));
        assert!(requests[1].contains("\"agentid\":12"));
    }

    /// Sends SMTP through a local server and checks message and login handling.
    #[test]
    fn smtp_sends_authenticated_message_to_local_server() {
        let (port, handle) = local_smtp_server();
        let config = json!({"push":{"templates":{"done":{"title":"Mail title","content":"Mail body"}},"push_channel_settings":{"channels":[{"provider":"smtp","host":"127.0.0.1","port":port,"ssl":false,"user":"local-user","password":"local-password","To":"recipient@example.invalid"}]},"retry":{"max_count":1}}});
        send(&config, "done", &json!({})).unwrap();
        let message = handle.join().unwrap();
        assert!(message.contains("MAIL FROM:<local-user>"));
        assert!(message.contains("RCPT TO:<recipient@example.invalid>"));
        assert!(message.contains("Subject: Mail title"));
        assert!(message.contains("Mail body"));
    }

    /// 两种旧配置都应在联网前拒绝格式损坏的专用密钥，且错误中不包含密钥。
    #[test]
    fn serverchan_rejects_invalid_keys_before_sending() {
        for (provider, field) in [("serverchan", "sckey"), ("serverchanturbo", "sctkey")] {
            for key in [
                "  ",
                "scx-0-private",
                "scx-01-private",
                "scx-123456789012345678901-private",
                "scx-1-",
                "scx-1a-private",
                "sctptprivate",
                "sctp1private",
                "sctp１tprivate",
            ] {
                let config = json!({"push":{"push_channel_settings":{"channels":[{"provider":provider, (field):key}]}}});
                let error = validate(&config).unwrap_err();
                assert!(!error.contains("private"));
            }
        }
    }

    /// noip 只允许数字 1，配置写成其他值时应在发送前提示。
    #[test]
    fn serverchan_checks_optional_parameters_without_sending() {
        for invalid in [
            json!({"noip":2}),
            json!({"noip":true}),
            json!({"tags":["tag"]}),
            json!({"channel":{}}),
        ] {
            let mut channel = json!({"provider":"serverchan","sckey":"SCT-local"});
            channel
                .as_object_mut()
                .unwrap()
                .extend(invalid.as_object().unwrap().clone());
            let config = json!({"push":{"push_channel_settings":{"channels":[channel]}}});
            assert!(validate(&config).is_err());
        }
    }

    /// 仅将 Server 酱明确返回的成功码视为受理，同时识别嵌套错误。
    #[test]
    fn serverchan_requires_an_explicit_acknowledgement() {
        for provider in ["serverchan", "serverchanturbo"] {
            for bad in [
                json!({}),
                json!({"code":200}),
                json!({"code":0,"data":{"errno":12}}),
            ] {
                assert!(check_business_response(provider, &bad).is_err());
            }
            let ok = json!({"code":0,"message":"","data":{"errno":0,"pushid":"test"}});
            assert!(check_business_response(provider, &ok).is_ok());
            assert!(
                check_business_response(provider, &json!({"code":"0","data":{"errno":"0"}}))
                    .is_ok()
            );
            let error = check_business_response(
                provider,
                &json!({"code":0,"data":{"errno":12,"error":"private-body"}}),
            )
            .unwrap_err();
            assert!(error.contains("12"));
            assert!(!error.contains("private-body"));
        }
    }

    /// 图形界面的令牌与旧配置应使用同一机器人地址，并保留完整地址中的查询参数。
    #[test]
    fn dingtalk_accepts_a_token_or_complete_webhook() {
        let token = "test+key&value";
        let gui = dingtalk_endpoint(&json!({"webhook":token})).unwrap();
        let legacy = dingtalk_endpoint(&json!({"token":token})).unwrap();
        assert_eq!(gui, legacy);
        assert_eq!(gui.host_str(), Some("oapi.dingtalk.com"));
        assert_eq!(gui.path(), "/robot/send");
        assert_eq!(gui.query_pairs().count(), 1);
        assert_eq!(gui.query_pairs().next().unwrap().1, token);
        let url = "https://example.invalid/robot/send?access_token=test";
        let signed =
            dingtalk_endpoint(&json!({"webhook":url,"secret":"test-signing-key"})).unwrap();
        assert!(signed.as_str().starts_with(url));
        assert!(signed.query_pairs().any(|(k, _)| k == "sign"));
        assert!(signed.query_pairs().any(|(k, _)| k == "timestamp"));
    }

    /// 只有钉钉明确确认接收时才显示发送成功。
    #[test]
    fn dingtalk_requires_an_explicit_acknowledgement() {
        for body in ["{}", "not-json", r#"{"errcode":400}"#] {
            let (url, handle) = local_server("200 OK", body);
            let result = deliver("dingtalk", &json!({"webhook":url}), "test", "body");
            handle.join().unwrap();
            assert!(result.is_err());
        }
    }

    /// Includes signatures whenever signed webhook fields are configured.
    #[test]
    fn dingtalk_and_lark_signatures_are_sent_to_loopback() {
        let (url, handle) = local_server("200 OK", r#"{"errcode":0}"#);
        let config = json!({"push":{"templates":{"done":{"title":"Title","content":"Body"}},"push_channel_settings":{"channels":[{"provider":"dingtalk","webhook":url,"secret":"local-secret"}]},"retry":{"max_count":1}}});
        send(&config, "done", &json!({})).unwrap();
        let request = handle.join().unwrap();
        assert!(request.contains("timestamp="));
        assert!(request.contains("sign="));

        let (url, handle) = local_server("200 OK", r#"{"code":0}"#);
        let config = json!({"push":{"templates":{"done":{"title":"Title","content":"Body"}},"push_channel_settings":{"channels":[{"provider":"lark","webhook":url,"sign":"local-secret"}]},"retry":{"max_count":1}}});
        send(&config, "done", &json!({})).unwrap();
        let request = handle.join().unwrap();
        assert!(request.contains("\"timestamp\""));
        assert!(request.contains("\"sign\""));
    }
}
