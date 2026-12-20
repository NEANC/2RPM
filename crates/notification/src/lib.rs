//! 通知模块的 Rust 入口，所有通道行为由进程内 Python 实现。
pub mod bridge;
mod embedded;

pub use bridge::{preview, providers, references, validate};
use serde_json::Value;

/// 兼容没有受控截图的发送入口。
pub fn send(config: &Value, event: &str, variables: &Value) -> Result<(), String> {
    bridge::send(config, event, variables, &serde_json::json!({}))
}

#[cfg(test)]
#[path = "../../../tools/http_fixture.rs"]
mod http_fixture;

#[cfg(test)]
mod tests {
    use super::*;
    use base64::Engine;
    use serde_json::{Value, json};
    use std::{
        io::{BufRead, BufReader, Write},
        net::TcpListener,
        thread,
    };

    /// Starts a loopback HTTP server that captures one request and returns a fixed response.
    fn local_server(status: &str, response_body: &str) -> (String, thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let status = status.to_string();
        let response_body = response_body.to_string();
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let req = http_fixture::read_request(&stream);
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
                captured.push(http_fixture::read_request(&stream));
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
                let verb = command.to_ascii_uppercase();
                if receiving_body && verb != "." {
                    message.push_str(&line);
                    continue;
                }
                let reply = if verb.starts_with("EHLO") {
                    "250-local\r\n250 AUTH LOGIN\r\n"
                } else if command
                    == format!(
                        "AUTH LOGIN {}",
                        base64::engine::general_purpose::STANDARD.encode("local-user")
                    )
                {
                    "334 UGFzc3dvcmQ6\r\n"
                } else if command
                    == base64::engine::general_purpose::STANDARD.encode("local-password")
                {
                    "235 authenticated\r\n"
                } else if verb.starts_with("MAIL FROM:") || verb.starts_with("RCPT TO:") {
                    "250 accepted\r\n"
                } else if verb == "DATA" {
                    receiving_body = true;
                    "354 continue\r\n"
                } else if verb == "." {
                    receiving_body = false;
                    "250 queued\r\n"
                } else if verb == "QUIT" {
                    "221 bye\r\n"
                } else {
                    "250 ok\r\n"
                };
                if verb != "." && verb != "QUIT" && !verb.starts_with("EHLO") {
                    message.push_str(&line);
                }
                reader.get_mut().write_all(reply.as_bytes()).unwrap();
                if verb == "QUIT" {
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
        let data: Value = serde_json::from_str(request.split_once("\r\n\r\n").unwrap().1).unwrap();
        assert_eq!(data["chat_id"], "local-user");
        assert!(data.get("token").is_none());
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
            preview(
                &json!({"push":{"templates":{"done":{"title":"{name:星>3}"}}}}),
                "done",
                &json!({"name":"测"})
            )
            .unwrap()
            .0,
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
                .all(|entry| entry["provider"].is_string() && entry["fields"].is_array())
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
        let data: Value =
            serde_json::from_str(requests[1].split_once("\r\n\r\n").unwrap().1).unwrap();
        assert_eq!(data["agentid"], 12);
    }

    /// Sends SMTP through a local server and checks message and login handling.
    #[test]
    fn smtp_sends_authenticated_message_to_local_server() {
        let (port, handle) = local_smtp_server();
        let config = json!({"push":{"templates":{"done":{"title":"Mail title","content":"Mail body"}},"push_channel_settings":{"channels":[{"provider":"smtp","host":"127.0.0.1","port":port,"ssl":false,"user":"local-user","password":"local-password","To":"recipient@example.invalid"}]},"retry":{"max_count":1}}});
        send(&config, "done", &json!({})).unwrap();
        let message = handle.join().unwrap();
        assert!(
            message
                .to_ascii_lowercase()
                .contains("mail from:<local-user>")
        );
        assert!(
            message
                .to_ascii_lowercase()
                .contains("rcpt to:<recipient@example.invalid>")
        );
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

    /// 只有钉钉明确确认接收时才显示发送成功。
    #[test]
    fn dingtalk_requires_an_explicit_acknowledgement() {
        for body in ["{}", "not-json", r#"{"errcode":400}"#] {
            let (url, handle) = local_server("200 OK", body);
            let result =
                bridge::send_test(&json!([{"provider":"dingtalk","webhook":url}])).unwrap();
            handle.join().unwrap();
            assert_eq!(result["status"], "failure");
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
