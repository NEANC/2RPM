//! 主窗口的文件列表。预览只读原文，确认后才校验和写入。
use super::{CHANNELS, Conversion, convert};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicBool, Ordering},
};

const EXISTS: &str = "同名 .v5.yaml 已存在，未覆盖。请先移走已有副本。";
const IO_ERROR: &str = "读写失败，请检查文件、目录写入权限和磁盘空间。";
const CHANGED: &str = "原配置已变化，请重新检查后再迁移。";

#[derive(Default)]
pub struct Queue {
    entries: Vec<Entry>,
    next: usize,
}

struct Entry {
    id: usize,
    source: PathBuf,
    summary: Value,
    status: &'static str,
    message: String,
    digest: [u8; 32],
}

/// 只将监视目标、运行模式及数量传给界面，不传原文、令牌或参数。
fn summary(result: &Conversion) -> Value {
    let monitor = &result.data["monitor"];
    let target = monitor["target"].as_str().unwrap_or_default();
    let mode = match monitor["mode"].as_str() {
        Some("launch") => "主动启动",
        Some("watch") | None => "等待运行",
        _ => "未知模式",
    };
    let normalized = target.trim().replace('/', "\\");
    let kind = if normalized.starts_with('\\') && !normalized.starts_with("\\\\") {
        "计划任务"
    } else if normalized.contains('\\') {
        "程序路径"
    } else {
        "进程名称"
    };
    let channels = match result.data.pointer(CHANNELS) {
        None | Some(Value::Null) => "未启用".into(),
        Some(Value::Array(rows)) if rows.is_empty() => "未启用".into(),
        Some(Value::Array(rows)) if rows.iter().all(Value::is_object) => {
            format!("{} 个通道", rows.len())
        }
        Some(Value::String(s)) if s.trim().is_empty() => "未启用".into(),
        _ => "已配置（旧版写法）".into(),
    };
    json!({"version":result.version,"target":target,"mode":mode,"kind":kind,"channels":channels,"notes":result.notes})
}

/// 从当前文件生成预览或副本，输出已存在时直接跳过。
fn load(source: &Path, expected: Option<[u8; 32]>) -> Result<([u8; 32], Conversion), String> {
    if !source
        .extension()
        .is_some_and(|s| s.eq_ignore_ascii_case("yaml") || s.eq_ignore_ascii_case("yml"))
    {
        return Err("请添加 .yaml 或 .yml 配置文件。".into());
    }
    if source
        .with_extension("v5.yaml")
        .try_exists()
        .map_err(|_| IO_ERROR)?
    {
        return Err(EXISTS.into());
    }
    let input = fs::read_to_string(source).map_err(|err| match err.kind() {
        ErrorKind::InvalidData => "配置文件需使用 UTF-8 编码。",
        ErrorKind::NotFound => "找不到原配置，请确认文件是否被移动。",
        _ => IO_ERROR,
    })?;
    let digest = Sha256::digest(input.as_bytes()).into();
    if expected.is_some_and(|before| before != digest) {
        return Err(CHANGED.into());
    }
    let result = convert(&input)?;
    if result.data["monitor"]["target"]
        .as_str()
        .is_none_or(|s| s.trim().is_empty())
    {
        return Err("请检查 monitor.target 是否为非空文本。".into());
    }
    Ok((digest, result))
}

/// 临时文件和副本都在源目录，校验期间变更原件也要重新确认。
fn save(
    source: &Path,
    expected: Option<[u8; 32]>,
    check: impl FnOnce(&Path) -> Result<(), String>,
) -> Result<(PathBuf, Vec<String>), String> {
    let (digest, result) = load(source, expected)?;
    let dest = source.with_extension("v5.yaml");
    let mut tmp = tempfile::Builder::new()
        .prefix(".2rpm-")
        .suffix(".yaml")
        .tempfile_in(source.parent().ok_or(IO_ERROR)?)
        .map_err(|_| IO_ERROR)?;
    tmp.write_all(result.yaml.as_bytes())
        .and_then(|_| tmp.as_file().sync_all())
        .map_err(|_| IO_ERROR)?;
    check(tmp.path())?;
    if Sha256::digest(fs::read(source).map_err(|_| CHANGED)?)[..] != digest {
        return Err(CHANGED.into());
    }
    tmp.persist_noclobber(&dest).map_err(|err| {
        if err.error.kind() == ErrorKind::AlreadyExists {
            EXISTS
        } else {
            IO_ERROR
        }
    })?;
    Ok((dest, result.notes))
}

