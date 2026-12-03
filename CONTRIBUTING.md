# Contributing to BeaverLoop

English · [简体中文](CONTRIBUTING.zh-CN.md)

We welcome bug reports, documentation improvements, tests, and code. To try BeaverLoop in your own project first, see the [quick start](README.md#quick-start).

## Start with a real use case

- Explain who encountered the problem and what they should be able to do after the fix. For a report, use the [issue form](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.yml) and share the version, steps, and a minimal example when available.
- For a behavior change, reproduce the problem through its normal entry point. Keep a check that fails before the change and passes after it, then rerun the existing checks it affects. If you change the getting-started instructions, follow the revised steps in a clean example project.
- Distinguish candidate checks, executed checks, and results that still need verification. A read-only scan can report “Found one test. The test has not been run.”

## Keep contribution material public

- Use minimal examples that can be shared publicly in issues, pull requests, commits, and attachments. Use synthetic data and share only the commands and output needed to reproduce the result. Review the complete diff, logs, and screenshots before uploading them.
- Keep credentials, access links, customer data, unpublished source, local assistant settings, internal conversations, and raw trial directories outside the repository. Replace personal paths with example paths.
- Confirm you have the right to contribute your work under this project's [MIT license](LICENSE). Verify the license of any third-party code or assets and include the required attribution and notices.

## Submit an improvement

English and Simplified Chinese reports are welcome. Follow the [local development rules](AGENTS.md#local-development). Create a branch from the current upstream main branch in your GitHub fork, then open a pull request against BeaverLoop's `main`. Run the applicable [development checks](README.md#contributing). Describe the user-visible change, reproduction steps, actual results, and the platform or account constraints behind any unrun checks.

External contributions that change execution entry points, verification code, or repository permissions require independent maintainer review. New commits need their own verification. [Repository checks and merge process (简体中文)](maintenance/README.md)

Use English first for public documentation, release notes, and contribution templates. When a Simplified Chinese version is available, link both pages to each other.
