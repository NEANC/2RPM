//! 进程内的 Python 调用，仅向内置通知模块传递结构化数据。

use pyo3::{ffi, prelude::*};
use pythonize::{depythonize, pythonize};
use serde_json::Value;
use std::{mem::MaybeUninit, sync::OnceLock};

static READY: OnceLock<Result<(), &'static str>> = OnceLock::new();

/// 在加载任何模块之前禁用环境变量、用户站点和缓存写入，保留宿主的信号处理。
fn initialize() -> Result<(), &'static str> {
    // SAFETY: OnceLock 独占初始化；CPython 填充配置结构后才读取，成功后释放初始线程的 GIL。
    unsafe {
        let mut storage = MaybeUninit::<ffi::PyConfig>::uninit();
        ffi::PyConfig_InitIsolatedConfig(storage.as_mut_ptr());
        let mut config = storage.assume_init();
        config.write_bytecode = 0;
        config.site_import = 0;
        let status = ffi::Py_InitializeFromConfig(&config);
        ffi::PyConfig_Clear(&mut config);
        if ffi::PyStatus_Exception(status) != 0 {
            return Err("Python 通知运行库初始化失败，请检查程序目录");
        }
        ffi::PyEval_SaveThread();
    }
    Ok(())
}

/// 在解释器内传递原生对象，不向外输出可能包含凭据的 Python 异常。
pub fn invoke(method: &'static str, input: &Value) -> Result<Value, String> {
    (*READY.get_or_init(initialize))?;
    Python::attach(|py| {
        let module = py
            .import("notification")
            .map_err(|_| "无法载入 Python 通知模块")?;
        let arg = pythonize(py, input).map_err(|_| "通知参数转换失败")?;
        let result = module.call_method1(method, (arg,)).map_err(|error| {
            // 只有通知模块主动构造的固定诊断允许越过进程内边界。
            if let Ok(safe) = module.getattr("NotificationError")
                && let Ok(true) = error.matches(py, &safe)
            {
                return error.value(py).to_string();
            }
            "通知模块执行失败".to_owned()
        })?;
        depythonize(&result).map_err(|_| "通知结果格式错误".to_string())
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// 同一个测试二进制在开发目录和跨盘便携沙盒运行，不连接任何外部服务。
    #[test]
    fn portable_runtime() {
        let start = std::time::Instant::now();
        invoke("probe", &Value::Null).unwrap();
        let cold = start.elapsed();
        Python::attach(|py| {
            py.run(
                ffi::c_str!(include_str!("../../../python/tests/runtime_check.py")),
                None,
                None,
            )
            .unwrap();
        });
        let warm = std::time::Instant::now();
        for _ in 0..100 {
            invoke("probe", &Value::Null).unwrap();
        }
        println!("initialize={cold:?} repeat={:?}", warm.elapsed() / 100);
    }

    /// 用多个调用线程检验解释器隔离、复用和数据往返。
    #[test]
    fn uses_one_isolated_interpreter() {
        let input = json!({"中文": ["a", true, 42, null, {"描述": "测试"}]});
        let threads: Vec<_> = (0..4)
            .map(|_| {
                let value = input.clone();
                std::thread::spawn(move || {
                    let result = invoke("probe", &value).unwrap();
                    assert_eq!(result["echo"], value);
                    assert_eq!(result["isolated"], 1);
                    assert_eq!(result["bytecode"], false);
                    result["interpreter"].as_u64().unwrap()
                })
            })
            .collect();
        let ids: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
        assert!(ids.iter().all(|id| *id == ids[0]));
    }
}
