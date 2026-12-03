# Verify WeChat templates and local iOS previews

English · [简体中文](README.zh-CN.md)

`summary.wxml` shows an empty state for zero items and the actual count for a positive value. The frozen checks in `config.json` use the compiler bundled with WeChat DevTools. They compile the template in an offline sandbox, bind the input data, and check node text and count. The template checker runs independently of a user's WeChat session.

On a Mac with WeChat DevTools, you can verify a pinned Git revision directly. Copy the configuration, set each `file` to a template path relative to the project root, fill in test data, and run the following command.

```sh
beaverloop verify-templates /path/to/project --revision HEAD --config ~/template-checks.json
```

The output includes the actual commit, configuration digest, template digests, and observed results. `expect` requires exactly one node with matching text. `expect_absent: true` requires the node to be absent from the render tree, making it suitable for conditional rendering. A node hidden only by CSS remains in the tree. Exit 0 means pass, 1 means an assertion failed, and 77 means a file or compiler environment could not be verified. The verifier reads only the named regular files and uses the local compiler offline. It needs no model account.

For your own project, replace the file names and element IDs in `config.json` with real entry points, then initialize a trial. You can also verify one state from an existing trial.

```sh
python -m self_improve.devices wechat-template --state ~/trial-my-app --file summary.wxml --id result --data '{"count":2}' --expect '已选 2 件'
python -m self_improve.devices status
```

`ios-preview` uses the installed Xcode runtime to create a private simulator device set, boot a temporary iPhone, install the fixture app, render local HTML in WebKit, and read the selected element through the app's data directory. It removes the temporary device afterward. Input is limited to static HTML fragments. Use runtime and device identifiers from `devices status` and `xcrun simctl list devicetypes`. If the install command times out, the check still requires a fresh WebKit result for this launch that matches the expected value. A successful result records `install_command_timed_out: true`.

```sh
python -m self_improve.devices ios-preview --state ~/trial-my-app --file summary.html --id result --expect '已选 2 件' --runtime "$IOS_RUNTIME" --device-type "$IPHONE_TYPE"
```

## Guest counter in WeChat DevTools

Use a separately initialized WeChat DevTools guest instance with its local service enabled. The temporary project contains only the [offline counter fixture](../wechat_simulator). The check reads the initial value, clicks the button, and reads the result. Supply the guest profile directory, service port, and location of a separate installation of the official `miniprogram-automator` module. The check verifies the loopback listener, guest AppID, page path, and a per-run identifier. It closes the test project after the run.

```sh
python -m self_improve.wechat_simulator --state ~/trial-beaverloop --fixture examples/wechat_simulator --guest-home "$GUEST_PROFILE_HOME" --ide-port "$GUEST_IDE_PORT" --automator "$AUTOMATOR_PATH"
```

The official client protocol was replayed for a counter change from 0 to 1. On the tested DevTools installation, the guest control port listened on loopback but the automation port listened on all interfaces, so the adapter stopped before clicking. The official standard open command also started the guest project. A live page click in that environment remains unverified.

For repeated trials, name each editable template in the configuration. If every check is a standalone WeChat template check and there is no preview command, BeaverLoop snapshots only the named templates. Symlinks elsewhere do not interrupt that round. A configuration with a command or preview script still needs a full project snapshot.
