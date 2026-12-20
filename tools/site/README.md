# Dark Factory hosted dashboard

The Linux service terminates no TLS itself. Run it behind Nginx on factory.guiced.net. It binds to loopback on port 18765. It serves read-only archive snapshots and live aggregate counts. Administration, account changes and execution remain on the local Java factory. The service never opens an inbound connection to that host.

## Build and verify

Use a current Go toolchain. The site has no third-party modules.

```sh
go test tools/site/main.go tools/site/main_test.go
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o target/factory-inbox tools/site/main.go
```

## Service configuration

- Use a dedicated unprivileged account. Keep the public JWebMP assets separate from the data directory. Serve only the generated browser bundle and its referenced icons and Web Awesome assets from the public document root.
- Supply three files via systemd LoadCredential. Use `signing` for the GitHub webhook secret, `access` for a separate random inbox key, and `login` for the hosted login file containing two lines, `username=gedmarc` and `password=<generated value>`. Restrict source files to the host administrator. Keep both secrets at least 32 bytes long. Local login verification uses its own salted password hash. Rotate both login stores together.
- Proxy only POST /api/github/webhook, POST /api/github/inbox, GET /api/monitor/history, GET /api/monitor/projects, GET /api/monitor/activity and POST /api/monitor/login and logout. Preserve headers and raw bodies. Allow 2 MiB for the webhook and at least 25 seconds for inbox reads. Rate-limit login at the proxy. Never cache authenticated responses.
- The webhook endpoint verifies HMAC-SHA256 and queues up to 32 messages in memory. The factory consumes them over authenticated HTTPS and checks the signature again. It ignores duplicate delivery IDs in a bounded cache. The local fallback timer handles interrupted or missed delivery.
- Store the public and owner projections separately in `/srv/factory-dashboard/data/public` and `/srv/factory-dashboard/data/owner`. Each contains `index.json` from the corresponding local projects API and one JSON detail file per issue, named by the lowercase SHA-256 hex digest of its node ID. Export public data without a session. Verify that all public issues have PUBLIC visibility. Keep the data outside the document root and restrict access to the service account. Refreshing the browser rereads these files. Only the activity counters are live.
- Verify that anonymous issue detail requests for private nodes return 404, that logout invalidates the session, and that unsigned webhooks return 401. Check the GitHub delivery response and the local last signed delivery time independently.