/// 对已确认的单个输入执行校验并另存，供文件读写回归测试使用。
pub fn migrate(
    source: &Path,
    check: impl FnOnce(&Path) -> Result<(), String>,
) -> Result<(PathBuf, Vec<String>), String> {
    save(
        &std::path::absolute(source).map_err(|_| IO_ERROR)?,
        None,
        check,
    )
}

impl Entry {
    /// 错误信息由内部固定诊断生成，已有副本独立标记。
    fn fail(&mut self, reason: String) {
        if reason == CHANGED {
            self.summary = Value::Null;
        }
        self.status = if reason == EXISTS { "exists" } else { "error" };
        self.message = reason;
    }

    /// 每次显式刷新时重新建立预览基线。
    fn read(&mut self) {
        self.summary = Value::Null;
        match load(&self.source, None) {
            Ok((digest, result)) => {
                self.status = "ready";
                self.digest = digest;
                self.summary = summary(&result);
                self.message.clear();
            }
            Err(reason) => self.fail(reason),
        }
    }

    /// 原件和副本只暴露用于显示的名称，操作均由 Rust 按编号寻址。
    fn row(&self) -> Value {
        let name = |p: &Path| {
            p.file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .into_owned()
        };
        json!({"id":self.id,"name":name(&self.source),"dir":self.source.parent().unwrap_or(Path::new("")).to_string_lossy(),
               "output":name(&self.source.with_extension("v5.yaml")),"summary":self.summary,"message":self.message,"status":self.status})
    }
}

impl Queue {
    /// 同一个 Windows 路径在当前列表中只添加一次，返回跳过的重复项数。
    pub fn add(&mut self, paths: Vec<PathBuf>) -> usize {
        let mut duplicates = 0;
        for path in paths {
            let source = std::path::absolute(&path).unwrap_or(path);
            if self.entries.iter().any(|e| {
                e.source
                    .as_os_str()
                    .eq_ignore_ascii_case(source.as_os_str())
            }) {
                duplicates += 1;
                continue;
            }
            let mut entry = Entry {
                id: self.next,
                source,
                digest: [0; 32],
                summary: Value::Null,
                status: "ready",
                message: String::new(),
            };
            entry.read();
            self.entries.push(entry);
            self.next += 1;
        }
        duplicates
    }

    /// 返回当前列表和预览，排除校验数据和原始配置。
    pub fn rows(&self) -> Vec<Value> {
        self.entries.iter().map(Entry::row).collect()
    }

    /// 只对原件仍需处理的条目重新检查。
    pub fn reload(&mut self, id: usize) {
        if let Some(entry) = self
            .entries
            .iter_mut()
            .find(|e| e.id == id && e.status != "done")
        {
            entry.read()
        }
    }

    /// 移出列表不删除磁盘文件。
    pub fn remove(&mut self, id: usize) {
        self.entries.retain(|e| e.id != id);
    }

    /// 保持编号单调递增，旧事件不会命中新条目。
    pub fn clear(&mut self) {
        self.entries.clear()
    }

    /// 仅允许打开本次成功生成的副本所在目录。
    pub fn output_dir(&self, id: usize) -> Option<&Path> {
        self.entries
            .iter()
            .find(|e| e.id == id && e.status == "done")?
            .source
            .parent()
    }

    /// 逐个上报校验与写入结果，停止请求在两个文件间生效。
    pub fn run(
        &mut self,
        stop: &AtomicBool,
        mut check: impl FnMut(&Path) -> Result<(), String>,
        mut progress: impl FnMut(usize, Value),
    ) {
        for (index, entry) in self
            .entries
            .iter_mut()
            .filter(|e| e.status == "ready")
            .enumerate()
        {
            if stop.load(Ordering::Acquire) {
                break;
            }
            entry.status = "checking";
            progress(index, entry.row());
            match save(&entry.source, Some(entry.digest), &mut check) {
                Ok(_) => entry.status = "done",
                Err(reason) => entry.fail(reason),
            }
            progress(index + 1, entry.row());
        }
    }
}
