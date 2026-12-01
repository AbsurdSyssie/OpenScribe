# Cloudflare overnight page fallback

The standalone Worker in [`deploy/cloudflare-overnight/`](../deploy/cloudflare-overnight/) fetches the origin first for eligible browser document navigations on the apex hostname at all hours. Successful responses, redirects and client errors pass through unchanged. If the fetch returns a 5xx response or throws, the Worker serves a self-contained notice. It preserves a returned 5xx status and uses 502 when the fetch throws. During scheduled downtime, the Worker waits up to three seconds for origin response headers. If that deadline expires, it cancels the fetch and returns the scheduled notice with HTTP 504. A response received in time can finish streaming normally. During opening hours, the origin uses Cloudflare’s usual timeout.

The Worker uses `Europe/London`, including daylight-saving changes, to select the notice. During weekday nights from 19:00 to 07:00, it says around 7 am. From Friday at 19:00 until Monday at 07:00, it says OpenScribe is offline over the weekend and expects to return Monday at 7 am. At other times, it says the service is temporarily unavailable without a reopening estimate.

## Current deployment

The production route is `https://openscribe.co.uk/*`, recorded in `wrangler.toml`. It covers browser deep links and URLs with query strings on the apex hostname. Live checks on 25 November 2026 returned the overnight notice on the homepage, an admin URL with a query string, and the workspace in about 3.1 seconds.

The Worker requires `GET`, `Accept: text/html`, `Sec-Fetch-Mode: navigate`, and `Sec-Fetch-Dest: document`. API, static asset, health, and infrastructure paths pass through. Uploads, background requests, and WebSocket upgrades also pass through without the notice or shorter timeout. A browser that omits Fetch Metadata headers will also pass through. Notice responses use `Cache-Control: no-store, no-cache, must-revalidate`; the response includes no patient or account data. The HTML has inline CSS and an inline feather mark, with the centred prototype's solid panel, teal circular mark, and slow colour motion only when reduced motion is not requested. No third-party asset request is needed.

## Initial rollout

Scope the route to the HTTPS apex hostname. Keep `workers_dev` and preview URLs disabled in the production config.

Before attachment:

1. Confirm the root hostname resolves through the intended Cloudflare zone and that the origin is healthy.
2. Deploy a preview version using a separate temporary Wrangler config; the checked-in config records the production route and disables workers.dev/preview URLs.
3. Verify a synthetic deep-link document navigation shows the scheduled notice for an upstream error during an offline-window test, including `no-store`; verify a successful daytime root navigation and excluded and non-navigation requests pass through unchanged, and simulate a daytime origin error to verify the outage page and error status. Check Monday morning, weekday mornings, Friday evening, Saturday, and Sunday boundaries in `Europe/London`.
4. Attach the apex route after the schedule and smoke checks are accepted. Do not change origin routing, authentication, or application availability settings as part of this rollout.

To roll back, remove only the Worker's apex route attachment in Cloudflare and remove that route from the checked-in Wrangler config before the next deployment. This immediately restores normal delivery from the origin; the Worker code and deployment can remain available for investigation. Confirm the route is detached and that a synthetic page navigation reaches the origin. Do not delete unrelated Cloudflare routes or alter the origin as rollback steps.

The confirmed schedule is fixed in code at 19:00–07:00. The weekday/weekend policy is fixed: the weekday start applies Monday through Friday, while the weekend remains closed continuously from Friday 19:00 through Monday 07:00. Changing the policy requires updating the code, expected-reopening copy, and focused tests together. Confirm and record any schedule change before deployment.

Focused local logic checks run with:

```sh
node deploy/cloudflare-overnight/src/index.test.mjs
```

The production route is attached as described above. Repository changes do not perform future Cloudflare deployment or route mutation automatically.
