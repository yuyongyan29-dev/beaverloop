# Release one application through an authorized gateway

English · [简体中文](README.zh-CN.md)

Use this command for a project that already has a deployment gateway and can report its running revision and readiness. Confirm the application authorized for this release, the verified target commit, the known healthy commit, and the gateway and health URLs. The command requests a revision switch. The existing gateway handles builds, artifact verification, and traffic changes.

The URLs and commits below are placeholders. Use your project's actual values. Store the receipt in an existing writable directory. If the gateway requires authentication, supply existing credentials in the designated environment variable. The client sends them only to the gateway.

```sh
python -m self_improve.deployment \
  --app catalog \
  --gateway-url https://deploy.example.org/apps/catalog \
  --app-url https://catalog.example.org/health/version \
  --previous-sha 1111111111111111111111111111111111111111 \
  --target-sha 2222222222222222222222222222222222222222 \
  --token-env CATALOG_DEPLOY_TOKEN \
  --record ./catalog-release.json
```

`--wait-seconds` controls the readiness window after switching. It defaults to 30 seconds and accepts 0–600. Use HTTPS for both endpoints. A local exercise can use an explicit loopback IP over HTTP. The two endpoints can use different domains. Provide final URLs that respond directly.

## Gateway protocol

1. Send `GET` to the gateway. It returns HTTP 200, the JSON below, and a strong `ETag` such as `"generation-17"`. `app_url` must match the supplied health URL. `operation` identifies the last write. An existing initial release can use any known identifier.
2. Send `PUT` to the same URL with `app`, `app_url`, the target `sha`, and a unique `operation`. Include the previous `If-Match` value and set `Idempotency-Key` to `operation`. In one transaction, the gateway verifies the application, authorization, and version marker, records the operation, and switches the revision. Return 200 or 204 on success. Return 412 and retain the current revision if the marker mismatches.
3. Generate a new strong `ETag` for each successful write, including redeploying the same commit. Update the operation identifier too. A `GET` immediately after success must observe the write. The client checks the returned commit, operation, and new marker.

```json
{
  "app": "catalog",
  "app_url": "https://catalog.example.org/health/version",
  "sha": "1111111111111111111111111111111111111111",
  "operation": "previous-release"
}
```

## Application health protocol

The running application serves its name, full commit, and boolean `ready` at the health URL. Return HTTP 200 when ready. A pending application can return 200 or 503 with the same JSON format. For multiple instances, provide a health result that represents readiness for this release. Disable caching on gateway and health responses to prevent stale readings.

```json
{
  "app": "catalog",
  "sha": "2222222222222222222222222222222222222222",
  "ready": true
}
```

## Results, rollback, and recovery

- Exit 0 means both the gateway and the running application confirmed the target revision. The receipt is `complete`.
- Exit 2 means the application explicitly reported the target revision as unready at the end of the window. The client confirmed the operation marker, conditionally rolled back, and read the previous revision as ready. The receipt is `rolled_back`.
- Exit 1 means the operation needs verification. If the health endpoint is unreachable, reports another revision, or another deployment took over, the client keeps the last confirmed phase. Run again with the same receipt and arguments after connectivity returns. If the connection failed after the gateway accepted the request, use the operation recorded by the gateway.
- Running a completed operation again only verifies the result. For a separate release, use a new receipt and reconfirm the previous and target revisions.

The gateway must support conditional writes, a fresh version marker for each write, operation ownership, and readiness reported by the running application before automatic rollback can be used.
