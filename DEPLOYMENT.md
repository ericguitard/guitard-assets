> Production hosting: Cloudflare Pages is active.
> The Pages project uses the same repository name, production branch `main`,
> Node 24, pinned pnpm, and `pnpm run check && DEPLOYMENT_SHA=$CF_PAGES_COMMIT_SHA pnpm run stage:pages`.
> Only `.pages` is published; previews are disabled. Cloudflare manages custom-domain
> certificate issuance and renewal. Existing hostname security/redirect rules remain active.
> Active repository variables are `HOSTING_PROVIDER=cloudflare-pages` and
> `CLOUDFLARE_PAGES_ORIGIN=guitard-assets.pages.dev` following successful cutover.
> The daily monitor then checks the managed origin, failing below seven days remaining
> (Cloudflare begins normal renewal around thirty days). Public TLS and behavior remain
> covered by the live validator. Do not disable strict TLS or certificate verification.
>
> Rollback: restore the proxied CNAME to `ericguitard.github.io`, unset the two provider
> variables, run the retained GitHub Pages deployment, and validate production.
> The GitHub origin must still have a valid certificate before routing back to it.
> Both custom domains have active managed certificates; live validators passed after cutover.
> GitHub Pages remains an inactive rollback origin. Its certificate may expire while
> unused: verify or recover that certificate before attempting any later rollback.
> The historical GitHub Pages setup and certificate recovery instructions follow.

# Validation, Deployment, and Repository Configuration

This document is the single source of truth for validation, release, hosting configuration, and rollback procedures for `assets.guitard.ca`.

`assets.manifest.json` defines every public resource path, expected MIME type, cache policy, and image dimension. Pull requests run the repository checks, while production deploys only the resources declared in that manifest.

This guide configures `guitard-assets` so that pull requests are validated, production deploys only after validation, Cloudflare is purged after deployment, and the public origin is smoke-tested after every release and once per day.

## 1. Prepare and Validate a Change

1. On GitHub, upload the changed files to a new branch created from the current `main` branch. GitHub web commits are signed by GitHub and satisfy the signed commit rule.
2. Install Node.js 24 and pnpm 11.23.0.
3. Run:

   ```text
   pnpm install --frozen-lockfile
   pnpm run check
   pnpm run stage:pages
   ```

4. Open a pull request for the web-upload branch.
5. Confirm the `Validate / Validate repository` check runs automatically and succeeds.

## 2. Configure the GitHub Pages source

Before merging the pull request:

1. Open the repository on GitHub.
2. Go to **Settings → Pages**.
3. Under **Build and deployment**, set **Source** to **GitHub Actions**.
4. Keep the custom domain set to `assets.guitard.ca`.
5. Keep **Enforce HTTPS** enabled.

The current production deployment remains available while the new workflow is prepared. The next push to `main` will run `.github/workflows/deploy.yml`.

## 3. Protect `main`

Open **Settings → Rules → Rulesets → Protect main** and retain the current rules:

- Restrict deletions
- Require linear history
- Require signed commits
- Block force pushes

Add these rules after the pull-request validation check has appeared once:

1. **Require a pull request before merging**.
2. Set required approvals to `0` for a solo-maintainer repository, or `1` when a second reviewer is available.
3. Enable **Require conversation resolution before merging**.
4. Add **Require status checks to pass**.
5. Select `Validate / Validate repository`.
6. Enable the option requiring the branch to be current before merging, if it is available for the repository plan.

Do not add a bypass unless an emergency release procedure requires one.

## 4. Protect the Pages environment

1. Go to **Settings → Environments**.
2. Open or create the `github-pages` environment.
3. Under deployment branches and tags, allow only `main`.
4. For a solo maintainer, leave required reviewers disabled. For a team, add a reviewer and prevent self-review if independent approval is required.

The deploy job already grants only `contents: read`, `pages: write`, and `id-token: write` to the step that publishes the Pages artifact.

Under **Settings → Actions → General**:

1. Keep GitHub-authored actions enabled. The workflows do not require any third-party actions.
2. Set the default workflow permission to **Read repository contents and packages**.
3. Leave **Allow GitHub Actions to create and approve pull requests** disabled unless a separate automation explicitly requires it.

