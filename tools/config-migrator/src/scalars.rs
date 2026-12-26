//! 仅兼容 v4 的截图输入语法，不解释模板或展开环境变量。
use oneyaml::{Document, Span};
use regex::Regex;
use std::{collections::HashMap, sync::LazyLock};

/// 读取同一行内成对嵌套的令牌外壳，拒绝不匹配的括号。
fn wrapper(text: &str) -> Option<usize> {
    let mut stack = Vec::new();
    for (i, ch) in text.bytes().enumerate() {
        match ch {
            b'[' => stack.push(b']'),
            b'{' => stack.push(b'}'),
            b']' | b'}' => {
                if stack.pop() != Some(ch) {
                    return None;
                }
                if stack.is_empty() {
                    return Some(i + 1);
                }
            }
            b'\r' | b'\n' => return None,
            _ => {}
        }
    }
    None
}

/// 找出旧版允许省略 YAML 引号的特殊字面量及实际内容。
fn literal<'a>(key: &str, text: &'a str) -> Option<(&'a str, &'a str)> {
    static VERSION: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^[^'`\x22{}\[\],\r\n#]+@\{(?:version|VERSION|Version)\}").unwrap()
    });
    static VARIABLE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}").unwrap());
    let end = match text.as_bytes().first()? {
        b'`' => text[1..].find('`')? + 2,
        b'[' | b'{' if key == "token" => wrapper(text)?,
        _ if key == "target" => VERSION.find(text)?.end(),
        _ if key == "token" => VARIABLE.find(text)?.end(),
        _ => return None,
    };
    if text[end..].starts_with(|c: char| !c.is_whitespace() && !",;}]".contains(c)) {
        return None;
    }
    let raw = &text[..end];
    let value = if raw.starts_with(['`', '[', '{']) {
        &raw[1..end - 1]
    } else {
        raw
    };
    Some((raw, value))
}

/// 等长遮盖候选值后按 YAML 节点位置筛选，避免误改注释、同名字段和多行模板。
pub(super) fn normalize(source: &str) -> Result<String, String> {
    if !source.contains("screenshot") || !source.contains(['`', '{', '[']) {
        return Ok(source.into());
    }
    static KEY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?:^|[\s,{])(?P<key>target|token|'target'|'token'|"(?:[^"\\\r\n]|\\.)*")[ \t]*:[ \t]*"#).unwrap()
    });
    let mut masked = source.to_owned();
    let mut candidates = HashMap::new();
    let mut until = 0;
    for cap in KEY.captures_iter(source) {
        let found = cap.get(0).unwrap();
        if found.start() < until {
            continue;
        }
        let key = &cap["key"];
        let key = if key.starts_with('"') {
            oneyaml::from_str::<String>(key).unwrap_or_default()
        } else {
            key.trim_matches('\'').to_owned()
        };
        if !matches!(key.as_str(), "target" | "token") {
            continue;
        }
        let start = found.end();
        let line = source[start..].split(['\r', '\n']).next().unwrap_or("");
        if let Some((raw, value)) = literal(&key, line) {
            until = start + raw.len();
            masked.replace_range(start..until, &"x".repeat(raw.len()));
            candidates.insert(
                Span::new(start, until),
                format!("'{}'", value.replace('\'', "''")),
            );
        }
    }
    if candidates.is_empty() {
        return Ok(source.into());
    }
    let doc = Document::parse_recovering(masked).into_value();
    let mut edits = vec![];
    for (path, key) in [
        ("push.screenshot.targets", "target"),
        ("push.screenshot.image_host", "token"),
    ] {
        let Some(list) = doc.get_path(path).and_then(|n| n.as_sequence()) else {
            continue;
        };
        for node in list.iter().filter_map(|item| item.get(key)) {
            let span = node.span();
            if let Some(replacement) = candidates.remove(&span) {
                edits.push((span, replacement));
            }
        }
    }
    edits.sort_by_key(|(span, _)| std::cmp::Reverse(span.start));
    let mut out = source.to_owned();
    for (span, value) in edits {
        out.replace_range(span.start..span.end, &value);
    }
    Ok(out)
}
