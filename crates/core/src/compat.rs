//! 只在内存中归一化历史配置格式。

use serde_json::{Map, Value, json};

/// 在运行时副本中归一化旧通道格式和可恢复的数值文本。
pub(super) fn normalize_effective(config: &mut Value) {
    if let Some(raw) = config.pointer_mut("/push/push_channel_settings/channels")
        && let Some(channels) = parse_channels(raw)
    {
        *raw = Value::Array(channels);
    }
    normalize_numeric_values(config);
}

/// 解析通道值，无法安全转换时保留原值。
fn parse_channels(raw: &Value) -> Option<Vec<Value>> {
    if raw.is_null() {
        return Some(Vec::new());
    }
    if let Some(text) = raw.as_str() {
        let text = strip_quotes(text);
        let mut channels = Vec::new();
        for fragment in text.split(';').map(str::trim).filter(|s| !s.is_empty()) {
            if fragment.starts_with('{')
                && fragment.ends_with('}')
                && let Some(channel) = channel_from_flow_map(&fragment[1..fragment.len() - 1])
            {
                channels.push(channel);
                continue;
            }
            let value = oneyaml::from_str::<Value>(fragment).unwrap_or_else(|_| json!(fragment));
            if value.is_array() {
                channels.extend(parse_channels(&value)?);
            } else {
                channels.push(channel_from_value(&value)?);
            }
        }
        return Some(channels);
    }
    if let Some(list) = raw.as_array() {
        if list.iter().all(Value::is_object) {
            return list.iter().map(channel_from_value).collect();
        }
        // 旧版单通道可混用位置参数和具名参数，但不能吞掉独立的通道行。
        if list.iter().any(|item| match item {
            Value::Object(map) => {
                map.is_empty()
                    || map
                        .keys()
                        .any(|k| k.eq_ignore_ascii_case("provider") || known_provider(k))
            }
            Value::Null | Value::Array(_) => true,
            _ => false,
        }) {
            return None;
        }
    }
    channel_from_value(raw).map(|channel| vec![channel])
}

/// 在映射键排序前按原始顺序解析流式映射条目。
fn channel_from_flow_map(body: &str) -> Option<Value> {
    let mut items = Vec::new();
    for part in body
        .split(',')
        .map(str::trim)
        .filter(|part| !part.is_empty())
    {
        if let Some((key, value)) = part.split_once(':') {
            let key = oneyaml::from_str::<Value>(key.trim()).ok()?;
            let value = oneyaml::from_str::<Value>(value.trim()).ok()?;
            items.push((string_value(&key), value));
        } else {
            let key = oneyaml::from_str::<Value>(part).ok()?;
            items.push((string_value(&key), Value::Null));
        }
    }
    channel_from_items(items)
}

/// 将映射、位置参数序列或通道名标量转换为标准通道。
fn channel_from_value(raw: &Value) -> Option<Value> {
    let items: Vec<(String, Value)> = match raw {
        Value::Object(map) => map.iter().map(|(k, v)| (k.clone(), v.clone())).collect(),
        Value::Array(list) => list
            .iter()
            .flat_map(|item| match item {
                Value::Object(map) => map
                    .iter()
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect::<Vec<_>>(),
                _ => vec![(string_value(item), Value::Null)],
            })
            .collect(),
        Value::String(provider) if !provider.trim().is_empty() => {
            return Some(json!({"provider": provider.trim().to_lowercase()}));
        }
        _ => return None,
    };
    channel_from_items(items)
}

