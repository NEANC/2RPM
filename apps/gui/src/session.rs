//! 单窗口会话。序列号、保存冲突和确认均在宿主中核对。
use crate::{
    editor::{Editor, Outcome},
    pages,
    test_flow::TestFlow,
    update::Updates,
};
use rpm_core::{config, document::Document};
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, Instant},
};

pub struct Session {
    bin: PathBuf,
    root: PathBuf,
    doc: Document,
    editor: Editor,
    generation: u64,
    revision: u64,
    seq: u64,
    version: u64,
    prefs: Value,
    update: Updates,
    preview: Value,
    windows: Vec<String>,
    tests: TestFlow,
    transaction: Value,
    conflict: Value,
    diagnostics: Vec<Value>,
    picker: fn(&str) -> Option<PathBuf>,
    check_at: Instant,
    save_at: Option<Instant>,
    pub exit_requested: bool,
    pub connected: bool,
}

impl Session {
    /// 打开指定文档，加载失败时保留错误并使用未绑定路径的草稿。
    pub fn new(bin: PathBuf, path: Option<PathBuf>, picker: fn(&str) -> Option<PathBuf>) -> Self {
        let root = rpm_core::data_directory(&bin).to_owned();
        let mut diagnostics = vec![];
        if let Err(message) = crate::refresh_launcher(&bin) {
            diagnostics.push(issue(message));
        }
        let doc = path
            .as_deref()
            .map(Document::load)
            .transpose()
            .unwrap_or_else(|error| {
                diagnostics.push(issue(&error));
                None
            })
            .unwrap_or_else(Document::blank);
        let prefs = fs::read(root.join("2RPM-GUI.preferences.json"))
            .ok()
            .and_then(|s| serde_json::from_slice::<Value>(&s).ok())
            .filter(|v| v.is_object())
            .unwrap_or_else(|| json!({"theme":"dark","auto_save":false,"allow_prerelease":false}));
        Self {
            bin,
            update: Updates::new(&root),
            root,
            editor: Editor::new(&doc.data),
            doc,
            generation: 1,
            revision: 0,
            seq: 0,
            version: 1,
            prefs,
            preview: Value::Null,
            windows: vec![],
            tests: TestFlow::default(),
            transaction: Value::Null,
            conflict: Value::Null,
            diagnostics,
            picker,
            check_at: Instant::now(),
            save_at: None,
            exit_requested: false,
            connected: false,
        }
    }

    /// 为每份文档分配独立身份。
    fn identity(&self) -> Value {
        json!({"document_id":format!("doc-{}",self.generation),"generation":self.generation})
    }

    /// 将当前状态编码为 Vue 桥接快照。
    fn view(&self) -> Value {
        let mut state = self.editor.view(&self.doc.data);
        let dirty = self.doc.dirty();
        let status = if !self.conflict.is_null() {
            "conflict"
        } else if dirty || self.doc.path().is_none() {
            "dirty"
        } else {
            "saved"
        };
        let data = json!({"document":self.identity(),"revision":self.revision,"acknowledged_seq":self.seq,"state_version":self.version,
            "dirty":dirty,"save_status":status,"path":self.doc.path(),"conflict":self.conflict,"diagnostics":self.diagnostics,
            "transaction":self.transaction,"test":self.tests.view,"launch":null,"page_data":pages::view(&self.doc,&self.prefs,&self.preview,&self.windows),
            "update":self.update.view});
        state
            .as_object_mut()
            .unwrap()
            .extend(data.as_object().unwrap().clone());
        state
    }

    /// 只在发生变更时返回完整快照，间隔检查磁盘基线和延迟自动保存。
    pub fn poll(&mut self, after: u64) -> Value {
        self.connected = true;
        if self.update.poll() {
            self.version += 1;
        }
        if self.tests.poll() {
            self.version += 1;
        }
        if self.check_at.elapsed() >= Duration::from_secs(1) {
            self.check_at = Instant::now();
            if self.transaction.is_null() && self.doc.changed_on_disk() {
                self.report_conflict();
                self.version += 1;
            }
        }
        if self.save_at.is_some_and(|t| t <= Instant::now()) && self.transaction.is_null() {
            self.save_at = None;
            if self.doc.dirty() && self.doc.path().is_some() && self.valid() {
                let _ = self.save(false);
            }
            self.version += 1;
        }
        json!({"state_version":self.version,"state":(self.version>after).then(||self.view())})
    }