## 5. Configure the Cloudflare cache-purge credential

The purge is optional but recommended because it prevents a previously cached 404 or asset from surviving a deployment.

1. In Cloudflare, create a custom API token.
2. Grant only **Zone → Cache Purge → Purge**.
3. Restrict the token to the `guitard.ca` zone.
4. Copy the zone ID from the Cloudflare zone overview.
5. In GitHub, go to **Settings → Secrets and variables → Actions**.
6. Create repository secret `CLOUDFLARE_API_TOKEN` containing the token.
7. Create repository variable `CLOUDFLARE_ZONE_ID` containing the zone ID.

The workflow purges only exact URLs: declared public resources, the generated deployment marker, the root and error document, versioned query-string variants, and non-public paths that could have been cached by an earlier deployment. It batches requests at Cloudflare's 100-URL limit. If either value is absent, the purge is skipped and the smoke test still runs with retries.

## 6. Configure Cloudflare delivery rules

### DNS and TLS

Confirm the following existing settings:

1. The `assets` DNS record is a proxied CNAME to `ericguitard.github.io`.
2. SSL/TLS mode is **Full (strict)**.
3. **Always Use HTTPS** is enabled.
4. HSTS sends at least `max-age=31536000; includeSubDomains; preload`.

### Origin certificate recovery

Cloudflare's public TLS certificate and GitHub Pages' origin certificate are
independent. On 2026-10-11 the live monitor returned HTTP 526 because the Pages
certificate for `assets.guitard.ca` expired on 2026-10-10 at 23:31:08 UTC. All
four Pages IPv4 origins presented the expired certificate. Cached assets and
edge redirects continued working, so a successful favicon request or public
TLS handshake did not establish origin health.

The daily workflow now runs `node scripts/validate-origin-tls.mjs`. It resolves
`ericguitard.github.io` directly, connects to every returned IPv4 address using
the custom hostname as TLS SNI, requires normal certificate verification, and
fails when fewer than 30 days remain. It does not fetch site content or replace
the public service checks; both steps run even when the origin check fails.
Check Actions failure notifications and address this warning before expiration.

To recover a failed renewal or an expired certificate:

1. Inspect **Settings → Pages** in this repository for the custom domain, DNS
   check result and certificate provisioning status. Inspect Cloudflare DNS and
   rules for this hostname. The proxy can conceal the Pages DNS target; redirects,
   challenges or origin TLS enforcement can interfere with HTTP validation.
   The exact renewal blocker must be confirmed in these dashboards.
2. Confirm the CNAME target is `ericguitard.github.io`, there are no conflicting
   records, and CAA permits `letsencrypt.org` (it did during this incident).
3. Arrange a maintenance window if DNS-only routing is needed for issuance:
   it temporarily bypasses Cloudflare response headers and redirects, and the
   expired Pages certificate remains unusable until issuance completes. In
   Pages, recheck DNS; remove and re-add the same custom domain only if needed
   to restart HTTPS provisioning. GitHub documents that issuance can take an hour.
4. Confirm the new certificate passes `node scripts/validate-origin-tls.mjs`
   on every origin before restoring proxied delivery. Keep Full (strict) and
   Enforce HTTPS enabled for normal production traffic.
5. Restore and verify the response rules, then run `node scripts/validate-live.mjs`
   with `EXPECTED_DEPLOYMENT_SHA` set to the deployed commit. Rerun the daily
   workflow to verify both certificate and public service checks.

A redeploy, cache purge, longer retries or accepting HTTP 526 does not repair
certificate renewal. If proxying prevents reliable renewal, resolve that hosting
configuration or plan a migration to a host with integrated certificate management;
repeated manual renewal is not a permanent fix. Do not weaken origin TLS validation
to hide the failure.

References: [GitHub custom-domain HTTPS troubleshooting](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/troubleshooting-custom-domains-and-github-pages)
and [Cloudflare HTTP 526](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-526/).

Recovery on 2026-10-11 succeeded after approved temporary DNS-only routing and
removing/re-adding the custom domain in Pages. The replacement certificate was
verified on all four origins and expires 2027-01-09 at 17:58:38 UTC. Cloudflare
proxying and Pages HTTPS enforcement were restored. Production validation run
38156506228, attempt 2, passed. This proves recovery, not future automatic renewal
through the proxy; the advance-expiry monitor remains necessary.

