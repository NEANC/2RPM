use image::{DynamicImage, ImageFormat};
use serde_json::{Value, json};
use std::fs;
use std::io::Cursor;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Clone, Debug)]
struct WindowTarget {
    text: String,
    base: String,
    versioned: bool,
}

/// 找出标题中可能是版本标记的起点。
fn window_marker_positions(text: &str) -> Vec<usize> {
    text.match_indices("@{")
        .filter_map(|(position, _)| {
            let candidate = text[position + 2..].trim_start();
            candidate
                .get(..7)
                .filter(|word| word.eq_ignore_ascii_case("version"))
                .map(|_| position)
        })
        .collect()
}

/// 解析可选的尾随窗口版本标记，拒绝位置错误或重复标记。
fn parse_window_target(text: &str) -> Result<WindowTarget, String> {
    if text.trim().is_empty() {
        return Err("窗口目标无效".into());
    }
    let candidates = window_marker_positions(text);
    let Some(position) = candidates.first().copied() else {
        return Ok(WindowTarget {
            text: text.into(),
            base: text.into(),
            versioned: false,
        });
    };
    let marker = &text[position..];
    if candidates.len() != 1
        || position == 0
        || text[..position].trim().is_empty()
        || !matches!(marker, "@{version}" | "@{VERSION}" | "@{Version}")
    {
        return Err("窗口目标版本标记无效".into());
    }
    Ok(WindowTarget {
        text: text.into(),
        base: text[..position].into(),
        versioned: true,
    })
}

/// 判断窗口标题是否与精确目标或受支持的版本后缀相符。
fn matches_window_title(target: &WindowTarget, title: &str) -> bool {
    if !target.versioned {
        return title == target.text;
    }
    if title
        .chars()
        .any(|character| character.is_control() || matches!(character, '\u{2028}' | '\u{2029}'))
    {
        return false;
    }
    let title_lower = title.to_lowercase();
    let base_lower = target.base.to_lowercase();
    if title_lower == base_lower {
        return true;
    }
    title.char_indices().any(|(index, character)| {
        character == ' '
            && title[..index].to_lowercase() == base_lower
            && valid_window_suffix(title[index..].trim_start())
    })
}

/// 匹配版本号或提交哈希形式的窗口标题后缀。
fn valid_window_suffix(suffix: &str) -> bool {
    let lower = suffix.to_lowercase();
    let version = if lower.starts_with("version ") {
        &suffix[8..]
    } else if lower.starts_with('v') {
        suffix[1..].trim_start()
    } else {
        suffix
    };
    let hash = version.strip_prefix('g').unwrap_or(version);
    if (7..=64).contains(&hash.len()) && hash.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return true;
    }
    let end = version
        .char_indices()
        .take_while(|(_, character)| character.is_ascii_digit() || *character == '.')
        .last()
        .map(|(index, character)| index + character.len_utf8());
    let Some(end) = end else {
        return false;
    };
    let components: Vec<_> = version[..end].split('.').collect();
    if !(2..=4).contains(&components.len())
        || components
            .iter()
            .any(|part| part.is_empty() || !part.bytes().all(|byte| byte.is_ascii_digit()))
    {
        return false;
    }
    let rest = &version[end..];
    rest.is_empty() || (rest.starts_with([' ', '+', '-']) && !rest.chars().any(char::is_control))
}

/// 检测 ADB 标识符中疑似窗口版本标记的输入。
fn has_window_marker_candidate(text: &str) -> bool {
    !window_marker_positions(text).is_empty()
}

/// 将降序且不重复的期限表达式解析为经过秒数。
fn parse_expiration(value: &str) -> Result<i64, String> {
    let input = value.trim();
    if input.is_empty() {
        return Err("图床期限无效".into());
    }
    let mut position = 0;
    let mut previous = i64::MAX;
    let mut total = 0i64;
    while position < input.len() {
        let bytes = input.as_bytes();
        let digit_start = position;
        while position < bytes.len() && bytes[position].is_ascii_digit() {
            position += 1;
        }
        if digit_start == position || position == bytes.len() {
            return Err("图床期限无效".into());
        }
        let amount = input[digit_start..position]
            .parse::<i64>()
            .map_err(|_| "图床期限无效")?;
        let unit = match bytes[position] {
            b'w' => 604800,
            b'd' => 86400,
            b'h' => 3600,
            b'm' => 60,
            b's' => 1,
            _ => return Err("图床期限无效".into()),
        };
        if amount == 0 || unit >= previous {
            return Err("图床期限无效".into());
        }
        total = total
            .checked_add(amount.checked_mul(unit).ok_or("图床期限无效")?)
            .ok_or("图床期限无效")?;
        if total > 315_537_897_599 {
            return Err("图床期限无效".into());
        }
        previous = unit;
        position += 1;
    }
    Ok(total)
}

/// 解析 v2 组响应中的有序存储编号，并保留首个合法去重值。
fn parse_storage_metadata(payload: &Value) -> Result<(Vec<i64>, Option<i64>), String> {
    let data = payload
        .get("data")
        .and_then(Value::as_object)
        .ok_or_else(|| "v2 图床存储查询失败".to_string())?;
    let group_options = data
        .get("group")
        .and_then(Value::as_object)
        .and_then(|group| group.get("options"))
        .and_then(Value::as_object)
        .ok_or_else(|| "v2 图床存储查询失败".to_string())?;
    let file_expire_seconds = group_options
        .get("file_expire_seconds")
        .filter(|value| !value.is_null())
        .map(|value| {
            value
                .as_i64()
                .filter(|seconds| *seconds >= 0)
                .ok_or_else(|| "v2 图床存储查询失败".to_string())
        })
        .transpose()?;
    let storages = data
        .get("storages")
        .and_then(Value::as_array)
        .ok_or_else(|| "v2 图床存储查询失败".to_string())?;
    let mut ids = Vec::new();
    for entry in storages {
        let id = entry
            .get("id")
            .and_then(Value::as_i64)
            .filter(|id| *id > 0)
            .ok_or_else(|| "v2 图床存储查询失败".to_string())?;
        if !ids.contains(&id) {
            ids.push(id);
        }
    }
    if ids.is_empty() {
        return Err("v2 图床没有可用存储".into());
    }
    Ok((ids, file_expire_seconds))
}

/// 解析 v2 组响应中的存储编号列表。
#[cfg(test)]
fn parse_storage_ids(payload: &Value) -> Result<Vec<i64>, String> {
    parse_storage_metadata(payload).map(|(ids, _)| ids)
}

#[derive(Clone, Copy)]
struct StorageInfo {
    storage_id: i64,
    file_expire_seconds: Option<i64>,
}

/// 从本机缓存读取或查询 v2 组的首个可用存储编号。
fn discover_storage(provider: &str, token: &str) -> Result<StorageInfo, String> {
    let Some(local) = std::env::var_os("LOCALAPPDATA").map(PathBuf::from) else {
        return parse_storage_metadata(&fetch_storage_group(provider, token)?).map(
            |(ids, file_expire_seconds)| StorageInfo {
                storage_id: ids[0],
                file_expire_seconds,
            },
        );
    };
    let root = local.join("2RPM/image_host");
    discover_storage_at(provider, token, &root)
}

/// 按站点及凭证隔离存储元数据缓存，过期后刷新组接口。
fn discover_storage_at(provider: &str, token: &str, root: &Path) -> Result<StorageInfo, String> {
    discover_storage_with(provider, token, root, || {
        fetch_storage_group(provider, token)
    })
}

/// 加载或排他生成存储缓存的 128 位密钥。
fn storage_cache_key(root: &Path) -> Result<(u64, u64), String> {
    fs::create_dir_all(root).map_err(|_| "v2 图床存储缓存不可用")?;
    let path = root.join(".storage-key");
    let existing = fs::OpenOptions::new().read(true).open(&path);
    let key = match existing {
        Ok(mut file) => {
            let mut bytes = [0u8; 17];
            let count = file.read(&mut bytes).map_err(|_| "v2 图床存储缓存不可用")?;
            if count != 16 {
                return Err("v2 图床存储缓存不可用".into());
            }
            bytes[..16].try_into().unwrap()
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            let mut bytes = [0u8; 16];
            fill_random(&mut bytes)?;
            match fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&path)
            {
                Ok(mut file) => {
                    file.write_all(&bytes)
                        .map_err(|_| "v2 图床存储缓存不可用")?;
                    bytes
                }
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                    return storage_cache_key(root);
                }
                Err(_) => return Err("v2 图床存储缓存不可用".into()),
            }
        }
        Err(_) => return Err("v2 图床存储缓存不可用".into()),
    };
    Ok((
        u64::from_le_bytes(key[..8].try_into().unwrap()),
        u64::from_le_bytes(key[8..].try_into().unwrap()),
    ))
}

/// 通过系统随机源生成缓存密钥材料。
#[cfg(windows)]
fn fill_random(bytes: &mut [u8]) -> Result<(), String> {
    #[link(name = "bcrypt")]
    unsafe extern "system" {
        fn BCryptGenRandom(
            algorithm: *mut std::ffi::c_void,
            buffer: *mut u8,
            length: u32,
            flags: u32,
        ) -> i32;
    }
    let status = unsafe {
        BCryptGenRandom(
            std::ptr::null_mut(),
            bytes.as_mut_ptr(),
            bytes.len() as u32,
            2,
        )
    };
    if status < 0 {
        return Err("v2 图床存储缓存不可用".into());
    }
    Ok(())
}

/// 通过系统随机源生成缓存密钥材料。
#[cfg(not(windows))]
fn fill_random(bytes: &mut [u8]) -> Result<(), String> {
    fs::File::open("/dev/urandom")
        .and_then(|mut file| file.read_exact(bytes))
        .map_err(|_| "v2 图床存储缓存不可用".into())
}

