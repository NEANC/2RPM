//! 配置文档的原文及保存基线。
use crate::config;
use oneyaml::Patch;
use serde_json::{Value, json};
use std::{
    fs::OpenOptions,
    path::{Path, PathBuf},
};

pub struct Document {
    pub data: Value,
    path: Option<PathBuf>,
    source: String,
    initial: Value,
}

impl Document {
    /// 新建时只保留运行参数的默认值，不套用 CLI 示例的目标或通知正文。
    pub fn blank() -> Self {
        let mut data = config::effective(&json!({"monitor":{"target":""}}));
        for event in config::EVENTS {
            data["push"]["templates"][event] =
                json!({"enable":false,"capture_screenshot":false,"title":"","content":""});
        }
        Self {
            path: None,
            source: String::new(),
            initial: data.clone(),
            data,
        }
    }

    /// 从用户文件读取配置。
    pub fn load(path: &Path) -> Result<Self, String> {
        let source = config::read(path)?;
        let data = config::effective(&config::parse(&source)?);
        Ok(Self {
            path: Some(path.to_owned()),
            source,
            initial: data.clone(),
            data,
        })
    }

    /// 返回当前绑定的文件，另存为成功之前保持原文件身份。
    pub fn path(&self) -> Option<&Path> {
        self.path.as_deref()
    }

    /// 返回当前保存基线的摘要，不再次从磁盘取值。
    pub fn fingerprint(&self) -> String {
        config::fingerprint(&self.source)
    }

    /// 回到原始取值时不要求再次保存。
    pub fn dirty(&self) -> bool {
        self.data != self.initial
    }

    /// 在启动另一个进程或保存前检查磁盘内容是否仍是当前基线。
    pub fn changed_on_disk(&self) -> bool {
        self.path()
            .is_some_and(|p| config::read(p).as_ref() != Ok(&self.source))
    }

    /// 将编辑内容写回原路径。
    pub fn save(&mut self) -> Result<(), String> {
        let path = self.path.clone().ok_or("尚未选择保存路径")?;
        let base = self.source.clone();
        self.save_as(&path, Some(&base))
    }

    /// 使用固定的同目录锁串行化写入，锁内复核选择文件时的快照。
    pub fn save_as(&mut self, path: &Path, expected: Option<&str>) -> Result<(), String> {
        let rendered = self.render()?;
        let mut lock_name = path.as_os_str().to_owned();
        lock_name.push(".lock");
        let lock = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(lock_name)
            .map_err(|_| "无法打开配置写入锁")?;
        lock.try_lock()
            .map_err(|_| "另一实例正在保存，请稍后重试")?;
        if let Some(base) = expected
            && config::read(path)?.as_str() != base
        {
            return Err("磁盘配置已变化，请重新载入或另存为".into());
        }
        config::write_atomic(path, rendered.as_bytes(), expected.is_some())?;
        self.source = rendered;
        self.initial = self.data.clone();
        self.path = Some(path.to_owned());
        Ok(())
    }

    /// 仅在发生修改的节点应用补丁，并在落盘前复核解析结果。
    fn render(&self) -> Result<String, String> {
        if self.path.is_none() {
            let source = oneyaml::to_string(&self.data).map_err(|_| "无法生成新配置")?;
            config::parse(&source)?;
            return Ok(source);
        }
        let original = config::parse(&self.source)?;
        let mut ops = vec![];
        changes(&original, &self.initial, &self.data, "", &mut ops);
        let body = self.source.strip_prefix('\u{feff}').unwrap_or(&self.source);
        let mut doc = oneyaml::Document::parse(body).map_err(|_| "原文解析失败")?;
        let patch =
            Patch::from_json(&Value::Array(ops).to_string()).map_err(|_| "无法生成配置变更")?;
        doc.apply_patch(&patch)
            .map_err(|_| "无法保留原 YAML 格式，请检查别名和合并键")?;
        let mut text = doc.to_string();
        if self.source.starts_with('\u{feff}') {
            text.insert(0, '\u{feff}');
        }
        if config::effective(&config::parse(&text)?) != self.data {
            return Err("保存前复核失败，已保留磁盘原件".into());
        }
        Ok(text)
    }
}