### Renewal recovery on 2026-12-10

An MTA-STS advance-expiry warning prompted a check of both Pages sites while
their existing certificates were still valid. GitHub Pages reported `bad_authz`
for this hostname.
During an explicitly approved maintenance window, the existing CNAME was changed
temporarily to DNS-only, and the same verified custom domain was removed and
re-added in Pages. GitHub then confirmed valid DNS, HTTPS eligibility, and no CAA
error, and issued a replacement certificate.

The renewed certificate was chain-verified on all four GitHub Pages IPv4 origins
and expires 2027-03-11 at 03:37:31 UTC (March 10 in America/Toronto).
Pages HTTPS enforcement and Cloudflare proxying were restored; Full (strict) TLS
remained enabled. The CNAME target, public assets, and security
rules were preserved. Production and origin-certificate checks must pass
after restoration, including reruns of any checks affected by maintenance.

This is a verified renewal recovery, not proof that future automatic renewal
works through the proxy. Retain the 30-day advance-expiry monitor and arrange a
maintenance window if another renewal warning occurs.

### Redirect Rules

Keep or create a 301 redirect rule named `assets.guitard.ca (redirect)` matching:

```text
lower(http.host) eq "assets.guitard.ca"
and http.request.method in {"GET" "HEAD"}
and http.request.uri.path eq "/"
```

Redirect to `https://guitard.ca/` and do not preserve the query string.

### Response Header Transform Rules - Content Security Policy

Create a Response Header Transform Rule named `assets.guitard.ca (content security policy)` matching:

```text
lower(http.host) eq "assets.guitard.ca"
```

Use **Set static** for:

| Header | Value |
| --- | --- |
| `Content-Security-Policy` | `default-src 'none'; script-src 'none'; script-src-attr 'none'; connect-src 'none'; style-src 'self'; img-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'` |

Keep this rule scoped to the hostname so the policy applies to successful, redirect, and error responses.

### Response Header Transform Rules - Response Headers

Create a later Response Header Transform Rule named `assets.guitard.ca (response headers)` matching:

```text
lower(http.host) eq "assets.guitard.ca"
and http.request.method in {"GET" "HEAD"}
and http.response.code in {200 206 304}
```

Use **Set static** for:

| Header | Value |
| --- | --- |
| `Access-Control-Allow-Origin` | `*` |
| `Cross-Origin-Resource-Policy` | `cross-origin` |
| `X-Content-Type-Options` | `nosniff` |

### Response Header Transform Rules - 404 Headers

Create a later Response Header Transform Rule named `assets.guitard.ca (404 headers)` matching:

```text
lower(http.host) eq "assets.guitard.ca"
and http.request.method in {"GET" "HEAD"}
and http.response.code in {404}
```

Use **Set static** for:

| Header | Value |
| --- | --- |
| `Access-Control-Allow-Origin` | `*` |
| `Cache-Control` | `max-age=600, no-transform` |
| `Content-Type` | `text/html; charset=utf-8` |
| `Cross-Origin-Resource-Policy` | `same-site` |
| `Referrer-Policy` | `no-referrer` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `X-Robots-Tag` | `noindex, nofollow` |

Keep the three asset-specific Response Header Transform Rules in this order:

1. `assets.guitard.ca content security policy`
2. `assets.guitard.ca response headers`
3. `assets.guitard.ca 404 headers`

Later matching Transform Rules can overwrite values set by earlier rules. This order keeps the content security policy on every response, assigns cross-origin delivery headers to successful assets, and makes the custom 404 response self-contained. The `Cache-Control` value in the 404 rule controls the visitor-facing response header only; Response Header Transform Rules run after Cloudflare makes its edge-cache decision.

Keep **Web Analytics → Automatic Setup** disabled for the `guitard.ca` zone. Automatic setup injects a JavaScript beacon into HTML responses on every subdomain, which conflicts with the intentionally script-free asset-host CSP. If browser-based Web Analytics is needed on the main website, use manual setup on `guitard.ca` only. The `no-transform` directive on the custom 404 response also prevents Cloudflare JavaScript Detections and other intermediary body transformations from modifying the error document.