/// 通过可注入查询函数加载缓存或更新组存储快照。
fn discover_storage_with<F>(
    provider: &str,
    token: &str,
    root: &Path,
    fetch: F,
) -> Result<StorageInfo, String>
where
    F: FnOnce() -> Result<Value, String>,
{
    use std::hash::{Hash, Hasher};
    if !matches!(provider, "beeimg_cn" | "boltp") {
        return Err("v2 图床提供方无效".into());
    }
    let (key0, key1) = match storage_cache_key(root) {
        Ok(key) => key,
        Err(_) => {
            let (ids, file_expire_seconds) = parse_storage_metadata(&fetch()?)?;
            return Ok(StorageInfo {
                storage_id: ids[0],
                file_expire_seconds,
            });
        }
    };
    #[allow(deprecated)]
    let mut identity = std::hash::SipHasher::new_with_keys(key0, key1);
    provider.hash(&mut identity);
    token.hash(&mut identity);
    let path = root.join(format!("{provider}-{:016x}.json", identity.finish()));
    let now = chrono::Utc::now().timestamp();
    let cached_body = fs::File::open(&path).ok().and_then(|file| {
        let mut body = Vec::new();
        file.take(64 * 1024 + 1).read_to_end(&mut body).ok()?;
        (body.len() <= 64 * 1024).then_some(body)
    });
    if let Some(body) = cached_body
        && let Ok(cache) = serde_json::from_slice::<Value>(&body)
    {
        let fetched = cache
            .get("fetched_at")
            .and_then(Value::as_i64)
            .unwrap_or(-1);
        if cache.get("provider").and_then(Value::as_str) == Some(provider)
            && now >= fetched
            && now - fetched < 86_400
            && let Ok((ids, file_expire_seconds)) = parse_storage_metadata(&cache)
        {
            return Ok(StorageInfo {
                storage_id: ids[0],
                file_expire_seconds,
            });
        }
    }
    let payload = fetch()?;
    let (ids, file_expire_seconds) = parse_storage_metadata(&payload)?;
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let file_expire_seconds_json =
        file_expire_seconds.map_or(Value::Null, |seconds| json!(seconds));
    let cache = json!({"provider":provider,"fetched_at":now,"data":{"group":{"options":{"file_expire_seconds":file_expire_seconds_json}},"storages":ids.iter().map(|id|json!({"id":id})).collect::<Vec<_>>()}});
    if let Ok(bytes) = serde_json::to_vec(&cache) {
        let _ = fs::write(path, bytes);
    }
    Ok(StorageInfo {
        storage_id: ids[0],
        file_expire_seconds,
    })
}

/// 请求指定 v2 站点的组接口，不读取账号资料。
fn fetch_storage_group(provider: &str, token: &str) -> Result<Value, String> {
    let endpoint = if provider == "beeimg_cn" {
        "https://www.beeimg.cn/api/v2/group"
    } else {
        "https://www.boltp.com/api/v2/group"
    };
    let client = reqwest::blocking::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(20))
        .build()
        .map_err(|_| "v2 图床存储查询失败".to_string())?;
    let mut request = client.get(endpoint);
    if !token.is_empty() {
        request = request.bearer_auth(token);
    }
    let response = request
        .send()
        .map_err(|_| "v2 图床存储查询失败".to_string())?;
    if !response.status().is_success() {
        return Err("v2 图床存储查询失败".into());
    }
    let body = response
        .bytes()
        .map_err(|_| "v2 图床存储查询失败".to_string())?;
    if body.len() > 1024 * 1024 {
        return Err("v2 图床存储响应超限".into());
    }
    serde_json::from_slice(&body).map_err(|_| "v2 图床存储查询失败".to_string())
}

/// 验证截图配置中的目标列表结构。
pub fn validate(config: &Value) -> Result<(), String> {
    let Some(section) = config.pointer("/push/screenshot") else {
        return Ok(());
    };
    if let Some(targets) = section.get("targets") {
        if !targets.is_array() {
            return Err("screenshot.targets 必须是数组".into());
        }
        for target in targets.as_array().unwrap() {
            let provider = target.get("provider").and_then(Value::as_str).unwrap_or("");
            let name = target.get("target").and_then(Value::as_str).unwrap_or("");
            if !matches!(provider, "adb" | "window") || name.is_empty() {
                return Err("截图目标必须包含 provider 和 target".into());
            }
            if provider == "window" {
                parse_window_target(name)?;
            } else if has_window_marker_candidate(name) {
                return Err("ADB 序列号无效".into());
            }
        }
    }
    if let Some(hosts) = section.get("image_host") {
        let entries = hosts
            .as_array()
            .ok_or_else(|| "screenshot.image_host 必须是数组".to_string())?;
        for host in entries {
            validate_upload_host(host)?;
        }
    }
    Ok(())
}

/// 验证上传项的供应商、凭证及静态选项。
fn validate_upload_host(host: &Value) -> Result<(), String> {
    let provider = host
        .get("provider")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    if !providers().contains(&provider.as_str()) {
        return Err("图床提供方未支持".into());
    }
    let options = host.get("options");
    if options.is_some_and(|value| !value.is_object()) {
        return Err("图床 options 必须是映射".into());
    }
    let options = options.and_then(Value::as_object);
    if provider == "superbed"
        && host
            .get("token")
            .and_then(Value::as_str)
            .is_none_or(str::is_empty)
    {
        return Err("superbed 需要 token".into());
    }
    if let Some(expiration) = host.get("expiration") {
        let expression = expiration.as_str().ok_or("图床期限无效")?;
        parse_expiration(expression)?;
        if options.and_then(|opts| opts.get("expired_at")).is_some() {
            return Err("不能同时指定 expiration 和 expired_at".into());
        }
    }
    Ok(())
}

/// 捕获配置的目标并返回通知模板可使用的截图变量。
pub fn prepare(config: &Value, root: &Path, event: &str, refs: &[String]) -> Value {
    let mut variables = serde_json::Map::new();
    let hosts = config
        .pointer("/push/screenshot/image_host")
        .and_then(Value::as_array);
    let mut aggregate = Vec::new();
    if let Some(items) = config
        .pointer("/push/screenshot/targets")
        .and_then(Value::as_array)
    {
        for (index, item) in items.iter().enumerate() {
            let name = item
                .get("out")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .unwrap_or_else(|| format!("screenshot_{}", index + 1));
            if !refs.iter().any(|key| key == "screenshot" || key == &name) {
                continue;
            }
            let source = item.get("provider").and_then(Value::as_str).unwrap_or("");
            let target = item.get("target").and_then(Value::as_str).unwrap_or("");
            let keep = config["push"]["screenshot"]["retention"]["enabled"] == true;
            let hosts = hosts.filter(|list| !list.is_empty());
            let markdown = if keep || hosts.is_some() {
                let captured = match source {
                    "adb" => capture_adb(target, "jpeg"),
                    "window" => capture_window(target, "jpeg"),
                    _ => Err("截图来源无效".into()),
                };
                match captured {
                    Ok(bytes) => {
                        let failed = keep && save_retained(root, event, index, &bytes).is_err();
                        if failed {
                            eprintln!("自动截图保存失败");
                        }
                        if let Some(list) = hosts {
                            upload_with_fallback(list, bytes, &format!("{name}.jpg"))
                                .map(|url| format!("![{name}]({url})"))
                                .unwrap_or_else(|_| "截图上传失败".into())
                        } else if failed {
                            "自动截图保存失败".into()
                        } else {
                            "截图已保存在本地".into()
                        }
                    }
                    Err(_) => "截图失败，请检查目标".into(),
                }
            } else {
                String::new()
            };
            if !markdown.is_empty() {
                aggregate.push(markdown.clone());
            }
            variables.insert(name, json!(markdown));
        }
    }
    variables.insert("screenshot".into(), Value::String(aggregate.join("\n")));
    Value::Object(variables)
}

/// 使用时间、进程和目标序号避免不同任务互相覆盖。
fn save_retained(root: &Path, event: &str, index: usize, bytes: &[u8]) -> Result<(), String> {
    if !matches!(
        event,
        "on_end" | "on_wait_timeout" | "on_timeout" | "on_external"
    ) {
        return Err("截图事件无效".into());
    }
    let now = chrono::Local::now();
    let folder = root
        .join("screenshot/v5")
        .join(now.format("%Y_%m_%d").to_string());
    fs::create_dir_all(&folder).map_err(|_| "不能创建截图目录")?;
    let name = format!(
        "2RPM_{event}_{}_{}_{:02}.jpg",
        now.format("%H%M%S%3f"),
        std::process::id(),
        index + 1
    );
    save_new_file(&folder.join(name), bytes)
}

/// 从标题精确匹配的窗口捕获 PNG，并编码为请求格式。
pub fn capture_window(title: &str, format: &str) -> Result<Vec<u8>, String> {
    let target = parse_window_target(title)?;
    #[cfg(windows)]
    {
        windows_capture::capture(&target, format)
    }
    #[cfg(not(windows))]
    {
        let _ = (target, format);
        Err("窗口截图仅支持 Windows".into())
    }
}

/// 列出当前可见且具有标题的顶层窗口。
pub fn list_windows() -> Vec<String> {
    #[cfg(windows)]
    {
        windows_capture::list_titles()
    }
    #[cfg(not(windows))]
    {
        Vec::new()
    }
}

/// 执行 screenshot 子命令，返回标准进程退出码。
pub fn cli(args: &[String], program_dir: &Path) -> i32 {
    let options = match parse_cli_args(args) {
        Ok(value) => value,
        Err(error) => {
            eprintln!("{error}");
            return 2;
        }
    };
    match run_cli(options, program_dir) {
        Ok(()) => 0,
        Err(message) => {
            eprintln!("{message}");
            1
        }
    }
}

/// 捕获 ADB 屏幕图像并按请求格式编码。
pub fn capture_adb(serial: &str, format: &str) -> Result<Vec<u8>, String> {
    if serial.trim().is_empty() || serial.chars().any(char::is_whitespace) {
        return Err("ADB 序列号无效".into());
    }
    let address = "127.0.0.1:5037".parse().unwrap();
    if format == "raw" {
        let raw = read_adb_response(address, serial, false)?;
        let (width, height, pixels) = parse_adb_raw(&raw)?;
        let image = image::RgbaImage::from_raw(width, height, pixels.to_vec())
            .ok_or_else(|| "ADB raw 像素数据无效".to_string())?;
        return encode_dynamic(DynamicImage::ImageRgba8(image), format);
    }
    let png = read_adb_png(address, serial)?;
    encode(&png, format)
}