/// 定位通道名并映射位置参数，具名字段保留原键供编辑器写回。
fn channel_from_items(items: Vec<(String, Value)>) -> Option<Value> {
    if items.is_empty() {
        return None;
    }
    let provider_index = items
        .iter()
        .position(|(key, _)| key.eq_ignore_ascii_case("provider"));
    let provider_position = provider_index.or_else(|| {
        items
            .iter()
            .position(|(key, value)| known_provider(key) || known_provider(&string_value(value)))
    });
    let (provider, positional, mut named) = if let Some(index) = provider_index {
        let provider = string_value(&items[index].1);
        let mut positional = Vec::new();
        let mut named = Map::new();
        for (i, (key, value)) in items.iter().enumerate() {
            if i == index {
                continue;
            }
            if value.is_null() && !named_parameter(&provider, key) {
                positional.push(scalar_value(key));
            } else {
                named.insert(key.clone(), value.clone());
            }
        }
        (provider, positional, named)
    } else if let Some(index) = provider_position {
        let provider_from_value = !known_provider(&items[index].0);
        let provider = if provider_from_value {
            string_value(&items[index].1)
        } else {
            items[index].0.clone()
        };
        let mut positional = Vec::new();
        let mut named = Map::new();
        for (i, (key, value)) in items.iter().enumerate() {
            if i == index {
                if provider_from_value {
                    positional.push(scalar_value(key));
                } else if !value.is_null() {
                    positional.push(value.clone());
                }
            } else if value.is_null() {
                positional.push(scalar_value(key));
            } else {
                named.insert(key.clone(), value.clone());
            }
        }
        (provider, positional, named)
    } else {
        let (provider, first_value) = items.first()?;
        let mut positional = Vec::new();
        let mut named = Map::new();
        if !first_value.is_null() {
            positional.push(first_value.clone());
        }
        for (key, value) in items.iter().skip(1) {
            if value.is_null() {
                positional.push(scalar_value(key));
            } else {
                named.insert(key.clone(), value.clone());
            }
        }
        (provider.clone(), positional, named)
    };
    if provider.trim().is_empty() {
        return None;
    }
    let provider = provider.trim().to_lowercase();
    let fields = provider_fields(&provider);
    let mut slot = 0;
    for value in positional {
        while slot < fields.len() && named.contains_key(&fields[slot]) {
            slot += 1;
        }
        if slot == fields.len() {
            return None;
        }
        named.insert(fields[slot].clone(), value);
        slot += 1;
    }
    let mut channel = Map::new();
    channel.insert("provider".into(), Value::String(provider));
    channel.extend(named);
    Some(Value::Object(channel))
}

/// 显式写出 provider 时已知字段及别名保留空值，无头简写仍按原顺序接收位置参数。
fn named_parameter(provider: &str, key: &str) -> bool {
    let provider = provider.trim().to_lowercase();
    if provider_fields(&provider).iter().any(|name| name == key) {
        return true;
    }
    rpm_notification::bridge::providers()
        .as_array()
        .into_iter()
        .flatten()
        .find(|entry| entry["provider"] == provider)
        .is_some_and(|entry| {
            entry["fields"]
                .as_array()
                .into_iter()
                .flatten()
                .any(|field| {
                    let name = field["name"].as_str().unwrap();
                    name == key
                        || entry["aliases"][name]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .any(|alias| alias == key)
                })
        })
}

/// 返回旧位置参数对应的通道字段顺序。
fn provider_fields(provider: &str) -> Vec<String> {
    let legacy_order: &[&str] = match provider {
        "bark" => &[
            "key",
            "sound",
            "isarchive",
            "icon",
            "group",
            "url",
            "copy",
            "autocopy",
            "cipherkey",
            "ciphermethod",
        ],
        "custom" => &["url", "method", "datatype", "data"],
        "dingtalk" => &["token", "secret", "markdown"],
        "discord" => &["webhook", "username", "avatar_url", "color"],
        "gocqhttp" => &[
            "endpoint",
            "path",
            "token",
            "message_type",
            "user_id",
            "group_id",
            "auto_escape",
        ],
        "gotify" => &["url", "message", "token", "priority"],
        "lark" => &["webhook", "keyword", "sign"],
        "pushdeer" => &["pushkey", "url", "type"],
        "pushplus" => &[
            "token",
            "topic",
            "markdown",
            "channel",
            "webhook",
            "callbackUrl",
        ],
        "qmsg" => &["key", "mode", "qq"],
        "serverchan" => &["sckey"],
        "serverchanturbo" => &["sctkey", "channel", "openid"],
        "smtp" => &[
            "host", "user", "password", "port", "ssl", "starttls", "msg", "subject", "From", "To",
        ],
        "telegram" => &["token", "userid", "api_url"],
        "wechatworkapp" => &["corpid", "corpsecret", "agentid", "touser", "markdown"],
        "wechatworkbot" => &["key", "markdown"],
        _ => &[],
    };
    if !legacy_order.is_empty() {
        return legacy_order
            .iter()
            .map(|field| (*field).to_owned())
            .collect();
    }
    rpm_notification::bridge::providers()
        .as_array()
        .into_iter()
        .flatten()
        .find(|item| item["provider"].as_str() == Some(provider))
        .and_then(|item| item["fields"].as_array().cloned())
        .unwrap_or_default()
        .iter()
        .filter_map(|field| field["name"].as_str().map(str::to_owned))
        .collect()
}

