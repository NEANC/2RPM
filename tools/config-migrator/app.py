"""支持双击选文件、资源管理器拖入和一次迁移多份配置。"""
from ctypes import windll
from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog, ttk
from tkinter.scrolledtext import ScrolledText

from migrator import MigrationError, migrate


def main():
    """在 Windows 原生文件选择框选取旧配置，逐份展示校验和另存结果。"""
    windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    root.withdraw()
    root.title("2RPM 旧版配置迁移器")
    root.iconbitmap(str(Path(__file__).with_name("icon.ico")))
    root.configure(bg="#f4f6f9", padx=22, pady=18)
    font = "Microsoft YaHei UI"
    heading = tk.Label(root, anchor="w", font=(font, 15, "bold"), fg="#172d44", bg="#f4f6f9")
    heading.pack(fill="x")
    tk.Label(root, text="v3 / v4 → v5.0.0    原目录另存，保留原文件。仅校验配置，不运行目标或发送通知。",
             font=(font, 10), bg="#f4f6f9", fg="#425970", anchor="w").pack(fill="x", pady=(4, 14))
    report = ScrolledText(root, font=(font, 10), width=74, height=14, wrap="char", padx=12, pady=10,
                          bg="white", fg="#344256", borderwidth=0, spacing2=3, spacing3=4)
    report.pack(fill="both", expand=True)
    report.tag_configure("ok", foreground="#006749", font=(font, 10, "bold"))
    report.tag_configure("warn", foreground="#855100")
    report.tag_configure("error", foreground="#a62926", font=(font, 10, "bold"))
    ttk.Style().configure("TButton", font=(font, 10), padding=(12, 5))
    close = ttk.Button(root, text="完成", command=root.destroy)
    close.pack(side="right", pady=(16, 0))

    def choose():
        """多选或取消，不自动扫描任何本机目录。"""
        return filedialog.askopenfilenames(parent=root, title="选择 2RPM v3 / v4 配置文件（可多选）",
                                           filetypes=[("YAML 配置文件", "*.yaml *.yml")])

    def run(paths):
        """单份失败不影响后续文件，结果窗口只显示路径和脱敏提示。"""
        if not paths:
            return
        root.deiconify()
        again.state(["disabled"])
        report.configure(state="normal")
        report.delete("1.0", "end")
        succeeded = 0
        for index, name in enumerate(paths, 1):
            heading.configure(text=f"正在校验  {index} / {len(paths)}")
            root.update_idletasks()
            source = Path(name)
            try:
                dest, notes = migrate(source)
            except MigrationError as error:
                report.insert("end", f"未生成    {source}\n", "error")
                report.insert("end", f"{error}\n\n")
            except Exception:
                # 解析器的原始异常可能包含通知密钥，不能直接显示。
                report.insert("end", f"未生成    {source}\n", "error")
                report.insert("end", "无法转换这份配置，请检查 YAML 结构。原文件未修改。\n\n")
            else:
                succeeded += 1
                report.insert("end", f"校验通过    {dest.name}\n", "ok")
                report.insert("end", f"{dest.parent}\n")
                for note in notes:
                    report.insert("end", f"提示  {note}\n", "warn")
                report.insert("end", "\n")
        heading.configure(text=f"已另存 {succeeded} 份    未生成 {len(paths) - succeeded} 份")
        report.configure(state="disabled")
        report.yview_moveto(0)
        again.state(["!disabled"])
        close.focus_set()

    again = ttk.Button(root, text="继续选择", command=lambda: run(choose()))
    again.pack(side="right", padx=(0, 10), pady=(16, 0))
    root.bind("<Escape>", lambda _: root.destroy())
    paths = sys.argv[1:] or choose()
    if paths:
        run(paths)
        root.mainloop()
    else:
        root.destroy()


if __name__ == "__main__":
    main()