    /// 预览仅限当前结果缓存。
    pub fn preview_image(&self, id: &str) -> Option<String> {
        self.tests.preview(id)
    }

    /// 将原生选择绑定到对应上传事务。
    pub fn choose_image(&mut self, context: &Value) -> Option<PathBuf> {
        self.tests.choose(context, self.picker)
    }

    /// 统一处理命令并回传服务端状态，拒绝旧文档和过期编辑。
    pub fn dispatch(&mut self, command: Value) -> Value {
        let result = self.execute(&command);
        self.version += 1;
        let (status, code) = match result {
            Ok(code) => ("ok", code),
            Err(code) => ("error", code),
        };
        json!({"request_id":command["request_id"].as_str().unwrap_or(""),"status":status,"code":code,"state":self.view()})
    }

    /// 根据文档、修订和确认令牌分派操作。
    fn execute(&mut self, c: &Value) -> Outcome {
        if c["document"] != self.identity() {
            return Err("stale_document");
        }
        match c["type"].as_str() {
            Some("edit") => {
                if c["edit_seq"] != self.seq + 1 {
                    return Err("stale_edit");
                }
                let result = self
                    .editor
                    .edit(&mut self.doc.data, &c["field"], &c["raw"])?;
                self.seq += 1;
                self.modified();
                Ok(result)
            }
            Some("confirm") => self.confirm(c),
            Some("action") if c["acknowledged_seq"] == self.seq => {
                self.action(c["name"].as_str().unwrap_or(""), &c["payload"])
            }
            _ => Err("invalid_command"),
        }
    }

    /// 草稿改变后取消旧的确认和模板预览。
    fn modified(&mut self) {
        if self.tests.view["stage"] == "preparing" {
            self.tests = TestFlow::default();
        }
        self.revision += 1;
        self.preview = Value::Null;
        self.diagnostics.clear();
        self.transaction = Value::Null;
        self.save_at = (self.prefs["auto_save"] == true && self.doc.path().is_some())
            .then(|| Instant::now() + Duration::from_millis(900));
        if !self.conflict.is_null() {
            self.report_conflict();
        }
    }

    /// 设置带文档和修订号的确认请求。
    fn ask(&mut self, kind: &str, phase: &str, options: &[&str]) {
        self.transaction = json!({"id":format!("txn-{}",self.version),"kind":kind,"phase":phase,"document":self.identity(),"revision":self.revision,"options":options,"path":null});
    }

    /// 检测到外部改动时只允许重载或另存副本。
    fn report_conflict(&mut self) {
        self.conflict = json!({"message":"磁盘配置已被修改或无法读取。"});
        self.ask(
            "conflict",
            "awaiting_choice",
            &["reload", "save_as", "defer"],
        );
    }

    /// 在切换成功后重置文档相关状态，保留界面偏好和全局版本号。
    fn replace(&mut self, doc: Document) {
        self.tests = TestFlow::default();
        self.editor = Editor::new(&doc.data);
        self.doc = doc;
        self.generation += 1;
        self.seq = 0;
        self.revision = 0;
        self.conflict = Value::Null;
        self.transaction = Value::Null;
        self.preview = Value::Null;
        self.diagnostics.clear();
        self.windows.clear();
        self.save_at = None;
    }

