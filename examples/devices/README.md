# 小程序模板与 iOS 本地预览

`summary.wxml` 在数量为零时显示空态，大于零时显示实际数量。`config.json` 的两项冻结检查使用微信开发者工具随附的编译器，在禁网沙箱中编译模板、绑定输入数据，再核对唯一元素的实际文字。模板校验器与用户的微信会话相互独立。

要在自己的项目使用，可把 `config.json` 中的文件名和元素编号改成项目里的真实入口，再初始化试跑。也可单独检查当前试跑里的一个状态。

```sh
python -m self_improve.devices wechat-template --state ~/trial-my-app --file summary.wxml --id result --data '{"count":2}' --expect '已选 2 件'
python -m self_improve.devices status
```

`ios-preview` 使用已安装的 Xcode iOS 运行时，为这次验收新建私有模拟器设备组，启动临时 iPhone，安装本次编译的测试应用，在 WebKit 中渲染本地页面，通过应用自己的数据目录读回指定元素，最后清理本次设备。输入只接受静态 HTML 片段。运行时与设备型号分别使用 `devices status` 和 `xcrun simctl list devicetypes` 里的标识。

```sh
python -m self_improve.devices ios-preview --state ~/trial-my-app --file summary.html --id result --expect '已选 2 件' --runtime "$IOS_RUNTIME" --device-type "$IPHONE_TYPE"
```

## 微信开发者工具内的游客计数样板

使用单独初始化、已开启本机服务的开发者工具游客实例，在一个仅包含[离线计数样板](../wechat_simulator)的临时项目中，读回初值、点击按钮，再读回结果。命令需要指定该游客实例的用户目录、服务端口，以及单独安装的官方 `miniprogram-automator` 模块目录。验收会核对本机监听进程、游客 AppID、页面路径和本次样板的随机标识。运行结束后关闭该次打开的测试项目。

```sh
python -m self_improve.wechat_simulator --state ~/trial-beaverloop --fixture examples/wechat_simulator --guest-home "$GUEST_PROFILE_HOME" --ide-port "$GUEST_IDE_PORT" --automator "$AUTOMATOR_PATH"
```

已用官方客户端回放计数从 0 经点击变为 1 的协议。实际启动开发者工具时，游客控制端口只监听本机，当前安装版的自动化端口监听所有网络接口，适配器会在点击前停止。用官方普通打开入口也能启动该游客项目。该环境的实际页面点击仍待验收。