/// 从已运行的 ADB Server 获取屏幕 PNG，不启动外部进程或服务。
fn read_adb_png(address: SocketAddr, serial: &str) -> Result<Vec<u8>, String> {
    read_adb_response(address, serial, true)
}

/// 从已有 ADB Server 获取 screencap PNG 或 raw 响应。
fn read_adb_response(address: SocketAddr, serial: &str, png: bool) -> Result<Vec<u8>, String> {
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(5))
        .map_err(|_| "无法连接已有本机 ADB Server".to_string())?;
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .map_err(|_| "ADB 连接失败".to_string())?;
    stream
        .set_write_timeout(Some(Duration::from_secs(5)))
        .map_err(|_| "ADB 连接失败".to_string())?;
    adb_request(&mut stream, &format!("host:transport:{serial}"))?;
    adb_request(
        &mut stream,
        if png {
            "exec:screencap -p"
        } else {
            "exec:screencap"
        },
    )?;
    let mut png = Vec::new();
    let mut buffer = [0u8; 32768];
    loop {
        let count = stream
            .read(&mut buffer)
            .map_err(|_| "ADB 截图响应读取失败".to_string())?;
        if count == 0 {
            break;
        }
        if png.len() + count > 64 * 1024 * 1024 {
            return Err("ADB 截图响应超限".into());
        }
        png.extend_from_slice(&buffer[..count]);
    }
    Ok(png)
}

/// 解析 adb screencap raw 响应，仅接受 RGBA_8888 和完整像素缓冲区。
fn parse_adb_raw(data: &[u8]) -> Result<(u32, u32, &[u8]), String> {
    if data.len() < 12 {
        return Err("ADB raw 图像头无效".into());
    }
    let width = u32::from_le_bytes(data[0..4].try_into().unwrap());
    let height = u32::from_le_bytes(data[4..8].try_into().unwrap());
    let format = u32::from_le_bytes(data[8..12].try_into().unwrap());
    let pixels = (width as u64) * (height as u64);
    if width == 0 || height == 0 || pixels > 89_478_485 || format != 1 {
        return Err("ADB raw 图像头无效".into());
    }
    let pixel_bytes = usize::try_from(pixels * 4).map_err(|_| "ADB raw 图像超限")?;
    for offset in [12usize, 16] {
        if data.len() == offset + pixel_bytes {
            return Ok((width, height, &data[offset..]));
        }
    }
    Err("ADB raw 像素数据长度无效".into())
}

/// 发送 ADB 长度前缀命令并核对 OKAY 状态。
fn adb_request(stream: &mut TcpStream, request: &str) -> Result<(), String> {
    if request.len() > 0xffff {
        return Err("ADB 命令过长".into());
    }
    write!(stream, "{:04x}{request}", request.len()).map_err(|_| "ADB 命令发送失败".to_string())?;
    stream.flush().map_err(|_| "ADB 命令发送失败".to_string())?;
    let mut status = [0u8; 4];
    stream
        .read_exact(&mut status)
        .map_err(|_| "ADB 协议响应无效".to_string())?;
    match &status {
        b"OKAY" => Ok(()),
        b"FAIL" => Err("ADB 设备通信失败".into()),
        _ => Err("ADB 协议响应无效".into()),
    }
}

/// 解码 PNG 并输出 png、jpeg 或 webp 数据。
pub fn encode(png: &[u8], format: &str) -> Result<Vec<u8>, String> {
    let image = image::load_from_memory_with_format(png, ImageFormat::Png)
        .map_err(|_| "图像数据无效".to_string())?;
    encode_dynamic(image, format)
}

/// 将已解码图像编码为指定格式，包括带固定头部的 2RAW。
fn encode_dynamic(image: DynamicImage, format: &str) -> Result<Vec<u8>, String> {
    if format == "raw" {
        let rgba = image.to_rgba8();
        let (width, height) = rgba.dimensions();
        let mut bytes = Vec::with_capacity(20 + rgba.len());
        bytes.extend_from_slice(b"2RAW");
        bytes.extend_from_slice(&1u32.to_le_bytes());
        bytes.extend_from_slice(&width.to_le_bytes());
        bytes.extend_from_slice(&height.to_le_bytes());
        bytes.extend_from_slice(&1u32.to_le_bytes());
        bytes.extend_from_slice(rgba.as_raw());
        return Ok(bytes);
    }
    let mut output = Cursor::new(Vec::new());
    let (converted, codec) = match format {
        "png" => (image, ImageFormat::Png),
        "jpeg" | "jpg" => (DynamicImage::ImageRgb8(image.to_rgb8()), ImageFormat::Jpeg),
        "webp" => (image, ImageFormat::WebP),
        _ => return Err("不支持的图像格式".into()),
    };
    converted
        .write_to(&mut output, codec)
        .map_err(|_| "图像编码失败".to_string())?;
    Ok(output.into_inner())
}

/// 上传图像到 catbox.moe 并返回服务端 URL。
pub fn upload_catbox(bytes: Vec<u8>, filename: &str) -> Result<String, String> {
    upload(&json!({"provider":"catbox"}), bytes, filename)
}

/// 返回已实现的图床提供方名称。
pub fn providers() -> Vec<&'static str> {
    vec![
        "catbox",
        "wmimg",
        "beeimg",
        "beeimg_cn",
        "boltp",
        "superbed",
    ]
}

/// 上传至配置指定的图床，并按该服务响应契约校验图片直链。
pub fn upload(host: &Value, bytes: Vec<u8>, filename: &str) -> Result<String, String> {
    validate_upload_host(host)?;
    validate_upload_input(&bytes, filename)?;
    let provider = host
        .get("provider")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    let token = resolve_token(host.get("token"))?;
    let options = host.get("options").and_then(Value::as_object);
    let empty_options = serde_json::Map::new();
    let options = options.unwrap_or(&empty_options);
    let discovered_storage = if matches!(provider.as_str(), "beeimg_cn" | "boltp")
        && options
            .get("storage_id")
            .and_then(Value::as_i64)
            .is_none_or(|id| id < 1)
    {
        Some(discover_storage(&provider, &token)?)
    } else {
        None
    };
    let expired_at = if let Some(value) = host.get("expiration") {
        let requested_seconds = parse_expiration(value.as_str().ok_or("图床期限无效")?)?;
        let group_limit = discovered_storage
            .and_then(|storage| storage.file_expire_seconds)
            .filter(|seconds| *seconds > 0);
        let seconds = group_limit.map_or(requested_seconds, |limit| requested_seconds.min(limit));
        let deadline = chrono::Local::now()
            .checked_add_signed(chrono::Duration::seconds(seconds))
            .ok_or("图床期限超出支持范围")?;
        Some(deadline.format("%Y-%m-%d %H:%M:%S").to_string())
    } else {
        None
    };
    let permission = option_i64(options, "permission").unwrap_or(1);
    let mut data = Vec::<(String, String)>::new();
    let (endpoint, field, auth_header) =
        match provider.as_str() {
            "catbox" => {
                if permission != 1 {
                    return Err("catbox 仅支持公开权限".into());
                }
                if !options.is_empty() {
                    return Err("catbox 不支持这些 options".into());
                }
                data.push(("reqtype".into(), "fileupload".into()));
                if !token.is_empty() {
                    data.push(("userhash".into(), token.clone()));
                }
                ("https://catbox.moe/user/api.php", "fileToUpload", None)
            }
            "beeimg" => {
                if permission != 1
                    || options
                        .keys()
                        .any(|key| key != "permission" && key != "albumid")
                {
                    return Err("beeimg options 不受支持".into());
                }
                data.push(("privacy".into(), "public".into()));
                if !token.is_empty() {
                    data.push(("apikey".into(), token.clone()));
                }
                if let Some(album) = options.get("albumid") {
                    let album = album.as_str().ok_or("beeimg albumid 无效")?;
                    if !matches!(album.len(), 5 | 9) || token.is_empty() {
                        return Err("beeimg albumid 需要有效凭证".into());
                    }
                    data.push(("albumid".into(), album.to_owned()));
                }
                ("https://beeimg.com/api/upload/file/json/", "file", None)
            }
            "wmimg" => {
                if !matches!(permission, 0 | 1)
                    || options.keys().any(|key| {
                        !matches!(key.as_str(), "permission" | "album_id" | "strategy_id")
                    })
                {
                    return Err("wmimg options 无效或不受支持".into());
                }
                data.push(("permission".into(), permission.to_string()));
                if let Some(date) = &expired_at {
                    data.push(("expired_at".into(), date.clone()));
                }
                for key in ["album_id", "strategy_id"] {
                    if let Some(value) = options.get(key) {
                        data.push((
                            key.into(),
                            value
                                .as_i64()
                                .filter(|v| *v >= 0)
                                .ok_or("wmimg ID 必须为非负整数")?
                                .to_string(),
                        ));
                    }
                }
                (
                    "https://wmimg.com/api/v1/upload",
                    "file",
                    if token.is_empty() {
                        None
                    } else {
                        Some(("Authorization", format!("Bearer {token}")))
                    },
                )
            }
            "superbed" => {
                if token.is_empty() || !matches!(permission, 1) {
                    return Err("superbed 需要凭证并仅支持公开权限".into());
                }
                let version = options
                    .get("api_version")
                    .and_then(Value::as_str)
                    .unwrap_or("v1");
                if version == "v1" {
                    if options.keys().any(|key| {
                        !matches!(key.as_str(), "permission" | "api_version" | "folder_id")
                    }) {
                        return Err("superbed v1 options 无效".into());
                    }
                    if let Some(folder) = options.get("folder_id") {
                        data.push((
                            "folder_id".into(),
                            folder
                                .as_str()
                                .filter(|s| !s.is_empty())
                                .ok_or("superbed folder_id 无效")?
                                .to_owned(),
                        ));
                    }
                    (
                        "https://api.superbed.cc/api/v1/upload/",
                        "files",
                        Some(("X-API-Key", token.clone())),
                    )
                } else if version == "legacy" {
                    if options.keys().any(|key| {
                        !matches!(key.as_str(), "permission" | "api_version" | "categories")
                    }) {
                        return Err("superbed legacy options 无效".into());
                    }
                    data.push(("token".into(), token.clone()));
                    if let Some(categories) = options.get("categories") {
                        data.push((
                            "categories".into(),
                            categories
                                .as_str()
                                .ok_or("superbed categories 无效")?
                                .to_owned(),
                        ));
                    }
                    ("https://api.superbed.cc/upload", "file", None)
                } else {
                    return Err("superbed api_version 仅支持 v1 或 legacy".into());
                }
            }
            "beeimg_cn" | "boltp" => {
                if !matches!(permission, 0 | 1)
                    || options.keys().any(|key| {
                        !matches!(key.as_str(), "permission" | "storage_id" | "album_id")
                    })
                {
                    return Err("v2 图床 options 无效".into());
                }
                let storage = options
                    .get("storage_id")
                    .and_then(Value::as_i64)
                    .filter(|id| *id > 0)
                    .or(discovered_storage.map(|storage| storage.storage_id))
                    .ok_or("v2 图床存储选择失败")?;
                data.push(("storage_id".into(), storage.to_string()));
                data.push(("is_public".into(), permission.to_string()));
                if let Some(date) = &expired_at {
                    data.push(("expired_at".into(), date.clone()));
                }
                if let Some(album) = options.get("album_id") {
                    data.push((
                        "album_id".into(),
                        album.as_i64().ok_or("v2 图床 album_id 无效")?.to_string(),
                    ));
                }
                let base = if provider == "beeimg_cn" {
                    "https://www.beeimg.cn/api/v2/upload"
                } else {
                    "https://www.boltp.com/api/v2/upload"
                };
                (
                    base,
                    "file",
                    if token.is_empty() {
                        None
                    } else {
                        Some(("Authorization", format!("Bearer {token}")))
                    },
                )
            }
            _ => return Err("图床提供方未支持".into()),
        };
    let endpoints = if provider == "superbed" {
        vec![
            endpoint.to_string(),
            endpoint.replace("api.superbed.cc", "api.superbed.cn"),
        ]
    } else {
        vec![endpoint.to_string()]
    };
    let mut last_error = "图床上传失败".to_string();
    for endpoint in endpoints {
        match post_with_recovery(
            &provider,
            &mut data,
            |fields| {
                post_multipart(
                    &endpoint,
                    field,
                    filename,
                    bytes.clone(),
                    fields,
                    auth_header.clone(),
                )
            },
            || fetch_storage_group(&provider, &token),
        ) {
            Ok(url) => return Ok(url),
            Err(error) => last_error = error,
        }
    }
    Err(last_error)
}