    /// 保存、打开、列表调整、模板预览与系统操作。
    fn action(&mut self, name: &str, p: &Value) -> Outcome {
        match name {
            "prepare_test" | "retry_test" => {
                if !self.conflict.is_null() {
                    return Err("conflict");
                }
                let kind = if name == "retry_test" {
                    &self.tests.view["kind"]
                } else {
                    &p["kind"]
                }
                .as_str()
                .ok_or("invalid_test_parameters")?
                .to_owned();
                self.tests
                    .prepare(&kind, self.identity(), self.revision, self.version)
            }
            "select_test" => self.tests.select(p, &self.editor, &self.doc.data),
            "cancel_test" => self.tests.cancel(p),
            "hide_result" | "show_result" if !self.tests.view.is_null() => {
                self.tests.view["visible"] = json!(name == "show_result");
                Ok("changed")
            }
            "close" if self.tests.view["active"] == true => {
                self.ask("close", "awaiting_test", &["end_test", "cancel"]);
                Ok("awaiting_choice")
            }
            "open" | "new" if self.tests.view["active"] == true => Err("test_active"),
            "validate" => {
                self.valid();
                Ok("validated")
            }
            "new" | "open" | "close" if self.doc.dirty() => {
                self.ask(name, "awaiting_choice", &["save", "discard", "cancel"]);
                Ok("awaiting_choice")
            }
            "new" | "open" | "close" => self.switch(name),
            "save" | "save_as" => self.save(name == "save_as"),
            "cancel_transaction" => {
                self.transaction = Value::Null;
                Ok("cancelled")
            }
            "list_add" | "list_move" | "list_delete" => {
                let code = self.editor.list(&mut self.doc.data, name, p)?;
                self.modified();
                Ok(code)
            }
            "preview" => {
                let event = p["template_key"]
                    .as_str()
                    .filter(|v| config::EVENTS.contains(v))
                    .ok_or("unknown_event")?;
                self.preview = pages::preview(&self.doc.data, event);
                Ok("previewed")
            }
            "check_updates" => self.update.check(self.prefs["allow_prerelease"] == true),
            "prepare_update" => self.update.prepare(p),
            "confirm_update" => {
                if self.doc.path().is_some_and(|file| self.version_file(file)) {
                    return Err("managed_directory");
                }
                if self.doc.dirty() {
                    return Err("unsaved_changes");
                }
                if !self.conflict.is_null() || self.doc.changed_on_disk() {
                    self.report_conflict();
                    return Err("conflict");
                }
                if self.tests.view["active"] == true || !self.transaction.is_null() {
                    return Err("busy");
                }
                let status = self.update.apply(p, self.doc.path())?;
                self.exit_requested = true;
                Ok(status)
            }
            "cancel_update" => self.update.cancel(p),
            "set_preferences" => self.preferences(p),
            "select_path" => self.select_path(p),
            "monitor_target_kind" => match p["kind"].as_str() {
                Some("task")
                    if self.doc.data["monitor"]["launch"]["args"]
                        .as_str()
                        .is_some_and(|s| !s.is_empty()) =>
                {
                    self.doc.data["monitor"]["launch"]["args"] = json!("");
                    self.modified();
                    Ok("changed")
                }
                Some("task" | "file") => Ok("unchanged"),
                _ => Err("invalid_monitor_target"),
            },
            "list_windows" => {
                self.windows = rpm_capture::list_windows();
                Ok("listed")
            }
            "open_log_dir" => {
                let path = rpm_core::log_directory(&self.doc.data, &self.root);
                if !path.is_dir() {
                    return Err("missing_directory");
                }
                explore(path)
            }
            "open_external" if p["url"] == "https://github.com/NEANC/2RPM/releases" => {
                explore("https://github.com/NEANC/2RPM/releases")
            }
            "launch_cli" => self.launch(),
            _ => Err("unavailable"),
        }
    }

    /// 打开新配置时，读取失败不得丢弃当前草稿。
    fn switch(&mut self, name: &str) -> Outcome {
        match name {
            "new" => self.replace(Document::blank()),
            "close" => {
                self.tests = TestFlow::default();
                self.exit_requested = true;
            }
            "open" | "reload" => {
                let path = if name == "open" {
                    (self.picker)("open")
                } else {
                    self.doc.path().map(Path::to_owned)
                };
                let Some(file) = path else {
                    return Ok("cancelled");
                };
                match Document::load(&file) {
                    Ok(doc) => self.replace(doc),
                    Err(message) => {
                        self.diagnostics = vec![issue(&message)];
                        return Err("failed");
                    }
                }
            }
            _ => return Err("invalid_command"),
        }
        Ok("completed")
    }

