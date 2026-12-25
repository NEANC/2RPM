# 2RPM 旧版配置迁移器

在 Windows 上双击选取 v3、v4 的 YAML 配置，或把文件拖到程序上。程序在原目录另存为 `原名.v5.yaml`，保留原件和已有副本。内置的 2RPM 5.0.0 只执行 `--check`，不会启动监视或发送推送。生成的副本可能包含原配置中的通知密钥，请妥善保管。

## 本地构建

在此目录使用 Python 3.12 x64，需包含 Tk。构建使用 `ruamel.yaml 0.18.6` 和 `PyInstaller 6.10.0`。测试另需 pytest、psutil、pywin32 和 Pillow，以及仓库的 v3、v4 历史标签。

从 v5.0.0 的 `NEANC.2RPM-win-Portable.zip` 中取出 `current/` 下的以下内容，直接放入本目录的 `validator/`，保持 `python/` 的目录结构。

```text
validator/
  2RPM.exe
  LICENSE
  python/
  python3.dll
  python312.dll
  python312._pth
  vcruntime140.dll
  vcruntime140_1.dll
```

```powershell
.\validator\2RPM.exe --version
python -m pytest -q test_migrator.py
python -m PyInstaller --noconfirm .\2RPM-旧版配置迁移器.spec
python .\smoke.py
```

成品位于 `dist/2RPM-旧版配置迁移器.exe`。`smoke.py` 会在临时目录创建测试配置，打开并关闭本次构建的程序窗口。校验运行库、成品和测试截图均由本目录的 `.gitignore` 排除。
