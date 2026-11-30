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