    /// 只接受当前可见选项，取消原生选择器时中止后续操作。
    fn confirm(&mut self, c: &Value) -> Outcome {
        if c["revision"] != self.revision {
            return Err("stale_revision");
        }
        if self.tests.view["phase"] == "awaiting_send"
            && c["transaction_id"] == self.tests.view["transaction_id"]
        {
            if !self.conflict.is_null() || self.doc.changed_on_disk() {
                self.tests = TestFlow::default();
                self.report_conflict();
                return Err("conflict");
            }
            return self.tests.confirm(c);
        }
        let txn = &self.transaction;
        if txn.is_null()
            || c["transaction_id"] != txn["id"]
            || !txn["options"]
                .as_array()
                .is_some_and(|opts| opts.contains(&c["choice"]))
        {
            return Err("stale_transaction");
        }
        let choice = c["choice"].as_str().ok_or("invalid_choice")?;
        if choice == "defer" {
            return Ok("deferred");
        }
        let txn = self.transaction.take();
        match choice {
            "end_test" => {
                self.tests = TestFlow::default();
                self.action("close", &json!({}))
            }
            "cancel" => Ok("cancelled"),
            "reload" => self.switch("reload"),
            "save_as" => self.save(true),
            "discard" | "save" => {
                if choice == "save" && self.save(false)? != "saved" {
                    return Ok("cancelled");
                }
                self.switch(txn["kind"].as_str().unwrap_or(""))
            }
            _ => Err("invalid_choice"),
        }
    }

    /// 使用配置所在目录校验监视目标。
    fn valid(&mut self) -> bool {
        let dir = self.doc.path().and_then(Path::parent).unwrap_or(&self.root);
        self.diagnostics.clear();
        if let Err(message) = config::validate(&self.doc.data, dir) {
            self.diagnostics.push(issue(&message));
            return false;
        }
        true
    }

    /// 解析父目录的真实路径，防止升级时丢失保存在版本目录内的配置。
    fn version_file(&self, file: &Path) -> bool {
        if self.root == self.bin {
            return false;
        }
        let parent = file.parent().and_then(|path| path.canonicalize().ok());
        parent
            .zip(self.bin.canonicalize().ok())
            .is_some_and(|(path, bin)| path.starts_with(bin))
    }

    /// 已有文件走原文基线检查，另存为依赖系统覆盖确认并复核目标快照。
    fn save(&mut self, as_new: bool) -> Outcome {
        self.save_at = None;
        if self.doc.data["monitor"]["target"]
            .as_str()
            .is_none_or(|s| s.trim().is_empty())
        {
            self.diagnostics = vec![issue("请先在监视设置中填写监视目标。")];
            return Err("validation_failed");
        }
        let result = if as_new || self.doc.path().is_none() {
            let Some(mut file) = (self.picker)("save") else {
                return Ok("cancelled");
            };
            if file.extension().is_none() {
                file.set_extension("yaml");
            }
            if self.version_file(&file) {
                self.diagnostics = vec![issue(
                    "请将配置保存到 current 目录之外，以便升级后继续使用。",
                )];
                return Err("managed_directory");
            }
            if self.doc.path() == Some(file.as_path()) {
                self.doc.save()
            } else {
                let base = if file.exists() {
                    Some(config::read(&file).map_err(|_| "failed")?)
                } else {
                    None
                };
                self.doc.save_as(&file, base.as_deref())
            }
        } else {
            if self.doc.path().is_some_and(|file| self.version_file(file)) {
                self.diagnostics = vec![issue(
                    "请将配置另存到 current 目录之外，以便升级后继续使用。",
                )];
                return Err("managed_directory");
            }
            self.doc.save()
        };
        match result {
            Ok(()) => {
                self.conflict = Value::Null;
                self.transaction = Value::Null;
                Ok("saved")
            }
            Err(_) if self.doc.changed_on_disk() => {
                self.report_conflict();
                Err("conflict")
            }
            Err(message) => {
                self.diagnostics = vec![issue(&message)];
                Err("failed")
            }
        }
    }

