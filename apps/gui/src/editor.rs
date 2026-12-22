//! 将配置中的列表索引映射成稳定的 Vue 行标识。
use rpm_core::config::{self, CHANNELS, HOSTS, TARGETS};
use serde_json::{Value, json};
use std::collections::BTreeMap;

pub type Outcome = Result<&'static str, &'static str>;
pub const LISTS: [&str; 3] = [CHANNELS, TARGETS, HOSTS];

/// 返回 JSON 指针对应的页面字段键。
pub fn key(path: &str) -> String {
    path.trim_start_matches('/').replace('/', ".")
}

/// 将布尔值、文本、数字和空值投影为表单原始输入。
fn raw(v: &Value) -> Value {
    if v.is_number() {
        json!(v.to_string())
    } else {
        v.clone()
    }
}

/// 只向页面暴露内置表单定义中的标量。
fn collect(schema: &Value, data: &Value, prefix: &str, out: &mut Value) {
    if let Some(entries) = schema.as_object() {
        for (k, entry) in entries {
            let field = if prefix.is_empty() {
                k.to_owned()
            } else {
                format!("{prefix}.{k}")
            };
            collect(entry, &data[k], &field, out);
        }
    } else if !schema.is_array() && !data.is_object() && !data.is_array() {
        out[prefix] = raw(data);
    }
}

/// 同一份 Python 目录同时决定表单字段与旧配置中应原位写回的键。
fn storage_key<'a>(item: &Value, field: &'a str) -> &'a str {
    if item.get(field).is_some() {
        return field;
    }
    rpm_notification::bridge::providers()
        .as_array()
        .into_iter()
        .flatten()
        .find(|entry| entry["provider"] == item["provider"])
        .and_then(|entry| entry["aliases"][field].as_array())
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .find(|alias| item.get(*alias).is_some())
        .unwrap_or(field)
}

/// 根据渠道目录返回可编辑的字段和凭据标记。
fn fields(path: &str, provider: &Value) -> Vec<(String, bool)> {
    let mut fields = vec![("provider".to_string(), false)];
    match path {
        TARGETS => fields.extend([("target".to_owned(), false), ("out".to_owned(), false)]),
        HOSTS => fields.push(("token".to_owned(), true)),
        CHANNELS => {
            let catalog = rpm_notification::bridge::providers();
            if let Some(list) = catalog
                .as_array()
                .and_then(|entries| entries.iter().find(|p| p["provider"] == *provider))
                .and_then(|p| p["fields"].as_array())
            {
                fields.extend(
                    list.iter()
                        .map(|f| (f["name"].as_str().unwrap().to_owned(), f["secret"] == true)),
                );
            }
        }
        _ => {}
    }
    fields
}

pub struct Editor {
    schema: Value,
    pub ids: BTreeMap<String, Vec<String>>,
    serial: u64,
}

impl Editor {
    /// 初始化每行身份，后续移动时保留该身份。
    pub fn new(data: &Value) -> Self {
        let mut result = Self {
            schema: config::effective(&json!({})),
            ids: BTreeMap::new(),
            serial: 0,
        };
        for path in LISTS {
            let len = data
                .pointer(path)
                .and_then(Value::as_array)
                .map_or(0, Vec::len);
            let ids = (0..len).map(|_| result.next_id()).collect();
            result.ids.insert(key(path), ids);
        }
        result
    }

    /// 当前文档中的行标识只分配一次。
    fn next_id(&mut self) -> String {
        self.serial += 1;
        format!("row-{}", self.serial)
    }

    /// 生成字段、列表和敏感字段索引，避免把未知配置键传入 WebView。
    pub fn view(&self, data: &Value) -> Value {
        let mut values = json!({});
        collect(&self.schema, data, "", &mut values);
        let mut items = json!({});
        let mut sensitive = Vec::new();
        for path in LISTS {
            let k = key(path);
            items[&k] = json!({});
            for (i, id) in self.ids[&k].iter().enumerate() {
                let item = &data.pointer(path).unwrap()[i];
                let mut entry = json!({});
                for (name, secret) in fields(path, &item["provider"]) {
                    let value = &item[storage_key(item, &name)];
                    if value.is_object() || value.is_array() {
                        continue;
                    }
                    let field = format!("{k}[{id}].{name}");
                    if secret {
                        sensitive.push(field.clone());
                    }
                    // 仅在表单中显示按端口推断的 SSL 开关，保留配置中的空值。
                    let input = if name == "ssl" && item["provider"] == "smtp" && value.is_null() {
                        Value::Bool(item["port"] == 465)
                    } else {
                        raw(value)
                    };
                    entry[&name] = input.clone();
                    values[field] = input;
                }
                items[&k][id] = entry;
            }
        }
        json!({"raw":values,"rows":self.ids,"items":items,"sensitive":sensitive})
    }