/// 仅对明确拒绝存储的响应刷新组信息，保留原有权限和截止时间。
fn post_with_recovery(
    provider: &str,
    fields: &mut [(String, String)],
    mut post: impl FnMut(&[(String, String)]) -> Result<(u16, String), String>,
    refresh: impl FnOnce() -> Result<Value, String>,
) -> Result<String, String> {
    let (status, text) = post(fields)?;
    let text = text.trim_start_matches('\u{feff}');
    if matches!(provider, "beeimg_cn" | "boltp")
        && status == 200
        && let Ok(payload) = serde_json::from_str::<Value>(text)
        && payload["status"] == "error"
        && payload["message"] == "不存在的储存驱动"
    {
        let (_, rejected) = fields
            .iter_mut()
            .find(|(key, _)| key == "storage_id")
            .ok_or("缺少存储编号")?;
        let (ids, limit) = parse_storage_metadata(&refresh()?)?;
        let next = ids
            .into_iter()
            .find(|id| id.to_string() != *rejected)
            .ok_or("v2 图床没有其他可用存储")?;
        *rejected = next.to_string();
        if let Some(seconds) = limit.filter(|s| *s > 0)
            && let Some((_, deadline)) = fields.iter_mut().find(|(key, _)| key == "expired_at")
            && let Some(interval) = chrono::Duration::try_seconds(seconds)
            && let Some(max) = chrono::Local::now().checked_add_signed(interval)
        {
            let max = max.format("%Y-%m-%d %H:%M:%S").to_string();
            if max < *deadline {
                *deadline = max;
            }
        }
        let (_, retry) = post(fields)?;
        return response_url(provider, retry.trim_start_matches('\u{feff}'));
    }
    response_url(provider, text)
}

/// 依配置顺序尝试多个图床，成功后立即返回首个校验通过的链接。
pub fn upload_with_fallback(
    hosts: &[Value],
    bytes: Vec<u8>,
    filename: &str,
) -> Result<String, String> {
    upload_chain_with(hosts, |host| upload(host, bytes.to_vec(), filename))
}

/// 以可注入尝试器执行顺序回退，供无网络单元测试验证调度。
fn upload_chain_with<F>(hosts: &[Value], mut attempt: F) -> Result<String, String>
where
    F: FnMut(&Value) -> Result<String, String>,
{
    let mut last_error = "图床上传失败".to_string();
    for host in hosts {
        match attempt(host) {
            Ok(url) => return Ok(url),
            Err(error) => last_error = error,
        }
    }
    Err(last_error)
}

/// 解析 --upload 的 YAML 图床映射，接受以顶层分号分隔的多项。
fn parse_inline_hosts(text: &str) -> Result<Vec<Value>, String> {
    let mut hosts = Vec::new();
    let mut start = 0usize;
    let mut braces = 0i32;
    let mut brackets = 0i32;
    let mut quote = None;
    let chars: Vec<char> = text.chars().collect();
    let mut index = 0usize;
    while index < chars.len() {
        let ch = chars[index];
        if let Some(mark) = quote {
            if ch == '\\' && mark == '"' {
                if index + 1 >= chars.len() {
                    return Err("--upload YAML 语法无效".into());
                }
                index += 2;
                continue;
            }
            if ch == '\'' && mark == '\'' && chars.get(index + 1) == Some(&'\'') {
                index += 2;
                continue;
            }
            if ch == mark {
                quote = None;
            }
            index += 1;
            continue;
        }
        if ch == '#'
            && (index == 0
                || chars[index - 1].is_whitespace()
                || matches!(chars[index - 1], '{' | '[' | ',' | ':'))
        {
            index += 1;
            while index < chars.len()
                && !matches!(
                    chars[index],
                    '\r' | '\n' | '\u{0085}' | '\u{2028}' | '\u{2029}'
                )
            {
                index += 1;
            }
            continue;
        }
        match ch {
            '"' | '\'' => quote = Some(ch),
            '{' => braces += 1,
            '}' => {
                braces -= 1;
                if braces < 0 {
                    return Err("--upload YAML 语法无效".into());
                }
            }
            '[' => brackets += 1,
            ']' => {
                brackets -= 1;
                if brackets < 0 {
                    return Err("--upload YAML 语法无效".into());
                }
            }
            ';' if braces == 0 && brackets == 0 => {
                let item: String = chars[start..index].iter().collect();
                hosts.push(parse_inline_host(&item)?);
                start = index + 1;
            }
            _ => (),
        }
        index += 1;
    }
    if quote.is_some() || braces != 0 || brackets != 0 {
        return Err("--upload YAML 语法无效".into());
    }
    let item: String = chars[start..].iter().collect();
    hosts.push(parse_inline_host(&item)?);
    Ok(hosts)
}

/// 解析并验证单个 YAML 图床映射。
fn parse_inline_host(item: &str) -> Result<Value, String> {
    if item.trim().is_empty() {
        return Err("--upload 不接受空图床项".into());
    }
    let source = if item.trim_start().starts_with('{') {
        item.to_owned()
    } else {
        format!("{{{item}}}")
    };
    let host: Value =
        oneyaml::from_str(&source).map_err(|_| "--upload YAML 语法无效".to_string())?;
    if !host.is_object() {
        return Err("--upload 每项必须是图床映射".into());
    }
    let provider = host
        .get("provider")
        .and_then(Value::as_str)
        .ok_or("--upload 缺少 provider")?
        .trim()
        .to_ascii_lowercase();
    if !providers().contains(&provider.as_str()) {
        return Err("--upload 图床提供方未支持".into());
    }
    let mut host = host;
    host["provider"] = Value::String(provider);
    validate_upload_host(&host)?;
    if host
        .get("options")
        .is_some_and(|options| !options.is_object())
    {
        return Err("--upload options 必须是映射".into());
    }
    let needs_token = matches!(host["provider"].as_str(), Some("superbed"));
    if needs_token
        && host
            .get("token")
            .and_then(Value::as_str)
            .is_none_or(str::is_empty)
    {
        return Err("--upload 此图床必须提供 token".into());
    }
    if let Some(token) = host.get("token") {
        let token = token.as_str().ok_or("--upload token 必须是字符串")?;
        if token.is_empty() {
            return Err("--upload token 不能为空".into());
        }
        if token.contains("${")
            && !(token.starts_with("${")
                && token.ends_with('}')
                && token[2..token.len() - 1].chars().enumerate().all(|(i, c)| {
                    c == '_' || c.is_ascii_alphabetic() || (i > 0 && c.is_ascii_digit())
                }))
        {
            return Err("--upload 环境变量引用无效".into());
        }
    }
    if !matches!(host["provider"].as_str(), Some("catbox" | "beeimg"))
        && host
            .get("token")
            .and_then(Value::as_str)
            .is_none_or(str::is_empty)
    {
        return Err("--upload 此图床必须提供 token".into());
    }
    Ok(host)
}

/// 校验图片文件名和非空载荷后再构造网络请求。
fn validate_upload_input(bytes: &[u8], filename: &str) -> Result<(), String> {
    if bytes.is_empty()
        || filename.is_empty()
        || filename == "."
        || filename == ".."
        || filename
            .chars()
            .any(|c| c.is_control() || "<>:\"/\\|?*".contains(c))
    {
        return Err("图片数据或文件名无效".into());
    }
    mime_for(filename)?;
    Ok(())
}