/// 判断通道名是否为通知模块支持的名称。
fn known_provider(provider: &str) -> bool {
    rpm_notification::bridge::providers()
        .as_array()
        .into_iter()
        .flatten()
        .any(|item| item["provider"].as_str() == Some(provider.trim().to_lowercase().as_str()))
}

/// 移除标量文本两侧成对的引号。
fn strip_quotes(value: &str) -> &str {
    let value = value.trim();
    if value.len() >= 2 {
        let first = value.chars().next().unwrap();
        let last = value.chars().next_back().unwrap();
        if (first == '\'' && last == '\'') || (first == '"' && last == '"') {
            return value[1..value.len() - 1].trim();
        }
    }
    value
}

/// 将位置参数标量转换为文本表示。
fn string_value(value: &Value) -> String {
    match value {
        Value::String(value) => strip_quotes(value).to_owned(),
        Value::Null => String::new(),
        _ => value.to_string(),
    }
}

/// 从用作位置参数的流式映射键恢复 YAML 标量类型。
fn scalar_value(value: &str) -> Value {
    oneyaml::from_str(value).unwrap_or_else(|_| Value::String(value.to_owned()))
}

/// 归一化可安全解析的数值文本，并保留无效显式值供诊断。
fn normalize_numeric_values(config: &mut Value) {
    for (path, kind) in [
        ("/monitor/common/timeout_interval", "time"),
        ("/monitor/common/loop_interval", "time"),
        ("/monitor/common/max_wait", "time"),
        ("/monitor/common/check_interval", "time"),
        ("/monitor/common/timeout_threshold", "integer"),
        ("/monitor/watch/lookback_minutes", "lookback"),
        ("/push/retry/max_count", "integer"),
        ("/log/max_log_files", "integer"),
        ("/log/retention_days", "integer"),
    ] {
        if let Some(value) = config.pointer_mut(path)
            && let Some(normalized) = normalize_number(value, kind)
        {
            *value = normalized;
        }
    }
}

/// 解析数值表示，不静默替换无效文本。
fn normalize_number(value: &Value, kind: &str) -> Option<Value> {
    let text = match value {
        Value::String(text) => text.trim().trim_start_matches('-').trim().to_owned(),
        Value::Number(number) => {
            if kind == "integer" || kind == "lookback" {
                if let Some(number) = number.as_i64() {
                    return Some(Value::from(number.unsigned_abs()));
                }
                if let Some(number) = number.as_u64() {
                    return Some(Value::from(number));
                }
            }
            let number = number.as_f64()?;
            if !number.is_finite() {
                return None;
            }
            if kind == "integer" || kind == "lookback" {
                if number.fract() != 0.0 || number.abs() >= u64::MAX as f64 {
                    return None;
                }
                return Some(Value::from(number.abs() as u64));
            }
            number.abs().to_string()
        }
        _ => return None,
    };
    if text.is_empty() {
        return None;
    }
    if kind == "integer" || kind == "lookback" {
        let number = text.parse::<i64>().ok()?.unsigned_abs();
        return Some(Value::from(number));
    }
    let parsed = text.to_ascii_lowercase();
    parsed
        .strip_suffix(['h', 'm', 's'])
        .unwrap_or(&parsed)
        .parse::<f64>()
        .ok()?;
    Some(Value::String(parsed))
}