    /// 仅接受内置字段路径，防止客户端借由斜线访问任意 YAML 键。
    pub fn field_path(field: &Value) -> Result<String, &'static str> {
        let mut pointer = String::new();
        for segment in field["path"].as_array().ok_or("invalid_field")? {
            let name = segment
                .as_str()
                .filter(|s| {
                    !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
                })
                .ok_or("invalid_field")?;
            pointer.push('/');
            pointer.push_str(name);
        }
        Ok(pointer)
    }

    /// 按字段类型应用单笔编辑，数字留空时交给校验器提示。
    pub fn edit(&self, data: &mut Value, field: &Value, input: &Value) -> Outcome {
        let path = Self::field_path(field)?;
        let (slot, numeric, boolean) = if let Some(id) = field["item_id"].as_str() {
            let (parent, name) = path.rsplit_once('/').ok_or("invalid_field")?;
            let i = self.index(parent, id)?;
            let item = &mut data.pointer_mut(parent).ok_or("invalid_list")?[i];
            if !item.is_object()
                || !fields(parent, &item["provider"])
                    .iter()
                    .any(|(k, _)| k == name)
                || (parent == CHANNELS && name == "provider")
            {
                return Err("invalid_field");
            }
            if name == "provider"
                && !match parent {
                    TARGETS => matches!(input.as_str(), Some("adb" | "window")),
                    HOSTS => rpm_capture::providers().contains(&input.as_str().unwrap_or("")),
                    _ => false,
                }
            {
                return Err("unknown_provider");
            }
            if name == "provider" && parent == HOSTS && *input != item["provider"] {
                *item = json!({"provider":input,"token":""});
                return Ok("edited");
            }
            let name = storage_key(item, name);
            let boolean = name == "ssl" || (name != "noip" && item[name].is_boolean());
            (&mut item[name], matches!(name, "port" | "noip"), boolean)
        } else {
            let schema = self
                .schema
                .pointer(&path)
                .filter(|v| !v.is_array() && !v.is_object())
                .ok_or("invalid_field")?;
            (
                data.pointer_mut(&path).ok_or("invalid_field")?,
                schema.is_number(),
                schema.is_boolean(),
            )
        };
        if (boolean && !input.is_boolean()) || (!boolean && !input.is_string()) {
            return Err("invalid_input");
        }
        *slot = if numeric {
            input
                .as_str()
                .and_then(|s| s.parse::<u64>().ok())
                .map_or_else(|| input.clone(), Value::from)
        } else {
            input.clone()
        };
        Ok("edited")
    }

    /// 从稳定标识解析列表位置，拒绝已删除的旧行。
    pub fn index(&self, path: &str, id: &str) -> Result<usize, &'static str> {
        self.ids
            .get(&key(path))
            .and_then(|ids| ids.iter().position(|v| v == id))
            .ok_or("unknown_item")
    }

    /// 同步维护配置列表与行标识，未命名的截图在重排前固定输出名。
    pub fn list(&mut self, data: &mut Value, action: &str, p: &Value) -> Outcome {
        let path = match p["list"].as_str() {
            Some("channels") => CHANNELS,
            Some("image_host") => HOSTS,
            Some("targets") => TARGETS,
            _ => return Err("unknown_list"),
        };
        let k = key(path);
        let names = rpm_notification::bridge::target_names(data);
        let entries = data
            .pointer_mut(path)
            .and_then(Value::as_array_mut)
            .ok_or("invalid_list")?;
        if action == "list_add" {
            let entry = match path {
                CHANNELS => {
                    let provider = &p["provider"];
                    if !rpm_notification::bridge::providers()
                        .as_array()
                        .unwrap()
                        .iter()
                        .any(|c| c["provider"] == *provider)
                    {
                        return Err("unknown_provider");
                    }
                    json!({"provider":provider})
                }
                TARGETS => {
                    let name = (1..)
                        .map(|i| format!("screenshot_{i}"))
                        .find(|name| !names.contains(name))
                        .unwrap();
                    json!({"provider":"window","target":"","out":name})
                }
                _ => json!({"provider":"catbox","token":""}),
            };
            let id = self.next_id();
            entries.push(entry);
            self.ids.get_mut(&k).unwrap().push(id);
            return Ok("added");
        }
        let i = self.index(path, p["item_id"].as_str().ok_or("unknown_item")?)?;
        let to = match (action, p["offset"].as_i64()) {
            ("list_delete", _) => None,
            ("list_move", Some(-1)) if i > 0 => Some(i - 1),
            ("list_move", Some(1)) if i + 1 < entries.len() => Some(i + 1),
            _ => return Err("invalid_offset"),
        };
        if path == TARGETS {
            if entries.iter().any(|v| !v.is_object()) {
                return Err("invalid_list");
            }
            if to.is_none() {
                let pattern = format!("{{{}}}", names[i]);
                if config::EVENTS.iter().any(|event| {
                    ["title", "content"].iter().any(|f| {
                        data["push"]["templates"][event][f]
                            .as_str()
                            .is_some_and(|s| s.contains(&pattern))
                    })
                }) {
                    return Err("list_reference_conflict");
                }
            }
        }
        let entries = data.pointer_mut(path).unwrap().as_array_mut().unwrap();
        if path == TARGETS {
            for (item, name) in entries.iter_mut().zip(names) {
                item["out"] = Value::String(name);
            }
        }
        let ids = self.ids.get_mut(&k).unwrap();
        if let Some(j) = to {
            entries.swap(i, j);
            ids.swap(i, j);
        } else {
            entries.remove(i);
            ids.remove(i);
        }
        Ok("changed")
    }
}