    /// 路径来自系统选择器，网页只指定业务字段。
    fn select_path(&mut self, p: &Value) -> Outcome {
        let field = &p["field"];
        let pointer = Editor::field_path(field)?;
        let purpose = match pointer.as_str() {
            "/monitor/target"
            | "/external/on_end"
            | "/external/on_timeout"
            | "/external/on_wait_timeout" => "file",
            "/log/log_directory" | "/monitor/launch/cwd" => "directory",
            _ => return Err("invalid_field"),
        };
        if p["purpose"] != purpose {
            return Err("invalid_field");
        }
        let Some(path) = (self.picker)(purpose) else {
            return Ok("cancelled");
        };
        self.editor.edit(&mut self.doc.data, field, &json!(path))?;
        if pointer == "/monitor/target" {
            self.doc.data["monitor"]["launch"]["cwd"] = json!(path.parent());
        }
        self.modified();
        Ok("selected")
    }

    /// 本地主题和自动保存偏好独立于业务配置。
    fn preferences(&mut self, p: &Value) -> Outcome {
        let mut next = self.prefs.clone();
        for (k, v) in p.as_object().ok_or("invalid_preferences")? {
            match k.as_str() {
                "theme" if matches!(v.as_str(), Some("dark" | "light")) => {}
                "auto_save" | "allow_prerelease" if v.is_boolean() => {}
                _ => return Err("invalid_preferences"),
            }
            next[k] = v.clone();
        }
        let path = self.root.join("2RPM-GUI.preferences.json");
        config::write_atomic(&path, next.to_string().as_bytes(), path.exists())
            .map_err(|_| "failed")?;
        if self.prefs["allow_prerelease"] != next["allow_prerelease"] {
            self.update.reset();
        }
        self.prefs = next;
        if self.prefs["auto_save"] != true {
            self.save_at = None;
        }
        Ok("updated")
    }

    /// 只有校验通过且磁盘内容与当前文档一致时才启动独立命令行。
    fn launch(&mut self) -> Outcome {
        use std::os::windows::process::CommandExt;
        if !self.valid() {
            return Err("validation_failed");
        }
        if self.doc.path().is_none() {
            return Err("no_document");
        }
        if self.doc.changed_on_disk() {
            self.report_conflict();
            return Err("launch_stale");
        }
        if self.doc.dirty() {
            self.save(false)?;
        }
        let exe = self.bin.join("2RPM.exe");
        if !exe.is_file() {
            return Err("cli_not_found");
        }
        rpm_core::identity::version(&exe, "cli").ok_or("identity_unavailable")?;
        Command::new(exe)
            .arg("-c")
            .arg(self.doc.path().unwrap())
            .arg("--config-sha256")
            .arg(self.doc.fingerprint())
            .current_dir(&self.root)
            .creation_flags(0x10)
            .spawn()
            .map_err(|_| "launch_failed")?;
        Ok("launched")
    }
}

/// 以单个参数交给资源管理器，不经命令解释器展开配置内容。
fn explore(path: impl AsRef<std::ffi::OsStr>) -> Outcome {
    let exe = PathBuf::from(std::env::var_os("SystemRoot").ok_or("failed")?).join("explorer.exe");
    Command::new(exe).arg(path).spawn().map_err(|_| "failed")?;
    Ok("opened")
}

/// 将错误投影为首页诊断。
fn issue(message: &str) -> Value {
    let page = if message.contains("截图") || message.contains("图床") {
        "screenshot"
    } else if message.contains("推送") || message.contains("参数") {
        "push"
    } else if message.contains("监视") || message.contains("目标") || message.contains("monitor")
    {
        "monitor"
    } else {
        "home"
    };
    json!({"kind":"issue","code":"invalid_config","message":message,"page":page,"path":[]})
}