/// 解析非布尔整数图床选项。
fn option_i64(options: &serde_json::Map<String, Value>, name: &str) -> Option<i64> {
    options.get(name).and_then(Value::as_i64)
}

/// 按图片文件扩展名返回固定 multipart MIME 类型。
fn mime_for(filename: &str) -> Result<&'static str, String> {
    match filename
        .rsplit_once('.')
        .map(|(_, suffix)| suffix.to_ascii_lowercase())
        .as_deref()
    {
        Some("png") => Ok("image/png"),
        Some("jpg" | "jpeg") => Ok("image/jpeg"),
        Some("webp") => Ok("image/webp"),
        _ => Err("图像文件扩展名无效".into()),
    }
}

/// 发送不跟随重定向的单次 multipart POST，并返回有大小上限的正文。
fn post_multipart(
    endpoint: &str,
    file_field: &str,
    filename: &str,
    bytes: Vec<u8>,
    data: &[(String, String)],
    header: Option<(&str, String)>,
) -> Result<(u16, String), String> {
    let mime = mime_for(filename)?;
    let part = reqwest::blocking::multipart::Part::bytes(bytes)
        .file_name(filename.to_owned())
        .mime_str(mime)
        .map_err(|_| "上传数据无效".to_string())?;
    let mut form = reqwest::blocking::multipart::Form::new().part(file_field.to_owned(), part);
    for (key, value) in data {
        form = form.text(key.clone(), value.clone());
    }
    let mut request = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(20))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "图床请求初始化失败".to_string())?
        .post(endpoint)
        .multipart(form);
    if let Some((name, value)) = header {
        request = request.header(name, value);
    }
    let response = request.send().map_err(|_| "图床上传失败".to_string())?;
    if response.status().is_redirection() {
        return Err("图床重定向响应被拒绝".into());
    }
    if !response.status().is_success() {
        return Err("图床上传失败".into());
    }
    let status = response.status().as_u16();
    let mut bytes = Vec::new();
    response
        .take(1024 * 1024 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "图床响应读取失败".to_string())?;
    if bytes.len() > 1024 * 1024 {
        return Err("图床响应超限".into());
    }
    String::from_utf8(bytes)
        .map(|text| (status, text))
        .map_err(|_| "图床响应格式无效".into())
}

/// 按提供方响应结构提取并验证 HTTP 图片链接。
fn response_url(provider: &str, text: &str) -> Result<String, String> {
    if provider == "catbox" {
        return validate_image_url(text);
    }
    let value: Value = serde_json::from_str(text).map_err(|_| "图床响应 JSON 无效".to_string())?;
    let url = match provider {
        "beeimg" if value.pointer("/files/status").and_then(Value::as_str) == Some("Success") => {
            value.pointer("/files/url")
        }
        "wmimg" if value.get("status").and_then(Value::as_bool) == Some(true) => {
            value.pointer("/data/links/url")
        }
        "superbed"
            if value.get("success").and_then(Value::as_bool) == Some(true)
                && value.get("total").and_then(Value::as_u64) == Some(1)
                && value.get("succeed").and_then(Value::as_u64) == Some(1)
                && value.get("failed").and_then(Value::as_u64) == Some(0) =>
        {
            value.pointer("/files/0/url")
        }
        "superbed" if value.get("err").and_then(Value::as_i64) == Some(0) => value.get("url"),
        "beeimg_cn" | "boltp" if value.get("status").and_then(Value::as_str) == Some("success") => {
            value.pointer("/data/public_url")
        }
        _ => return Err("图床拒绝上传或响应结构无效".into()),
    }
    .and_then(Value::as_str)
    .ok_or_else(|| "图床响应缺少图片链接".to_string())?;
    validate_image_url(url)
}

/// 校验 HTTP(S) 链接语法，拒绝用户信息和控制字符。
fn validate_image_url(value: &str) -> Result<String, String> {
    let value = value
        .trim_matches(|c: char| matches!(c, ' ' | '\t' | '\r' | '\n' | '\u{000b}' | '\u{000c}'));
    if value
        .chars()
        .any(|c| c.is_control() || c.is_whitespace() || "<>\\\"".contains(c))
    {
        return Err("图床返回的图片链接无效".into());
    }
    let parsed = reqwest::Url::parse(value).map_err(|_| "图床返回的图片链接无效".to_string())?;
    if !matches!(parsed.scheme(), "http" | "https")
        || parsed.host_str().is_none()
        || !parsed.username().is_empty()
        || parsed.password().is_some()
    {
        return Err("图床返回的图片链接无效".into());
    }
    Ok(value.to_owned())
}

/// 解析直接凭证或单一环境变量引用，不展开混合文本。
fn resolve_token(value: Option<&Value>) -> Result<String, String> {
    let Some(token) = value else {
        return Ok(String::new());
    };
    let token = token.as_str().ok_or("图床凭证必须是字符串")?;
    if let Some(name) = token.strip_prefix("${").and_then(|s| s.strip_suffix('}')) {
        if name.is_empty()
            || !name
                .chars()
                .enumerate()
                .all(|(i, c)| c == '_' || c.is_ascii_alphabetic() || (i > 0 && c.is_ascii_digit()))
        {
            return Err("图床环境变量引用无效".into());
        }
        return std::env::var(name)
            .ok()
            .filter(|value| !value.is_empty())
            .ok_or_else(|| "图床凭证环境变量缺失或为空".into());
    }
    if token.contains("${") {
        return Err("图床环境变量引用无效".into());
    }
    Ok(token.to_owned())
}

/// 截图一次，保存失败时仍逐一尝试显式指定的上传目标。
fn run_cli(options: ScreenshotOptions, program_dir: &Path) -> Result<(), String> {
    let (src, target, output, hosts) = options;
    let format = requested_cli_format(output.as_deref());
    let mut upload_filename = cli_upload_filename(output.as_deref(), &format);
    let bytes = match src.as_str() {
        "adb" => capture_adb(&target, &format)?,
        "window" => capture_window(&target, &format)?,
        _ => unreachable!(),
    };
    if let Some(path) = output {
        match save_output(&path, program_dir, &bytes) {
            Ok(file) => {
                if let Some(name) = file.file_name().and_then(|name| name.to_str()) {
                    upload_filename = name.to_owned();
                }
                println!("{}", file.display());
            }
            Err(message) if hosts.is_some() => eprintln!("{message}"),
            Err(message) => return Err(message),
        }
    }
    if let Some(hosts) = hosts {
        let mut failed = false;
        for host in hosts {
            match upload(&host, bytes.clone(), &upload_filename) {
                Ok(url) => println!("{url}"),
                Err(message) => {
                    failed = true;
                    eprintln!("{message}");
                }
            }
        }
        if failed {
            return Err("未能上传到全部指定图床".into());
        }
    }
    Ok(())
}

/// 从文件输出后缀选择编码格式，目录输出使用 Python CLI 的 JPEG 默认值。
fn requested_cli_format(output: Option<&Path>) -> String {
    output
        .filter(|path| !path.as_os_str().is_empty() && !path.is_dir())
        .and_then(Path::extension)
        .and_then(|ext| ext.to_str())
        .map(str::to_ascii_lowercase)
        .filter(|ext| matches!(ext.as_str(), "png" | "jpg" | "jpeg" | "webp" | "raw"))
        .unwrap_or_else(|| "jpeg".into())
}

/// 为 CLI 图床上传生成与实际编码相符的文件名。
fn cli_upload_filename(output: Option<&Path>, format: &str) -> String {
    let suffix = match format {
        "png" => ".png",
        "webp" => ".webp",
        "raw" => ".raw",
        _ => ".jpeg",
    };
    if let Some(path) = output.filter(|path| {
        !path.as_os_str().is_empty()
            && !path.is_dir()
            && path
                .extension()
                .and_then(|ext| ext.to_str())
                .is_some_and(|ext| {
                    matches!(
                        ext.to_ascii_lowercase().as_str(),
                        "png" | "jpg" | "jpeg" | "webp" | "raw"
                    )
                })
    }) {
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("screenshot");
        let stem = Path::new(name)
            .file_stem()
            .and_then(|stem| stem.to_str())
            .unwrap_or("screenshot");
        let original_ext = Path::new(name)
            .extension()
            .and_then(|ext| ext.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if (format == "jpeg" && matches!(original_ext.as_str(), "jpg" | "jpeg"))
            || original_ext == format
        {
            return name.to_owned();
        }
        return format!("{stem}{suffix}");
    }
    format!(
        "screenshot_{}_{:04}{suffix}",
        chrono::Local::now().format("%Y%m%d"),
        0
    )
}

/// 选择正确的编码，目录模式使用逐次递增的新文件名。
fn save_output(path: &Path, root: &Path, png: &[u8]) -> Result<PathBuf, String> {
    let path = if path.as_os_str().is_empty() {
        root.join("screenshot")
    } else {
        path.to_owned()
    };
    let ext = path
        .extension()
        .and_then(|v| v.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !path.is_dir() && matches!(ext.as_str(), "png" | "jpg" | "jpeg" | "webp" | "raw") {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|_| "无法创建输出目录")?;
        }
        save_new_file(&path, png)?;
        return Ok(path);
    }
    fs::create_dir_all(&path).map_err(|_| "无法创建输出目录")?;
    let date = chrono::Local::now().format("%Y%m%d").to_string();
    for i in 0u64.. {
        let file = path.join(format!("screenshot_{date}_{i:04}.jpg"));
        if file.exists() {
            continue;
        }
        save_new_file(&file, png)?;
        return Ok(file);
    }
    unreachable!()
}

type ScreenshotOptions = (String, String, Option<PathBuf>, Option<Vec<Value>>);