/// 按 JSON 指针生成差异；新增的父节点只包含编辑过的子项。
fn changes(original: &Value, before: &Value, after: &Value, path: &str, ops: &mut Vec<Value>) {
    if before == after {
        return;
    }
    if let (Some(a), Some(b)) = (before.as_object(), after.as_object()) {
        if !original.is_object() {
            ops.push(json!({"op":"add","path":path,"value":{}}));
        }
        for key in a
            .keys()
            .filter(|key| !b.contains_key(*key) && original.get(*key).is_some())
        {
            ops.push(json!({"op":"remove","path":child_path(path,key)}));
        }
        for (key, v) in b {
            let pointer = child_path(path, key);
            if let Some(old) = a.get(key) {
                changes(&original[key], old, v, &pointer, ops);
            } else {
                ops.push(json!({"op":"add","path":pointer,"value":v}));
            }
        }
    } else if let (Some(a), Some(b)) = (before.as_array(), after.as_array())
        && a.len() == b.len()
        && original.is_array()
    {
        for (i, (old, new)) in a.iter().zip(b).enumerate() {
            changes(&original[i], old, new, &format!("{path}/{i}"), ops);
        }
    } else {
        let op = if original.is_null() { "add" } else { "replace" };
        ops.push(json!({"op":op,"path":path,"value":after}));
    }
}

/// 转义用户保留的映射键，防止斜杠改变补丁寻址。
fn child_path(parent: &str, key: &str) -> String {
    format!("{parent}/{}", key.replace('~', "~0").replace('/', "~1"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs;

    /// 只填写监视目标即可首次保存，再次打开不能补入演示业务。
    #[test]
    fn blank_document_saves_only_the_entered_target() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("新配置.yaml");
        let mut draft = Document::blank();
        assert!(draft.save_as(&path, None).is_err());
        assert!(!path.exists());
        draft.data["monitor"]["target"] = json!("worker.exe");
        draft.save_as(&path, None).unwrap();
        let reopened = Document::load(&path).unwrap();
        assert_eq!(reopened.data, draft.data);
        assert_eq!(reopened.data["push"]["templates"]["on_end"]["title"], "");
        assert!(!config::read(&path).unwrap().contains("notepad.exe"));
    }

    /// 编辑一项时保留 BOM、CRLF、注释、非业务字段及其他值的引号。
    #[test]
    fn patch_preserves_user_text() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.yaml");
        let original = "\u{feff}# 示例\r\nmonitor:\r\n  target: a.exe  # 程序\r\nextra: '001'\r\n";
        fs::write(&path, original).unwrap();
        let mut doc = Document::load(&path).unwrap();
        doc.data["monitor"]["target"] = json!("b.exe");
        doc.save().unwrap();
        assert_eq!(
            fs::read_to_string(path).unwrap(),
            original.replace("a.exe", "b.exe")
        );
    }

    /// 在精简配置中添加嵌套设置时，仅写入用户改动。
    #[test]
    fn missing_sections_are_added_without_materializing_defaults() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.yaml");
        fs::write(&path, "monitor: {target: a.exe}\n").unwrap();
        let mut doc = Document::load(&path).unwrap();
        doc.data["log"]["max_log_files"] = json!(5);
        doc.save().unwrap();
        let updated = config::parse(&config::read(&path).unwrap()).unwrap();
        assert_eq!(
            updated,
            json!({"monitor":{"target":"a.exe"},"log":{"max_log_files":5}})
        );
    }

    /// 两个编辑会话各自持有旧基线时，后保存的一方不能覆盖先前修改。
    #[test]
    fn concurrent_save_reports_conflict() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.yaml");
        config::create_example(&path).unwrap();
        let mut first = Document::load(&path).unwrap();
        let mut second = Document::load(&path).unwrap();
        first.data["monitor"]["target"] = json!("first.exe");
        second.data["monitor"]["target"] = json!("second.exe");
        first.save().unwrap();
        assert!(second.save().is_err());
        assert_eq!(
            Document::load(&path).unwrap().data["monitor"]["target"],
            "first.exe"
        );
    }
}