### Asset Cache Policy

Keep the Cloudflare browser cache lifetime at four hours for stable asset names. The later 404 response rule overrides the visitor-facing error cache header to 10 minutes. On the Free plan, do not configure a matching 10-minute Edge Cache TTL: the minimum explicit Edge Cache TTL is two hours. Leave 404 edge behavior to origin cache control. When a previously missing URL is published as an asset, the deployment's targeted purge removes the cached miss. See Cloudflare's [Edge and Browser Cache TTL](https://developers.cloudflare.com/cache/how-to/edge-browser-cache-ttl/) and [Response Header Transform Rules](https://developers.cloudflare.com/rules/transform/response-header-modification/) documentation.

After changing rules, purge the affected URLs or purge the `assets.guitard.ca` hostname once.

## 7. Configure repository security and automation

Under **Settings → Code security and analysis**:

1. Enable the dependency graph.
2. Enable Dependabot alerts and security updates.
3. Enable secret scanning and push protection when available.
4. Optionally enable CodeQL default setup for JavaScript.

Dependabot checks npm dependencies each weekday and pinned GitHub Actions weekly.
Automatic merging is limited to verified Dependabot npm dependency-only updates
after unprivileged validation succeeds. The policy rejects workflow, application,
agent-policy, install-script, configuration, dependency-source, major-version,
and mixed-author or unverified-commit changes. GitHub Actions updates require
explicit code review. The privileged follow-up checks out only trusted policy
code from `github.workflow_sha`, without persisted credentials; never check out
pull-request code or execute pull-request artifacts in that job.

Under repository **General** settings, use:

- Description: `Static brand and identity assets for Guitard Inc.`
- Website: `https://assets.guitard.ca`
- Suggested topics: `assets`, `branding`, `cloudflare`, `github-pages`

Issues may remain disabled because `SECURITY.md` provides a private reporting channel.

## 8. Merge and verify the first deployment

1. Merge the pull request after `Validate / Validate repository` succeeds.
2. Open **Actions → Deploy production**.
3. Confirm the jobs complete in this order:

   ```text
   Validate before deployment
   → Package Pages artifact
   → Deploy GitHub Pages
   → Purge and validate production
   ```

4. Confirm the Cloudflare purge step ran when the token and zone variable were configured.
5. Run **Actions → Validate production → Run workflow** once manually.
6. Confirm the workflow validates the exact deployment commit, all declared resources and non-public paths, content equality, representative `GET` and `HEAD` behavior, HTTP-to-HTTPS and root redirects, redirect CSP/HSTS, TLS lifetime, MIME types, cache headers, CORS, CSP, and the exact custom 404 response.

The scheduled monitor then runs daily at 11:27 UTC. GitHub may delay scheduled workflows during periods of high load, so the post-deployment smoke test remains the primary release check.

## 9. Ongoing asset changes

For every new or renamed public file:

1. Add or update its entry in `assets.manifest.json`.
2. Include MIME type and cache policy.
3. Include exact width and height for PNG files.
4. Keep `site.webmanifest` aligned when changing favicon or application-icon files.
5. Run `pnpm run check` and `pnpm run stage:pages`.
6. Open a pull request and wait for validation.

An undeclared public image, stylesheet, icon, or `robots.txt` file causes CI to fail. Files not declared in the manifest are not included in the Pages artifact.

## 10. Rollback

If the custom deployment fails after merge:

1. Revert the merge with a new signed commit or pull request.
2. Run **Deploy production** manually on the reverted `main` branch.
3. If necessary, temporarily switch **Settings → Pages → Source** back to deployment from `main` while investigating.
4. Purge the affected Cloudflare URLs after the rollback deploys.

## Verify automatic Git deployments

After a main-branch merge, confirm the Cloudflare Pages deployment was triggered
by `github:push` and publishes the matching main revision. A successful manually
started build proves artifact deployment, but does not verify the Git event
connection. The installed Cloudflare Workers and Pages app must include this
repository and production deployments must be enabled. Keep branch protections
and required validation in place when testing that connection.

Managed custom-domain certificate renewal is independent of Git push events;
Cloudflare renews the serving certificates even when no content is deployed.
