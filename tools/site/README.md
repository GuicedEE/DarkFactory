# Dark Factory hosted dashboard

The Linux service terminates no TLS itself. Run it behind Nginx on factory.guiced.net. It binds to loopback on port 18765. It serves the Angular production distribution, read-only archive snapshots, live aggregate counts and board administration for the configured operator. Account changes, execution policy and job execution stay on the Java factory. Only the Java factory initiates synchronization.

## Build and verify

Use a current Go toolchain. The site has no third-party modules.

```sh
go test tools/site/main.go tools/site/boards.go tools/site/main_test.go
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o target/factory-boards tools/site/main.go tools/site/boards.go
```

## Service configuration

- Use a dedicated unprivileged account. Keep the public JWebMP assets separate from the data directory. Serve only the generated browser bundle and its referenced icons and Web Awesome assets from the public document root.
- Supply three files via systemd LoadCredential. Use `signing` for the GitHub webhook secret, `access` for a separate random inbox key, and `login` for the hosted login file containing two lines, `username=<operator-name>` and `password=<generated value>`. Restrict source files to the host administrator. Keep both secrets at least 32 bytes long. Local login verification uses its own salted password hash. Rotate both login stores together.
- Proxy only POST /api/github/webhook, POST /api/github/inbox, GET /api/monitor/history, GET /api/monitor/projects, GET /api/monitor/activity, POST /api/monitor/login and logout, GET /api/monitor/admin/settings, POST /api/monitor/admin/boards and POST /api/boards/sync. Preserve headers and raw bodies. Allow 2 MiB for the webhook and at least 25 seconds for inbox reads. Rate-limit login at the proxy. Never cache authenticated responses.
- The webhook endpoint verifies HMAC-SHA256 and queues up to 32 messages in memory. The factory consumes them over authenticated HTTPS and checks the signature again. It ignores duplicate delivery IDs in a bounded cache. The local fallback timer handles interrupted or missed delivery.
- Store the public and owner projections separately in `/srv/factory-dashboard/data/public` and `/srv/factory-dashboard/data/owner`. Each contains `index.json` from the corresponding local projects API and one JSON detail file per issue, named by the lowercase SHA-256 hex digest of its node ID. Export public data without a session. Verify that all public issues have PUBLIC visibility. Keep the data outside the document root and restrict access to the service account. Refreshing the browser rereads these files. Only the activity counters are live.
- Verify that anonymous issue detail requests for private nodes return 404, that logout invalidates the session, and that unsigned webhooks return 401. Check the GitHub delivery response and the local last signed delivery time independently.

## Board administration

Set `FACTORY_SITE_BOARDS=true` on the Java service to opt in. The factory sends only board metadata, active state, allowed models and agent choices to `POST /api/boards/sync` over HTTPS. This uses the same endpoint host and access file as the webhook inbox. Allow a 1 MiB body on this route and preserve Authorization. Keep the webhook signing key separate.

The Angular dashboard checks the server capability header and uses the existing Administration button. The Go backend verifies the authenticated operator session for each read and change. For changes it also checks the origin, same-origin fetch metadata, JSON content type and administration header. Synchronization must be current within 15 seconds. One change may be outstanding. It is offered once and acknowledged by ID, then the site returns the updated board state. On timeout, refresh before retrying.

Available controls are start, stop, fallback minutes, concurrency, model within the assigned provider and effort. Only known boards and existing agent names are eligible. The factory verifies revisions and applies its local configuration checks. Workspaces, test commands, source files, model endpoints, runner credentials and agent instructions stay local. Switching a board from MONITOR to RUN requires local configuration. Neither a shell nor a generic remote execution API is exposed.

For deployment, publish the generated Angular browser index and its referenced hashed JS and CSS files alongside the existing self-hosted assets. Deploy the matching Go binary and enable the synchronization route before opting the factory in. No WebAssembly runtime is required.
