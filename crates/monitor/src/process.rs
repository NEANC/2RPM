//! Windows 进程发现和已绑定实例的存活检查。

use super::normalize_windows_path;
use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use windows_sys::Win32::Foundation::{
    ERROR_NO_MORE_FILES, INVALID_HANDLE_VALUE, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
    QueryFullProcessImageNameW, WaitForSingleObject,
};

/// 等待阶段只枚举进程名，命中后才读取创建时间和可选的完整路径。
pub(super) fn find_processes(target: &str) -> Result<Vec<(i32, String, u64)>, String> {
    let target = normalize_windows_path(target);
    let filename = target.rsplit('\\').next().unwrap();
    let mut found = Vec::new();
    let raw = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if raw == INVALID_HANDLE_VALUE {
        return Err(format!("获取进程快照失败: {}", io::Error::last_os_error()));
    }
    let snapshot = unsafe { OwnedHandle::from_raw_handle(raw) };
    let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    entry.dwSize = std::mem::size_of_val(&entry) as u32;
    let mut more = unsafe { Process32FirstW(snapshot.as_raw_handle(), &mut entry) };
    while more != 0 {
        let units = entry.szExeFile.split(|&c| c == 0).next().unwrap();
        let name = String::from_utf16_lossy(units);
        if name.to_lowercase() == filename {
            let pid = entry.th32ProcessID;
            match open_process(pid, PROCESS_QUERY_LIMITED_INFORMATION) {
                Ok(process) => {
                    if filename == target || matches_path(&process, &target).is_some() {
                        found.push((pid as i32, name, creation_time(&process)?));
                    }
                }
                // 无查询权限时仍可像原先一样按快照中的名称和 PID 监视。
                Err(e) if e.kind() == io::ErrorKind::PermissionDenied && filename == target => {
                    found.push((pid as i32, name, 0));
                }
                Err(_) => {}
            }
        }
        more = unsafe { Process32NextW(snapshot.as_raw_handle(), &mut entry) };
    }
    let error = io::Error::last_os_error();
    if error.raw_os_error() != Some(ERROR_NO_MORE_FILES as i32) {
        return Err(format!("枚举进程失败: {error}"));
    }
    Ok(found)
}

/// 让进程句柄在每次查询结束时自动关闭。
fn open_process(pid: u32, access: u32) -> io::Result<OwnedHandle> {
    let raw = unsafe { OpenProcess(access, 0, pid) };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { OwnedHandle::from_raw_handle(raw) })
}

/// 等待对象就绪才表示进程已退出，退出码 259 也可能是正常退出。
fn open_running(pid: u32) -> io::Result<Option<OwnedHandle>> {
    let process = match open_process(pid, PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE) {
        Err(e) if e.kind() == io::ErrorKind::InvalidInput => return Ok(None),
        result => result?,
    };
    match unsafe { WaitForSingleObject(process.as_raw_handle(), 0) } {
        WAIT_TIMEOUT => Ok(Some(process)),
        WAIT_OBJECT_0 => Ok(None),
        _ => Err(io::Error::last_os_error()),
    }
}

/// 使用原始 FILETIME 区分复用同一 PID 的不同进程。
fn creation_time(process: &OwnedHandle) -> Result<u64, String> {
    unsafe {
        let mut creation = std::mem::zeroed();
        let mut exit = std::mem::zeroed();
        let mut kernel = std::mem::zeroed();
        let mut user = std::mem::zeroed();
        if GetProcessTimes(
            process.as_raw_handle(),
            &mut creation,
            &mut exit,
            &mut kernel,
            &mut user,
        ) == 0
        {
            return Err(format!(
                "读取进程创建时间失败: {}",
                io::Error::last_os_error()
            ));
        }
        Ok(((creation.dwHighDateTime as u64) << 32) | creation.dwLowDateTime as u64)
    }
}

/// 核对真实映像路径，匹配时保留系统返回的文件名大小写。
fn matches_path(process: &OwnedHandle, normalized: &str) -> Option<String> {
    let mut buffer = vec![0u16; 32768];
    let mut size = buffer.len() as u32;
    if unsafe {
        QueryFullProcessImageNameW(process.as_raw_handle(), 0, buffer.as_mut_ptr(), &mut size)
    } == 0
    {
        return None;
    }
    let actual = String::from_utf16_lossy(&buffer[..size as usize]);
    (normalize_windows_path(&actual) == normalized)
        .then(|| actual.rsplit('\\').next().unwrap().to_owned())
}

/// 计划任务事件已提供 PID，直接核对该进程的路径和创建时间。
pub(super) fn process_at_path(pid: u32, path: &str) -> Option<(String, u64)> {
    match open_running(pid) {
        Ok(Some(process)) => Some((
            matches_path(&process, &normalize_windows_path(path))?,
            creation_time(&process).ok()?,
        )),
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => find_processes(path)
            .ok()?
            .into_iter()
            .find(|p| p.0 as u32 == pid)
            .map(|(_, name, identity)| (name, identity)),
        _ => None,
    }
}

#[derive(Default)]
pub(super) struct ProcessPoll {
    restricted: Option<Vec<(i32, String, u64)>>,
}

impl ProcessPoll {
    /// 仅无等待权限时回退到快照，同一轮中所有目标都来自同一个进程名。
    pub(super) fn is_running(
        &mut self,
        pid: u32,
        name: &str,
        identity: u64,
    ) -> Result<bool, String> {
        match open_running(pid) {
            Ok(Some(process)) => Ok(creation_time(&process)? == identity),
            Ok(None) => Ok(false),
            Err(e) if e.kind() == io::ErrorKind::PermissionDenied => {
                if self.restricted.is_none() {
                    self.restricted = Some(find_processes(name)?);
                }
                Ok(self
                    .restricted
                    .as_ref()
                    .unwrap()
                    .iter()
                    .any(|p| p.0 as u32 == pid && p.2 == identity))
            }
            Err(e) => Err(format!("检查进程 {pid} 失败: {e}")),
        }
    }
}
