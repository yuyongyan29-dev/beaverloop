# 核验扩展弹窗

[English](README.md) · 简体中文

本机需要安装 Playwright 的完整 Chromium 或 Chrome for Testing。运行下面的命令，会用全新的临时浏览器配置加载内置示例。结果包含正在运行的浏览器版本、实际访问的扩展地址、标题和页面正文。

```bash
python3 -m self_improve.extension
```

从已经提交样板文件的 BeaverLoop 仓库根目录执行以下命令，可独立核验试跑工作区中的弹窗。配置中的 `extension-popup` 会在循环内核验真实文字，使用 `beaverloop --state ~/trial-extension run` 可执行。已有试跑也可直接运行下面的单独核验。退出状态为 0 表示浏览器在该扩展地址的正文中读到了指定文字。临时浏览器关闭后，该地址即失效。

```bash
beaverloop --state ~/trial-extension init . --config examples/extension/config.json
python3 -m self_improve.extension --state ~/trial-extension --directory examples/extension/popup --expect 'Ready to export'
```

可以将相同方式用于自己的 Manifest V3 扩展。`--directory` 是已批准试跑内包含 `manifest.json` 的相对路径，扩展在项目根目录时填 `.`。清单需声明名称、版本及 `action.default_popup`，可带描述、默认标题和空权限列表。弹窗支持标题、段落、列表等静态 HTML，以及同目录的基础样式表。可用单个标签、类或 ID 作选择器，设置字号、颜色、间距等简单属性。

验收器解析并重建支持的本地资源，向临时扩展写入禁止脚本、网络连接及内嵌对象的内容策略。后台、脚本、宿主权限、外部链接、内联事件和含 URL 的样式会在浏览器启动前被拒绝。浏览器保留 Chromium 自身沙箱，禁用后台联网、域名解析和本机地址代理绕行；控制端通过匿名管道通信。用户已有浏览器及其配置不会参与。

这项验收覆盖独立打开弹窗页面时的文本结果。工具栏点击、后台服务、交互脚本和实际联网流程需要相应的隔离运行环境与其他检查。
