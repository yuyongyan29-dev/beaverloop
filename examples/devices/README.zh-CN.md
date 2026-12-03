# 小程序模板与 iOS 本地预览

[English](README.md) · 简体中文

`summary.wxml` 在数量为零时显示空态，大于零时显示实际数量。`config.json` 的冻结检查使用微信开发者工具随附的编译器，在禁网沙箱中编译模板、绑定输入数据，再核对节点的文字和数量。模板校验器与用户的微信会话相互独立。

在装有微信开发者工具的 Mac 上，可以直接验收指定的 Git 提交。复制上面的配置，把每项 `file` 改成从项目根目录起算的模板路径，填入测试数据，然后运行下方命令。

```sh
beaverloop verify-templates /path/to/project --revision HEAD --config ~/template-checks.json
```

输出包含实际提交号、配置摘要、每项模板的内容摘要和观测结果。`expect` 要求唯一节点的文字完全相符。`expect_absent: true` 要求渲染树里没有该节点，适合验证条件切换；仅用样式隐藏的节点仍在树中。全部通过时退出码为 0，有断言失败时为 1，有检查因文件或编译环境无法核实时为 77。验证只读取配置点名的普通文件，用本机编译器离线渲染，不需要模型账号。

要在自己的项目使用，可把 `config.json` 中的文件名和元素编号改成项目里的真实入口，再初始化试跑。也可单独检查当前试跑里的一个状态。

```sh
python -m self_improve.devices wechat-template --state ~/trial-my-app --file summary.wxml --id result --data '{"count":2}' --expect '已选 2 件'
python -m self_improve.devices status
```

`ios-preview` 使用已安装的 Xcode iOS 运行时，为这次验收新建私有模拟器设备组，启动临时 iPhone，安装本次编译的测试应用，在 WebKit 中渲染本地页面，通过应用自己的数据目录读回指定元素，最后清理本次设备。输入只接受静态 HTML 片段。运行时与设备型号分别使用 `devices status` 和 `xcrun simctl list devicetypes` 里的标识。安装命令超时后，仍须读到本次启动的 WebKit 渲染结果并匹配预期，验收才会通过。通过时会同时记录 `install_command_timed_out: true`。

```sh
python -m self_improve.devices ios-preview --state ~/trial-my-app --file summary.html --id result --expect '已选 2 件' --runtime "$IOS_RUNTIME" --device-type "$IPHONE_TYPE"
```

## 微信开发者工具内的游客计数样板

使用单独初始化、已开启本机服务的开发者工具游客实例，在一个仅包含[离线计数样板](../wechat_simulator)的临时项目中，读回初值、点击按钮，再读回结果。命令需要指定该游客实例的用户目录、服务端口，以及单独安装的官方 `miniprogram-automator` 模块目录。验收会核对本机监听进程、游客 AppID、页面路径和本次样板的随机标识。运行结束后关闭该次打开的测试项目。

```sh
python -m self_improve.wechat_simulator --state ~/trial-beaverloop --fixture examples/wechat_simulator --guest-home "$GUEST_PROFILE_HOME" --ide-port "$GUEST_IDE_PORT" --automator "$AUTOMATOR_PATH"
```

已用官方客户端回放计数从 0 经点击变为 1 的协议。实际启动开发者工具时，游客控制端口只监听本机，当前安装版的自动化端口监听所有网络接口，适配器会在点击前停止。用官方普通打开入口也能启动该游客项目。该环境的实际页面点击仍待验收。

持续试跑同一组模板时，在配置中把允许修改的路径逐个写成模板文件名。所有检查都是独立微信模板检查且没有预览命令时，BeaverLoop 只为点名的模板取快照，其他目录里的符号链接不会打断本轮。带命令或预览脚本的配置仍需要完整项目快照。
