# What to investigate

Pick the section that matches the user's outcome. Follow the same request across layers when the cause crosses a boundary. Use the smallest check that can distinguish an improvement.

## Frontend

Exercise the actual task on the rendered page. Look for controls that fail, missing loading or recovery states, overflow at the affected viewport, and keyboard focus or motion that interrupts the task. Preserve existing components and design conventions. When changing motion, compare normal and reduced-motion behavior at the same viewport and check that the interaction still completes. Use repeatable actions, element state, or screenshots taken under matching conditions.

## Backend

Follow an actual API request, command or job. Compare the returned result and persistent side effects on success, failure and retry. For a duplicate-write issue, check the count and identity of saved records or files. For latency, compare the same input and load with a defined budget. Use test data and keep external effects isolated.

## Database

Use an isolated database. Verify stored values, ownership and unrelated rows after the operation. Include the retry or rollback that reproduces the issue. If migration or restoration is involved, begin with representative data from before the change and read it back after migration or recovery.

## Architecture and systems

Start with an observed problem in a real workflow. Trace the interfaces, dependencies or process lifecycle involved. Keep the workflow checks passing and measure the change using a relevant result such as smaller dependency reach, fewer duplicate code paths, lower startup time, or bounded disk growth. For cleanup, verify that resources are reclaimed after interruption. Avoid restructuring components that have no demonstrated role in the issue.
