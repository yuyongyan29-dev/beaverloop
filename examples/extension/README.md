# Verify a browser extension popup

English · [简体中文](README.zh-CN.md)

Install the full Playwright Chromium build or Chrome for Testing. The command loads the fixture in a fresh temporary profile. The result includes the running browser version, actual extension URL, page title, and body text.

```bash
python3 -m self_improve.extension
```

Run the following from a BeaverLoop checkout with the fixture committed to verify the popup in the trial worktree. The `extension-popup` check reads live text during the loop and can run with `beaverloop --state ~/trial-extension run`. You can also run the standalone check against an existing trial. Exit 0 means the browser read the expected text at the extension address. That address expires when the temporary browser closes.

```bash
beaverloop --state ~/trial-extension init . --config examples/extension/config.json
python3 -m self_improve.extension --state ~/trial-extension --directory examples/extension/popup --expect 'Ready to export'
```

Use the same approach for a Manifest V3 extension. `--directory` is the approved path containing `manifest.json`, relative to the trial’s project root. Use `.` for the root. The manifest needs a name, version, and `action.default_popup`. It can also include a description, default title, and empty permissions list. The popup supports static HTML such as headings, paragraphs, and lists and a basic stylesheet in the same directory. Rules may use a simple tag, class, or ID selector for properties such as font size, color, and spacing.

The verifier parses and rebuilds supported local resources. The temporary extension receives a policy that disables scripts, network connections, and embedded objects. It rejects background services, scripts, host permissions, external links, inline handlers, and CSS containing URLs before launching a browser. Chromium keeps its sandbox. The verifier disables background networking, DNS resolution, and bypassing the proxy on loopback, and controls Chromium on an anonymous pipe. Existing browser profiles stay outside the trial.

This check verifies text when the popup page is loaded directly. Toolbar activation, background services, scripts, and connected flows need their own isolated runtime and checks.