/// SSL 开关随端口更新，推断值不写回文档，用户明确关闭后不再推断。
#[test]
fn smtp_switch_follows_implicit_tls() {
    let mut data = json!({"push":{"push_channel_settings":{"channels":[
        {"provider":"smtp","port":465},
        {"provider":"smtp","port":587,"ssl":null},
        {"provider":"smtp","port":465,"ssl":false}
    ]}}});
    let editor = Editor::new(&data);
    let path = key(CHANNELS);
    let view = editor.view(&data);
    for (id, expected) in editor.ids[&path].iter().zip([true, false, false]) {
        assert_eq!(view["raw"][format!("{path}[{id}].ssl")], expected);
        assert_eq!(view["items"][&path][id]["ssl"], expected);
    }
    let id = &editor.ids[&path][1];
    let field = json!({"path":["push","push_channel_settings","channels","port"],"item_id":id});
    editor.edit(&mut data, &field, &json!("465")).unwrap();
    assert_eq!(editor.view(&data)["items"][&path][id]["ssl"], true);
    assert_eq!(
        data.pointer(CHANNELS).unwrap()[1].get("ssl"),
        Some(&Value::Null)
    );
}

/// 历史别名和可选的 Server酱字段都通过同一份通道目录投影。
#[test]
fn edits_legacy_aliases_and_server_options() {
    for (provider, old, field_name) in [
        ("telegram", "userid", "chat_id"),
        ("bark", "device_key", "token"),
        ("bark", "key", "token"),
        ("serverchan", "key", "sckey"),
        ("serverchanturbo", "key", "sctkey"),
        ("pushdeer", "key", "pushkey"),
    ] {
        let mut data = json!({"push":{"push_channel_settings":{"channels":[{"provider":provider,(old):"existing"}]}}});
        let editor = Editor::new(&data);
        let path = key(CHANNELS);
        let id = &editor.ids[&path][0];
        let view = editor.view(&data);
        assert_eq!(
            view["items"][&path][id][field_name], "existing",
            "{provider}"
        );
        let field =
            json!({"path":["push","push_channel_settings","channels",field_name],"item_id":id});
        editor
            .edit(&mut data, &field, &json!("replacement"))
            .unwrap();
        let item = &data.pointer(CHANNELS).unwrap()[0];
        assert_eq!(item[old], "replacement");
        assert!(item.get(field_name).is_none());
        if provider.starts_with("serverchan") {
            assert!(
                view["sensitive"]
                    .as_array()
                    .unwrap()
                    .contains(&json!(format!("{path}[{id}].openid")))
            );
            let noip =
                json!({"path":["push","push_channel_settings","channels","noip"],"item_id":id});
            for (input, expected) in [("1", json!(1)), ("", json!(""))] {
                editor.edit(&mut data, &noip, &json!(input)).unwrap();
                assert_eq!(data.pointer(CHANNELS).unwrap()[0]["noip"], expected);
                rpm_notification::bridge::validate(&data).unwrap();
            }
        }
    }
}

/// 旧配置中的钉钉令牌应在同一敏感输入框中显示、编辑和清空。
#[test]
fn edits_existing_dingtalk_token_in_place() {
    let mut data = json!({"push":{"push_channel_settings":{"channels":[{"provider":"dingtalk","token":"initial"}]}}});
    let editor = Editor::new(&data);
    let path = key(CHANNELS);
    let id = &editor.ids[&path][0];
    let field = json!({"path":["push","push_channel_settings","channels","webhook"],"item_id":id});
    let view = editor.view(&data);
    assert_eq!(view["items"][&path][id]["webhook"], "initial");
    assert!(
        view["sensitive"]
            .as_array()
            .unwrap()
            .contains(&json!(format!("{path}[{id}].webhook")))
    );
    for value in ["replacement", ""] {
        editor.edit(&mut data, &field, &json!(value)).unwrap();
        let item = &data.pointer(CHANNELS).unwrap()[0];
        assert_eq!(item["token"], value);
        assert!(item.get("webhook").is_none());
    }
    assert!(rpm_notification::bridge::validate(&data).is_err());
}
