# 桌面程序的本地验收

[English](README.md) · 简体中文

在 macOS 上运行以下命令。程序会用系统 AppKit 在独立进程里创建一个隐藏窗口，读取原生复选框的初始值，点击后再次读取，核对窗口标题和值的变化。返回的 `desktop.ready` 表示本机通过了这项实际操作。

```bash
python3 -m self_improve.platforms
```

要复核运行中的试跑项目，请先在该项目的 BeaverLoop 配置中加入桌面验收项，再选择它的检查 ID。例如，项目内的 `ui/smoke.js` 可以通过系统 AppKit 创建并操作自己的原生控件，返回可复现的结果。

```json
{
  "id": "desktop-toggle",
  "argv": ["osascript", "-l", "JavaScript", "ui/smoke.js"],
  "stdout": "enabled\n",
  "on": ["startup"]
}
```

随后在现有试跑目录上运行以下命令。也支持项目中已构建的 `MyApp.app/Contents/MacOS/MyApp` 可执行文件，它需要提供自行退出并返回确定输出的验收模式。将入口及核验依赖一起纳入 Git 跟踪。

```bash
python3 -m self_improve.platforms --state ~/trial-my-app --check desktop-toggle --samples 3
```

每次取当前试跑代码的独立只读快照，启动新的进程和临时数据目录。程序沿用引擎的文件和网络隔离策略，对照预设的退出状态和标准输出，发生差异立即停止。耗时包含创建核验沙箱、启动进程、交互和退出，输出列出逐次耗时、进程峰值常驻内存（字节）及各自的中位数。该数值衡量每次冷启动任务的内存峰值，长时间驻留应用的内存增长需要持续操作的专门检查。在不同提交上使用同一配置和机器可比较整段任务耗时。

当前可核验 macOS 原生控件与受支持的本地程序入口。同一入口也会实测静态扩展弹窗和微信离线模板，列出完整微信模拟器与 iOS 运行时的条件。已安装这些工具时，仍要有实际运行验收才能标记就绪。
