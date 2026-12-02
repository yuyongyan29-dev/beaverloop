# Verify a desktop app locally

English · [简体中文](README.zh-CN.md)

On macOS, the command uses AppKit to create a hidden window in a separate process, read a native checkbox, click it, and verify the window title and changed value. `desktop.ready` indicates the actual operation passed on this machine.

```bash
python3 -m self_improve.platforms
```

To verify a running trial, first add a desktop check to its configuration and select that check ID. A project script such as `ui/smoke.js` can create and operate its own AppKit control and return a reproducible result.

```json
{
  "id": "desktop-toggle",
  "argv": ["osascript", "-l", "JavaScript", "ui/smoke.js"],
  "stdout": "enabled\n",
  "on": ["startup"]
}
```

Run the command in the existing trial. A built executable such as `MyApp.app/Contents/MacOS/MyApp` can also provide a verification mode that exits with deterministic output. Track the executable and required verification inputs in Git.

```bash
python3 -m self_improve.platforms --state ~/trial-my-app --check desktop-toggle --samples 3
```

Each run starts from an independent read-only snapshot of the current trial, with a fresh process and data directory. The verifier applies the engine's file and network isolation, checks exact exit status and standard output, and stops on mismatch. Timing includes sandbox creation, startup, interaction, and exit. Output reports each duration and peak resident memory in bytes, plus their medians. Peak memory describes a cold-start run. Measuring growth in a long-running app requires a longer interaction check. Compare full-task time across commits on the same machine with the same configuration.

The current probe covers native macOS controls and supported local entry points. The same CLI also checks static extension popups and offline WeChat templates and reports prerequisites for full WeChat and iOS simulations. Readiness requires an actual passing run even when the tools are installed.