/// 解析 screenshot 参数，不执行捕获、文件写入或网络请求。
fn parse_cli_args(args: &[String]) -> Result<ScreenshotOptions, String> {
    let mut source = None;
    let mut target = None;
    let mut output = None;
    let mut upload = None;
    let mut it = args.iter().peekable();
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "--source" => {
                if source.is_some() {
                    return Err("--source 不能重复".into());
                }
                source = Some(
                    it.next()
                        .filter(|value| !value.starts_with('-'))
                        .cloned()
                        .ok_or("--source 缺少取值")?,
                );
            }
            "--target" => {
                if target.is_some() {
                    return Err("--target 不能重复".into());
                }
                target = Some(
                    it.next()
                        .filter(|value| !value.starts_with('-'))
                        .cloned()
                        .ok_or("--target 缺少取值")?,
                );
            }
            "--output" => {
                if output.is_some() {
                    return Err("--output 不能重复".into());
                }
                let path = if it.peek().is_some_and(|value| !value.starts_with('-')) {
                    PathBuf::from(it.next().unwrap().as_str())
                } else {
                    PathBuf::from("")
                };
                output = Some(path)
            }
            "--upload" => {
                if upload.is_some() {
                    return Err("--upload 不能重复".into());
                }
                let text = it
                    .next()
                    .filter(|value| !value.starts_with('-'))
                    .ok_or("--upload 缺少图床映射")?;
                upload = Some(parse_inline_hosts(text)?);
            }
            _ if arg.starts_with('-') => return Err("截图参数无效".into()),
            _ => {
                if target.is_none() {
                    target = Some(arg.clone());
                } else {
                    return Err("截图参数无效".into());
                }
            }
        }
    }
    let mut src = "window";
    if source.is_none() {
        return Err("必须提供 --source".into());
    }
    if let Some(value) = source.as_deref() {
        if let Some((provider, inline_target)) = value.split_once(':') {
            if !matches!(provider, "adb" | "window")
                || inline_target.trim().is_empty()
                || target.is_some()
            {
                return Err("截图来源无效".into());
            }
            src = provider;
            target = Some(if provider == "adb" {
                inline_target.trim().to_string()
            } else {
                inline_target.to_string()
            });
        } else if matches!(value, "adb" | "window") {
            src = value;
        } else if target.is_some() {
            return Err("截图目标不能重复".into());
        } else {
            target = Some(value.to_string());
        }
    }
    let target = target
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| "必须提供截图目标".to_string())?;
    let raw_output = output
        .as_ref()
        .and_then(|path| path.extension())
        .is_some_and(|ext| ext.eq_ignore_ascii_case("raw"));
    if raw_output && upload.is_some() {
        return Err("raw 截图不能同时上传".into());
    }
    if output.is_none() && upload.is_none() {
        return Err("需要输出或上传".into());
    }
    Ok((src.to_string(), target, output, upload))
}

/// 仅新建输出文件，避免覆盖调用方已有截图。
fn save_new_file(path: &Path, bytes: &[u8]) -> Result<(), String> {
    use std::io::Write;
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|_| "输出文件已存在或无法创建".to_string())?;
    file.write_all(bytes)
        .map_err(|_| "截图写入失败".to_string())
}

#[cfg(windows)]
mod windows_capture {
    use super::encode_dynamic;
    use std::mem::{size_of, zeroed};
    use std::sync::Mutex;
    use windows_sys::Win32::Foundation::{BOOL, HWND, LPARAM, RECT};
    use windows_sys::Win32::Graphics::Dwm::{DWMWA_CLOAKED, DwmGetWindowAttribute};
    use windows_sys::Win32::Graphics::Gdi::{
        BI_RGB, BITMAPINFO, BITMAPINFOHEADER, CreateCompatibleDC, CreateDIBSection, DIB_RGB_COLORS,
        DeleteDC, DeleteObject, GetWindowDC, ReleaseDC, SelectObject,
    };
    use windows_sys::Win32::Storage::Xps::PrintWindow;
    use windows_sys::Win32::UI::HiDpi::{
        DPI_AWARENESS_CONTEXT, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE,
        SetThreadDpiAwarenessContext,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetWindowPlacement, GetWindowRect, GetWindowTextLengthW, GetWindowTextW,
        IsIconic, IsWindowVisible, SW_SHOWMINNOACTIVE, SW_SHOWNOACTIVATE, SetWindowPlacement,
        ShowWindow, WINDOWPLACEMENT,
    };

    static CAPTURE_LOCK: Mutex<()> = Mutex::new(());

    /// 排除其他虚拟桌面上被 DWM 隐藏的窗口，并读取完整标题。
    fn visible_title(hwnd: HWND) -> Option<String> {
        unsafe {
            if IsWindowVisible(hwnd) == 0 {
                return None;
            }
            let len = GetWindowTextLengthW(hwnd);
            if len <= 0 {
                return None;
            }
            let mut cloaked = 0u32;
            if DwmGetWindowAttribute(
                hwnd,
                DWMWA_CLOAKED as u32,
                (&raw mut cloaked).cast(),
                size_of::<u32>() as u32,
            ) == 0
                && cloaked != 0
            {
                return None;
            }
            let mut text = vec![0u16; len as usize + 1];
            let copied = GetWindowTextW(hwnd, text.as_mut_ptr(), text.len() as i32);
            (copied > 0).then(|| String::from_utf16_lossy(&text[..copied as usize]))
        }
    }

    /// 只收集可见顶层窗口及其完整标题。
    unsafe extern "system" fn collect(hwnd: HWND, data: LPARAM) -> BOOL {
        if let Some(title) = visible_title(hwnd) {
            let windows = unsafe { &mut *(data as *mut Vec<(HWND, String)>) };
            windows.push((hwnd, title));
        }
        1
    }

    struct CaptureState {
        hwnd: HWND,
        dpi: DPI_AWARENESS_CONTEXT,
        placement: Option<WINDOWPLACEMENT>,
    }