/// 诊断运行时解析器可能回退为默认值的无效数值。
pub(super) fn validate_numeric_values(config: &Value) -> Result<(), String> {
    for (path, kind) in [
        ("/monitor/common/timeout_interval", "time"),
        ("/monitor/common/loop_interval", "time"),
        ("/monitor/common/max_wait", "time"),
        ("/monitor/common/check_interval", "time"),
        ("/monitor/common/timeout_threshold", "integer"),
        ("/monitor/watch/lookback_minutes", "lookback"),
        ("/push/retry/max_count", "integer"),
        ("/log/max_log_files", "integer"),
        ("/log/retention_days", "integer"),
    ] {
        let Some(value) = config.pointer(path) else {
            continue;
        };
        if value.is_null() && kind == "lookback" {
            continue;
        }
        if normalize_number(value, kind).is_none() {
            return Err(format!("{path} 数值无效"));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// 未加引号的旧版内联映射也要按 YAML 原位置传参。
    #[test]
    fn yaml_positions_follow_source_order() {
        let text = "monitor: {target: demo.exe}\npush:\n  push_channel_settings:\n    channels: {telegram, zzz, aaa}\n";
        let raw = crate::config::parse(text).unwrap();
        let effective = crate::config::effective(&raw);
        assert_eq!(
            effective.pointer(crate::config::CHANNELS).unwrap(),
            &json!([{"provider":"telegram","token":"zzz","userid":"aaa"}])
        );
    }

    /// YAML 空字段不能作为实际密钥或挤占旧式参数的位置。
    #[test]
    fn named_null_is_not_a_credential() {
        for (provider, params, valid) in [
            ("serverchan", json!({"sckey": null}), false),
            ("serverchanturbo", json!({"key": null}), false),
            ("dingtalk", json!({"webhook": null}), false),
            ("serverchan", json!({"key": "SCT-demo","short":null}), true),
            ("dingtalk", json!({"webhook": "local","secret":null}), true),
        ] {
            let mut row = params;
            row["provider"] = json!(provider);
            let data = crate::config::effective(
                &json!({"push":{"push_channel_settings":{"channels":[row]}}}),
            );
            assert_eq!(data.pointer(crate::config::CHANNELS).unwrap()[0], row);
            assert_eq!(rpm_notification::bridge::validate(&data).is_ok(), valid);
        }
        assert_eq!(
            parse_channels(&json!("{provider: dingtalk, example, secret: null}")).unwrap(),
            vec![json!({"provider":"dingtalk","token":"example","secret":null})]
        );
    }

    /// 混入坏行时保留原列表并指出具体位置，不能合并或丢弃有效通道。
    #[test]
    fn rejects_malformed_channels_without_merging_rows() {
        let first = json!({"provider":"custom","url":"http://localhost/first"});
        let second = json!({"provider":"custom","url":"http://localhost/second"});
        for bad in [Value::Null, json!("bad"), json!(42), json!({}), json!([])] {
            let rows = json!([first, second, bad]);
            let data = crate::config::effective(
                &json!({"push":{"push_channel_settings":{"channels":rows}}}),
            );
            assert_eq!(data.pointer(crate::config::CHANNELS), Some(&rows));
            let error = crate::config::validate(&data, std::path::Path::new(".")).unwrap_err();
            assert!(error.contains('3'), "{error}");
        }
        for bad in [json!(42), json!({}), json!(false)] {
            let data = crate::config::effective(
                &json!({"push":{"push_channel_settings":{"channels":bad}}}),
            );
            assert!(crate::config::validate(&data, std::path::Path::new(".")).is_err());
        }
        assert_eq!(
            parse_channels(&json!([first, second])),
            Some(vec![first, second])
        );
        assert_eq!(parse_channels(&json!([])), Some(vec![]));
        assert_eq!(parse_channels(&Value::Null), Some(vec![]));
        assert!(
            parse_channels(&json!(
                "[{provider: custom, url: first}, {provider: custom, url: second}, null]"
            ))
            .is_none()
        );
        assert_eq!(
            parse_channels(&json!(["dingtalk", {"token":"demo"}])),
            Some(vec![json!({"provider":"dingtalk","token":"demo"})])
        );
        assert_eq!(
            parse_channels(&json!(["serverchan", "SCT-demo"])),
            Some(vec![json!({"provider":"serverchan","sckey":"SCT-demo"})])
        );
    }

    /// 验证旧通道格式、通道别名和位置参数类型的兼容处理。
    #[test]
    fn parses_legacy_push_channel_forms() {
        assert_eq!(
            Value::Array(parse_channels(&json!("{serverchan, SCT-key}")).unwrap()),
            json!([{"provider":"serverchan", "sckey":"SCT-key"}])
        );
        assert_eq!(
            Value::Array(
                parse_channels(&json!("{provider: dingtalk, secret: sign, webhook: hook}"))
                    .unwrap()
            ),
            json!([{"provider":"dingtalk", "secret":"sign", "webhook":"hook"}])
        );
        assert_eq!(
            Value::Array(
                parse_channels(&json!("{smtp, mailhost, user, password, 587, true}")).unwrap()
            ),
            json!([{"provider":"smtp", "host":"mailhost", "port":587, "ssl":true, "user":"user", "password":"password"}])
        );
        assert_eq!(
            Value::Array(parse_channels(&json!("{serverchan, one}; {pushdeer, two}")).unwrap()),
            json!([{"provider":"serverchan", "sckey":"one"}, {"provider":"pushdeer", "pushkey":"two"}])
        );
        assert_eq!(
            Value::Array(parse_channels(&json!("{SCT-key: serverchan}")).unwrap()),
            json!([{"provider":"serverchan", "sckey":"SCT-key"}])
        );
        assert_eq!(
            Value::Array(parse_channels(&json!("{provider: serverchan, key: SCT-key}")).unwrap()),
            json!([{"provider":"serverchan", "key":"SCT-key"}])
        );
        assert!(parse_channels(&json!("{smtp, a, b, c, d, e, f, g, h, i, j, overflow}")).is_none());
    }

    /// 四项监视时间均保留小数秒，带单位的文本仍交由监视器解析。
    #[test]
    fn preserves_fractional_monitor_intervals() {
        let data = crate::config::effective(&json!({"monitor":{"common":{
            "timeout_interval":0.45, "max_wait":-0.65, "loop_interval":"0.1", "check_interval":"-0.25s"
        }}}));
        let common = &data["monitor"]["common"];
        assert_eq!(common["timeout_interval"], "0.45");
        assert_eq!(common["max_wait"], "0.65");
        assert_eq!(common["loop_interval"], "0.1");
        assert_eq!(common["check_interval"], "0.25s");
        crate::config::validate(&data, std::path::Path::new(".")).unwrap();
    }

    /// 验证数值文本标准化并保留显式无效值以供诊断。
    #[test]
    fn standardizes_valid_numeric_text_and_preserves_invalid_values() {
        let mut config = json!({"monitor":{"common":{"timeout_interval":" -15m ","timeout_threshold":" 3 ","loop_interval":"broken"}}});
        normalize_numeric_values(&mut config);
        assert_eq!(config["monitor"]["common"]["timeout_interval"], "15m");
        assert_eq!(config["monitor"]["common"]["timeout_threshold"], 3);
        assert_eq!(config["monitor"]["common"]["loop_interval"], "broken");
        assert!(validate_numeric_values(&config).is_err());
        assert!(validate_numeric_values(&json!({"monitor":{"common":{"loop_interval":"2.5s"}},"push":{"retry":{"interval":"1s"}}})).is_ok());
        assert!(
            validate_numeric_values(&json!({"monitor":{"watch":{"lookback_minutes":true}}}))
                .is_err()
        );
    }

    /// 整数字段拒绝数值小数，同时保留有效整数和小数时间。
    #[test]
    fn integer_fields_reject_fractional_numbers() {
        assert!(normalize_number(&json!(1.5), "integer").is_none());
        assert!(normalize_number(&json!("1.5"), "integer").is_none());
        assert_eq!(normalize_number(&json!(3), "integer"), Some(json!(3)));
        assert_eq!(normalize_number(&json!(" 3 "), "integer"), Some(json!(3)));
        assert_eq!(
            normalize_number(&json!(u64::MAX), "integer"),
            Some(json!(u64::MAX))
        );
        assert_eq!(normalize_number(&json!(0.5), "time"), Some(json!("0.5")));

        let mut raw = json!({
            "monitor":{"target":"worker.exe", "common":{"timeout_threshold":3}, "watch":{"lookback_minutes":3}},
            "push":{"retry":{"max_count":3}},
            "log":{"max_log_files":3, "retention_days":3}
        });
        crate::config::validate(&crate::config::effective(&raw), std::path::Path::new("."))
            .unwrap();
        for path in [
            "/monitor/common/timeout_threshold",
            "/monitor/watch/lookback_minutes",
            "/push/retry/max_count",
            "/log/max_log_files",
            "/log/retention_days",
        ] {
            for invalid in [json!(1.5), json!("1.5")] {
                *raw.pointer_mut(path).unwrap() = invalid;
                let effective = crate::config::effective(&raw);
                assert_eq!(
                    effective.pointer(path),
                    Some(raw.pointer(path).unwrap()),
                    "{path}"
                );
                assert!(
                    crate::config::validate(&effective, std::path::Path::new("."))
                        .unwrap_err()
                        .contains(path)
                );
            }
            *raw.pointer_mut(path).unwrap() = json!(3);
        }
    }

    /// 验证只归一化运行时视图，并保留未知字段和空白草稿。
    #[test]
    fn effective_normalization_is_memory_only_and_keeps_blank_target() {
        let effective = crate::config::effective(&json!({
            "monitor":{"target":"", "common":{"loop_interval":"invalid"}},
            "push":{"push_channel_settings":{"channels":"{serverchan, key-value}"}},
            "custom_field":{"keep":true}
        }));
        assert_eq!(effective["monitor"]["target"], "");
        assert_eq!(effective["monitor"]["common"]["loop_interval"], "invalid");
        assert_eq!(
            effective["push"]["push_channel_settings"]["channels"],
            json!([{"provider":"serverchan", "sckey":"key-value"}])
        );
        assert_eq!(effective["custom_field"]["keep"], true);
    }

    /// 校验和实际发送共用同一套重试间隔格式。
    #[test]
    fn retry_interval_matches_notification_parser() {
        for (value, valid) in [
            (json!("1h30m5s"), true),
            (json!("0.5s"), true),
            (json!(4), true),
            (json!("bad"), false),
            (json!("nanS"), false),
        ] {
            let data = crate::config::effective(
                &json!({"monitor":{"target":"demo.exe"},"push":{"retry":{"interval":value}}}),
            );
            assert_eq!(
                crate::config::validate(&data, std::path::Path::new(".")).is_ok(),
                valid,
                "{value}"
            );
        }
    }

    /// 验证无效回看时间和重试间隔不会被运行时回退掩盖。
    #[test]
    fn invalid_fallback_numeric_values_fail_config_validation() {
        let config = crate::config::effective(&json!({
            "monitor":{"target":"worker.exe", "watch":{"lookback_minutes":"bad"}},
            "push":{"retry":{"interval":"bad"}}
        }));
        let error = crate::config::validate(&config, std::path::Path::new(".")).unwrap_err();
        assert!(error.contains("lookback_minutes") || error.contains("retry/interval"));
    }
}