    impl CaptureState {
        /// 切换到物理像素，仅在窗口最小化时临时非激活还原并等待重绘。
        fn enter(hwnd: HWND) -> Result<Self, String> {
            unsafe {
                let dpi = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE);
                if dpi.is_null() {
                    return Err("无法设置截图线程的 DPI 上下文".into());
                }
                let mut state = Self {
                    hwnd,
                    dpi,
                    placement: None,
                };
                if IsIconic(hwnd) != 0 {
                    let mut placement: WINDOWPLACEMENT = zeroed();
                    placement.length = size_of::<WINDOWPLACEMENT>() as u32;
                    if GetWindowPlacement(hwnd, &mut placement) == 0 {
                        return Err("读取窗口位置失败".into());
                    }
                    placement.showCmd = SW_SHOWMINNOACTIVE as u32;
                    state.placement = Some(placement);
                    ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                    std::thread::sleep(std::time::Duration::from_millis(300));
                    if IsIconic(hwnd) != 0 {
                        return Err("无法临时还原最小化窗口".into());
                    }
                }
                Ok(state)
            }
        }
    }

    impl Drop for CaptureState {
        /// 无论取帧成功或失败，都在编码前恢复原窗口位置及线程 DPI。
        fn drop(&mut self) {
            unsafe {
                if let Some(placement) = &self.placement {
                    SetWindowPlacement(self.hwnd, placement);
                }
                SetThreadDpiAwarenessContext(self.dpi);
            }
        }
    }

    /// 列出可见顶层窗口的非空标题。
    pub(super) fn list_titles() -> Vec<String> {
        let mut windows: Vec<(HWND, String)> = Vec::new();
        unsafe {
            EnumWindows(Some(collect), &mut windows as *mut _ as LPARAM);
        }
        windows.into_iter().map(|(_, title)| title).collect()
    }

    /// 固定唯一匹配的窗口，重绘后重新核对标题，再对取到的帧编码。
    pub(super) fn capture(title: &super::WindowTarget, format: &str) -> Result<Vec<u8>, String> {
        let lock = CAPTURE_LOCK
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        let mut windows: Vec<(HWND, String)> = Vec::new();
        unsafe {
            EnumWindows(Some(collect), &mut windows as *mut _ as LPARAM);
        }
        let matches: Vec<_> = windows
            .into_iter()
            .filter(|(_, name)| super::matches_window_title(title, name))
            .collect();
        if matches.len() != 1 {
            return Err("窗口标题未匹配到唯一窗口".into());
        }
        let (hwnd, actual) = &matches[0];
        let state = CaptureState::enter(*hwnd)?;
        if visible_title(*hwnd).as_ref() != Some(actual) {
            return Err("截图时目标窗口已变化".into());
        }
        let frame = capture_frame(*hwnd)?;
        drop(state);
        drop(lock);
        encode_dynamic(image::DynamicImage::ImageRgb8(frame), format)
    }

    /// 使用 PrintWindow 将目标窗口绘制到自顶向下的 32 位 DIB。
    fn capture_frame(hwnd: HWND) -> Result<image::RgbImage, String> {
        unsafe {
            let mut rect: RECT = zeroed();
            if GetWindowRect(hwnd, &mut rect) == 0 {
                return Err("读取窗口尺寸失败".into());
            }
            let width = rect.right - rect.left;
            let height = rect.bottom - rect.top;
            if width <= 0 || height <= 0 || (width as u64) * (height as u64) > 89_478_485 {
                return Err("窗口尺寸无效".into());
            }
            let source_dc = GetWindowDC(hwnd);
            if source_dc.is_null() {
                return Err("获取窗口设备上下文失败".into());
            }
            let memory_dc = CreateCompatibleDC(source_dc);
            let mut info: BITMAPINFO = zeroed();
            info.bmiHeader = BITMAPINFOHEADER {
                biSize: size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: width,
                biHeight: -height,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                ..zeroed()
            };
            let mut bits = std::ptr::null_mut();
            let bitmap = CreateDIBSection(
                source_dc,
                &info,
                DIB_RGB_COLORS,
                &mut bits,
                std::ptr::null_mut(),
                0,
            );
            if memory_dc.is_null() || bitmap.is_null() || bits.is_null() {
                if !bitmap.is_null() {
                    DeleteObject(bitmap);
                }
                if !memory_dc.is_null() {
                    DeleteDC(memory_dc);
                }
                ReleaseDC(hwnd, source_dc);
                return Err("创建窗口截图缓冲区失败".into());
            }
            let old = SelectObject(memory_dc, bitmap);
            let ok = PrintWindow(hwnd, memory_dc, 2);
            let mut bgra = vec![0u8; width as usize * height as usize * 4];
            std::ptr::copy_nonoverlapping(bits as *const u8, bgra.as_mut_ptr(), bgra.len());
            SelectObject(memory_dc, old);
            DeleteObject(bitmap);
            DeleteDC(memory_dc);
            ReleaseDC(hwnd, source_dc);
            if ok == 0 {
                return Err("窗口渲染失败".into());
            }
            let mut rgb = Vec::with_capacity(width as usize * height as usize * 3);
            for pixel in bgra.as_chunks::<4>().0 {
                rgb.extend_from_slice(&[pixel[2], pixel[1], pixel[0]]);
            }
            image::RgbImage::from_raw(width as u32, height as u32, rgb)
                .ok_or_else(|| "窗口图像无效".into())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{ImageBuffer, Rgb};
    use std::net::TcpListener;

    /// 仅操作测试线程自己的窗口，确保最小化时不会截到任务栏占位图。
    #[cfg(windows)]
    #[test]
    fn minimized_window_captures_normal_size_then_returns_to_minimized() {
        use std::ptr::null_mut;
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            CreateWindowExW, DestroyWindow, IsIconic, SW_SHOWMINNOACTIVE, ShowWindow,
            WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_OVERLAPPEDWINDOW,
        };

        let title = format!("2RPM 截图回归 {}", std::process::id());
        let wide: Vec<_> = title.encode_utf16().chain([0]).collect();
        unsafe {
            let hwnd = CreateWindowExW(
                WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
                windows_sys::core::w!("STATIC"),
                wide.as_ptr(),
                WS_OVERLAPPEDWINDOW,
                0,
                0,
                480,
                320,
                null_mut(),
                null_mut(),
                null_mut(),
                null_mut(),
            );
            assert!(!hwnd.is_null());
            ShowWindow(hwnd, SW_SHOWMINNOACTIVE);
            let started_minimized = IsIconic(hwnd) != 0;
            let result = capture_window(&title, "png");
            let ended_minimized = IsIconic(hwnd) != 0;
            DestroyWindow(hwnd);
            assert!(started_minimized && ended_minimized);
            let frame = image::load_from_memory(&result.unwrap()).unwrap();
            assert!(
                frame.width() >= 480 && frame.height() >= 320,
                "截到了最小化占位图"
            );
        }
    }

    /// 读取受控本地 ADB fixture 的一条长度前缀命令。
    fn read_fixture_request(stream: &mut std::net::TcpStream) -> String {
        let mut header = [0u8; 4];
        stream.read_exact(&mut header).unwrap();
        let length = usize::from_str_radix(std::str::from_utf8(&header).unwrap(), 16).unwrap();
        let mut request = vec![0; length];
        stream.read_exact(&mut request).unwrap();
        String::from_utf8(request).unwrap()
    }

    /// 构造本地一像素 PNG，测试不会访问设备或网络。
    fn sample_png() -> Vec<u8> {
        let image = ImageBuffer::from_pixel(2, 2, Rgb([20, 40, 60]));
        let mut cursor = Cursor::new(Vec::new());
        DynamicImage::ImageRgb8(image)
            .write_to(&mut cursor, ImageFormat::Png)
            .unwrap();
        cursor.into_inner()
    }

    /// 窗口版本标记匹配覆盖版本号、哈希、精确标题和无效标记。
    #[test]
    fn matches_window_version_suffixes() {
        let target = parse_window_target("Game@{version}").unwrap();
        for title in ["Game", "Game v1.2", "Game VERSION 1.2.3.4", "Game abcdef0"] {
            assert!(matches_window_title(&target, title), "{title}");
        }
        for title in ["Game 1", "Game 1.2.3.4.5", "Game xyz", "Game\u{2028}1.2"] {
            assert!(!matches_window_title(&target, title), "{title}");
        }
        let exact = parse_window_target("Game").unwrap();
        assert!(matches_window_title(&exact, "Game"));
        assert!(!matches_window_title(&exact, "game"));
        assert!(parse_window_target("Game @{other}").is_ok());
        assert!(parse_window_target("Game@{ VERSION }").is_err());
        assert!(parse_window_target("Game@{version} extra").is_err());
        assert!(parse_window_target("Game@{version} @{version}").is_err());
    }

    /// 期限解析完整消费单位、要求降序且拒绝重复和超范围表达式。
    #[test]
    fn parses_image_host_expiration() {
        assert_eq!(parse_expiration(" 1w2d3h4m5s ").unwrap(), 788645);
        assert_eq!(parse_expiration("01d").unwrap(), 86400);
        for invalid in ["", "0d", "1d1w", "1d1d", "1x", "2", "315537897600s"] {
            assert!(parse_expiration(invalid).is_err(), "{invalid}");
        }
        assert!(
            validate(&json!({"push":{"screenshot":{"image_host":[
                {"provider":"wmimg","expiration":"10m"}
            ]}}}))
            .is_ok()
        );
        assert!(
            validate(&json!({"push":{"screenshot":{"image_host":[
                {"provider":"wmimg","expiration":"10x"}
            ]}}}))
            .is_err()
        );
    }

    /// v2 存储解析保序去重，并拒绝响应中的非法编号。
    #[test]
    fn parses_storage_ids_in_server_order() {
        assert_eq!(
            parse_storage_ids(&json!({"data":{"group":{"options":{"file_expire_seconds":3600}},"storages":[{"id":7},{"id":3},{"id":7}]}})).unwrap(),
            vec![7, 3]
        );
        assert!(
            parse_storage_ids(&json!({"data":{"group":{"options":{}},"storages":[{"id":0}]}}))
                .is_err()
        );
        assert!(
            parse_storage_ids(&json!({"data":{"group":{"options":{}},"storages":[]}})).is_err()
        );
    }

    /// 只在已知存储拒绝时刷新组，排除失败编号后限重传一次。
    #[test]
    fn retry_only_rejected_storage() {
        let rejected = json!({"status":"error","message":"不存在的储存驱动"}).to_string();
        for (provider, status, expected) in [
            ("beeimg_cn", 200, 2),
            ("boltp", 200, 2),
            ("boltp", 201, 1),
            ("wmimg", 200, 1),
        ] {
            let mut seen = Vec::new();
            let mut data = vec![("storage_id".to_owned(), "9".to_owned())];
            let result = post_with_recovery(
                provider,
                &mut data,
                |fields| {
                    seen.push(fields[0].1.clone());
                    Ok((status, rejected.clone()))
                },
                || Ok(json!({"data":{"group":{"options":{}},"storages":[{"id":9},{"id":5}]}})),
            );
            assert!(result.is_err());
            assert_eq!(seen.len(), expected);
            if expected == 2 {
                assert_eq!(seen, ["9", "5"]);
            }
        }
        let mut data = vec![("storage_id".to_owned(), "9".to_owned())];
        let result = post_with_recovery(
            "boltp",
            &mut data,
            |_| Ok((200, rejected.clone())),
            || Ok(json!({"data":{"group":{"options":{}},"storages":[{"id":9}]}})),
        );
        assert!(result.unwrap_err().contains("可用存储"));
    }

    /// 同站点和凭证复用本地缓存，不同凭证独立查询。
    #[test]
    fn storage_discovery_caches_by_provider_and_token() {
        let dir = tempfile::tempdir().unwrap();
        let mut calls = 0;
        let result = discover_storage_with("boltp", "token-a", dir.path(), || {
            calls += 1;
            Ok(json!({"data":{"group":{"options":{"file_expire_seconds":3600}},"storages":[{"id":9},{"id":4}]}}))
        })
        .unwrap();
        assert_eq!(result.storage_id, 9);
        assert_eq!(result.file_expire_seconds, Some(3600));
        assert_eq!(
            fs::metadata(dir.path().join(".storage-key")).unwrap().len(),
            16
        );
        let cached =
            discover_storage_with("boltp", "token-a", dir.path(), || panic!("缓存应命中")).unwrap();
        assert_eq!(cached.storage_id, 9);
        assert_eq!(cached.file_expire_seconds, Some(3600));
        assert_eq!(calls, 1);
        assert_eq!(
            discover_storage_with("boltp", "token-b", dir.path(), || {
                calls += 1;
                Ok(json!({"data":{"group":{"options":{}},"storages":[{"id":5}]}}))
            })
            .unwrap()
            .storage_id,
            5
        );
        assert_eq!(calls, 2);
    }

    /// 覆盖支持格式编码及不支持格式拒绝。
    #[test]
    fn encodes_supported_formats() {
        let png = sample_png();
        assert_eq!(&encode(&png, "png").unwrap()[..8], b"\x89PNG\r\n\x1a\n");
        assert!(encode(&png, "jpeg").unwrap().starts_with(&[0xff, 0xd8]));
        assert!(encode(&png, "webp").unwrap().starts_with(b"RIFF"));
        assert!(encode(&png, "bmp").is_err());
    }

    /// 校验 ADB RGBA 原始截图头部的尺寸、格式、偏移和像素长度。
    #[test]
    fn parses_adb_raw_rgba8888_frames() {
        let mut frame = Vec::new();
        frame.extend_from_slice(&2u32.to_le_bytes());
        frame.extend_from_slice(&1u32.to_le_bytes());
        frame.extend_from_slice(&1u32.to_le_bytes());
        frame.extend_from_slice(&[10, 20, 30, 255, 40, 50, 60, 255]);
        let (width, height, pixels) = parse_adb_raw(&frame).unwrap();
        assert_eq!((width, height), (2, 1));
        assert_eq!(pixels, &frame[12..]);

        let mut padded = frame[..12].to_vec();
        padded.extend_from_slice(&0u32.to_le_bytes());
        padded.extend_from_slice(&frame[12..]);
        assert_eq!(parse_adb_raw(&padded).unwrap().2, &padded[16..]);
        for malformed in [
            frame[..11].to_vec(),
            {
                let mut value = frame.clone();
                value[8..12].copy_from_slice(&2u32.to_le_bytes());
                value
            },
            {
                let mut value = frame.clone();
                value.pop();
                value
            },
            {
                let mut value = frame.clone();
                value[0..4].copy_from_slice(&0u32.to_le_bytes());
                value
            },
        ] {
            assert!(parse_adb_raw(&malformed).is_err());
        }
    }

    /// raw 输出使用固定 2RAW 头部和紧随其后的 RGBA 像素。
    #[test]
    fn encodes_raw_with_internal_header() {
        let bytes = encode(&sample_png(), "raw").unwrap();
        assert_eq!(&bytes[..4], b"2RAW");
        assert_eq!(u32::from_le_bytes(bytes[4..8].try_into().unwrap()), 1);
        assert_eq!(u32::from_le_bytes(bytes[8..12].try_into().unwrap()), 2);
        assert_eq!(u32::from_le_bytes(bytes[12..16].try_into().unwrap()), 2);
        assert_eq!(u32::from_le_bytes(bytes[16..20].try_into().unwrap()), 1);
        assert_eq!(bytes.len(), 20 + 2 * 2 * 4);
    }

    /// CLI 接受 raw 文件输出，并拒绝 raw 与图床上传同时使用。
    #[test]
    fn cli_allows_raw_file_without_upload() {
        let accepted = ["--source", "adb:fixture", "--output", "shot.raw"]
            .into_iter()
            .map(str::to_owned)
            .collect::<Vec<_>>();
        assert!(parse_cli_args(&accepted).is_ok());
        let rejected = [
            "--source",
            "adb:fixture",
            "--output",
            "shot.raw",
            "--upload",
            "provider: catbox",
        ]
        .into_iter()
        .map(str::to_owned)
        .collect::<Vec<_>>();
        assert!(parse_cli_args(&rejected).is_err());
    }

    /// CLI 根据单文件后缀选择格式，默认输出和上传文件名使用 JPEG。
    #[test]
    fn cli_defaults_to_jpeg_and_upload_filename_matches_format() {
        assert_eq!(requested_cli_format(None), "jpeg");
        assert_eq!(requested_cli_format(Some(Path::new("shot.png"))), "png");
        assert_eq!(
            cli_upload_filename(Some(Path::new("shot.png")), "png"),
            "shot.png"
        );
        assert!(cli_upload_filename(None, "jpeg").ends_with(".jpeg"));
    }

    /// 配置校验允许缺省项并拒绝不完整目标。
    #[test]
    fn validates_target_shape() {
        assert!(validate(&json!({})).is_ok());
        assert!(
            validate(&json!({"push":{"screenshot":{"targets":[{"provider":"adb"}]}}})).is_err()
        );
        assert!(
            validate(&json!({"push":{"screenshot":{"image_host":[{"provider":"beeimg_cn"}]}}}))
                .is_ok()
        );
    }

    /// 不启用支持图床时 prepare 不发起上传请求。
    #[test]
    fn prepare_without_host_is_local_only() {
        let values = prepare(
            &json!({"push":{"screenshot":{"targets":[{"provider":"unsupported","target":"local","out":"image"}]}}}),
            Path::new("."),
            "on_end",
            &["screenshot".into()],
        );
        assert_eq!(values["image"], "");
        assert_eq!(values["screenshot"], "");
    }

    /// 图床返回值须为有效图片链接，拒绝登录信息和非 HTTP 协议。
    #[test]
    fn host_response_validation() {
        assert_eq!(
            response_url(
                "beeimg",
                r#"{"files":{"status":"Success","url":"https://img.invalid/shot.png"}}"#
            )
            .unwrap(),
            "https://img.invalid/shot.png"
        );
        for input in [
            "javascript:void(0)",
            "https://user:pw@host.invalid/a",
            "https://a.invalid/b\nbody",
        ] {
            assert!(response_url("catbox", input).is_err());
        }
    }

    /// 用本地回调检查失败回退和成功即停止的约束。
    #[test]
    fn fallback_only_uses_requested_hosts() {
        let hosts =
            parse_inline_hosts("provider: catbox; provider: beeimg; provider: catbox").unwrap();
        let mut tried = Vec::new();
        let url = upload_chain_with(&hosts, |host| {
            tried.push(host["provider"].clone());
            if tried.len() == 1 {
                Err("失败".into())
            } else {
                Ok("https://img.invalid/a.png".into())
            }
        })
        .unwrap();
        assert_eq!(url, "https://img.invalid/a.png");
        assert_eq!(tried, vec![json!("catbox"), json!("beeimg")]);
        assert!(parse_inline_hosts("provider: bogus").is_err());
    }

    /// --upload 顶层分隔器保留引号内分号、转义引号和注释内容。
    #[test]
    fn inline_upload_respects_yaml_quoted_values_and_comments() {
        let hosts = parse_inline_hosts(
            r#"provider: catbox, token: "a\\;b"; provider: beeimg # ; ignored
        "#,
        )
        .unwrap();
        assert_eq!(hosts.len(), 2);
        assert_eq!(hosts[0]["token"], "a\\;b");
        assert_eq!(hosts[1]["provider"], "beeimg");
    }

    /// 本地合成图片覆盖多格式和默认目录，连续运行不得覆盖旧图。
    #[test]
    fn screenshot_output_matches_extension() {
        let dir = tempfile::tempdir().unwrap();
        let png = sample_png();
        for (name, format) in [
            ("a.jpg", ImageFormat::Jpeg),
            ("b.png", ImageFormat::Png),
            ("c.webp", ImageFormat::WebP),
        ] {
            let encoded = encode(
                &png,
                match format {
                    ImageFormat::Jpeg => "jpeg",
                    ImageFormat::Png => "png",
                    ImageFormat::WebP => "webp",
                    _ => unreachable!(),
                },
            )
            .unwrap();
            let path = save_output(&dir.path().join(name), dir.path(), &encoded).unwrap();
            assert_eq!(
                image::guess_format(&fs::read(path).unwrap()).unwrap(),
                format
            );
        }
        let jpeg = encode(&png, "jpeg").unwrap();
        let first = save_output(Path::new(""), dir.path(), &jpeg).unwrap();
        let second = save_output(Path::new(""), dir.path(), &jpeg).unwrap();
        assert_ne!(first, second);
        assert!(first.starts_with(dir.path().join("screenshot")));
    }

    /// 合成截图只保存到隔离的自动保留目录。
    #[test]
    fn writes_managed_screenshot() {
        let dir = tempfile::tempdir().unwrap();
        let bytes = encode(&sample_png(), "jpeg").unwrap();
        save_retained(dir.path(), "on_end", 0, &bytes).unwrap();
        let date = fs::read_dir(dir.path().join("screenshot/v5"))
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        let file = fs::read_dir(date).unwrap().next().unwrap().unwrap();
        assert!(
            file.file_name()
                .to_str()
                .unwrap()
                .starts_with("2RPM_on_end_")
        );
        assert_eq!(fs::read(file.path()).unwrap(), bytes);
    }

    /// 输出操作拒绝覆盖已有文件。
    #[test]
    fn output_does_not_overwrite() {
        let path =
            std::env::temp_dir().join(format!("rpm-capture-{}-existing.png", std::process::id()));
        fs::write(&path, b"keep").unwrap();
        assert!(save_new_file(&path, b"replace").is_err());
        assert_eq!(fs::read(&path).unwrap(), b"keep");
        fs::remove_file(path).unwrap();
    }

    /// 验证 source、output、upload 选项解析不执行捕获或上传。
    #[test]
    fn cli_parses_flags_without_network_side_effects() {
        let args = [
            "--source".to_string(),
            "adb:fixture".to_string(),
            "--output".to_string(),
            "--upload".to_string(),
            "provider: catbox".to_string(),
        ];
        let (source, target, output, upload) = parse_cli_args(&args).unwrap();
        assert_eq!(source, "adb");
        assert_eq!(target, "fixture");
        assert_eq!(output.unwrap(), PathBuf::from(""));
        assert_eq!(upload.unwrap()[0]["provider"], "catbox");
        let duplicate = [
            "--source".to_string(),
            "adb".to_string(),
            "--source".to_string(),
            "window".to_string(),
        ];
        assert_eq!(parse_cli_args(&duplicate).unwrap_err(), "--source 不能重复");
    }

    /// 缺少来源、重复目标或不支持的原始数据必须在访问设备前报错。
    #[test]
    fn malformed_capture_options_are_rejected() {
        for args in [
            vec!["--target", "fixture", "--output"],
            vec!["--source", "fixture", "--target", "duplicate", "--output"],
            vec!["--source", "window", "--target", "", "--output"],
        ] {
            let args: Vec<_> = args.into_iter().map(str::to_owned).collect();
            assert!(parse_cli_args(&args).is_err(), "{args:?}");
        }
    }

    /// 通过本机假 ADB Server 检查协议请求，不访问已连接设备或外部服务。
    #[test]
    fn adb_reads_png_from_local_server() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let png = sample_png();
        let expected = png.clone();
        let server = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            assert_eq!(
                read_fixture_request(&mut socket),
                "host:transport:fixture-serial"
            );
            socket.write_all(b"OKAY").unwrap();
            assert_eq!(read_fixture_request(&mut socket), "exec:screencap -p");
            socket.write_all(b"OKAY").unwrap();
            socket.write_all(&png).unwrap();
        });
        let received = read_adb_png(address, "fixture-serial").unwrap();
        server.join().unwrap();
        assert_eq!(received, expected);
    }

    /// 通过本机假 ADB Server 验证 raw 使用不带 -p 的 screencap 命令。
    #[test]
    fn adb_reads_raw_from_local_server() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let mut raw = Vec::new();
        raw.extend_from_slice(&1u32.to_le_bytes());
        raw.extend_from_slice(&1u32.to_le_bytes());
        raw.extend_from_slice(&1u32.to_le_bytes());
        raw.extend_from_slice(&[1, 2, 3, 255]);
        let expected = raw.clone();
        let server = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            assert_eq!(
                read_fixture_request(&mut socket),
                "host:transport:fixture-serial"
            );
            socket.write_all(b"OKAY").unwrap();
            assert_eq!(read_fixture_request(&mut socket), "exec:screencap");
            socket.write_all(b"OKAY").unwrap();
            socket.write_all(&raw).unwrap();
        });
        let received = read_adb_response(address, "fixture-serial", false).unwrap();
        server.join().unwrap();
        assert_eq!(received, expected);
    }
}
