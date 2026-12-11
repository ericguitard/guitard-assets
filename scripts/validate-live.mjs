import { readFile } from "node:fs/promises";
import path from "node:path";
import tls from "node:tls";

const root = process.cwd();
const manifest = JSON.parse(
  await readFile(path.join(root, "assets.manifest.json"), "utf8"),
);
const attempts = Math.max(
  1,
  Number.parseInt(process.env.LIVE_VALIDATE_ATTEMPTS ?? "1", 10),
);
const retryDelayMs = Math.max(
  0,
  Number.parseInt(process.env.LIVE_VALIDATE_DELAY_MS ?? "10000", 10),
);
const expectedDeploymentSha =
  process.env.EXPECTED_DEPLOYMENT_SHA ?? process.env.GITHUB_SHA;

function normalizedText(buffer) {
  return buffer.toString("utf8").replaceAll("\r\n", "\n");
}

function isTextResource(resource) {
  return (
    resource.contentType.startsWith("text/") ||
    resource.contentType === "image/svg+xml" ||
    resource.contentType.startsWith("application/manifest+json")
  );
}

async function request(base, pathname, method = "GET") {
  return fetch(new URL(pathname, base), {
    method,
    redirect: "manual",
    headers: {
      "Cache-Control": "no-cache",
      "User-Agent": "guitard-assets-validator/2.0",
    },
    signal: AbortSignal.timeout(15_000),
  });
}

function validateCertificate(hostname, minimumDays, failures) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    const socket = tls.connect(
      {
        host: hostname,
        port: 443,
        servername: hostname,
        rejectUnauthorized: true,
      },
      () => {
        const certificate = socket.getPeerCertificate();
        const validTo = Date.parse(certificate.valid_to);
        const remainingDays = (validTo - Date.now()) / 86_400_000;
        if (!Number.isFinite(remainingDays) || remainingDays < minimumDays) {
          failures.push(
            `TLS certificate must remain valid for at least ${minimumDays} days; found ${remainingDays.toFixed(1)}`,
          );
        }
        socket.end();
        finish();
      },
    );
    socket.setTimeout(15_000, () => {
      if (settled) return;
      failures.push("TLS certificate check timed out");
      socket.destroy();
      finish();
    });
    socket.on("error", (error) => {
      if (settled) return;
      failures.push(`TLS certificate check failed: ${error.message}`);
      finish();
    });
  });
}

function expectHeader(response, name, expected, pathname, failures) {
  const actual = response.headers.get(name);
  if (actual !== expected) {
    failures.push(
      `${pathname}: expected ${name} ${JSON.stringify(expected)}, found ${JSON.stringify(actual)}`,
    );
  }
}

function validateHsts(response, pathname, failures) {
  const value = response.headers.get("strict-transport-security") ?? "";
  const maxAge = Number.parseInt(
    value.match(/(?:^|;)\s*max-age=(\d+)/i)?.[1] ?? "",
    10,
  );
  if (
    !Number.isFinite(maxAge) ||
    maxAge < manifest.monitoring.hstsMinimumMaxAge
  ) {
    failures.push(
      `${pathname}: Strict-Transport-Security max-age must be at least ${manifest.monitoring.hstsMinimumMaxAge}, found ${JSON.stringify(value)}`,
    );
  }
  if (
    manifest.monitoring.hstsIncludeSubDomains &&
    !/;\s*includeSubDomains(?:;|$)/i.test(value)
  ) {
    failures.push(
      `${pathname}: Strict-Transport-Security must include includeSubDomains`,
    );
  }
  if (manifest.monitoring.hstsPreload && !/;\s*preload(?:;|$)/i.test(value)) {
    failures.push(
      `${pathname}: Strict-Transport-Security must include preload`,
    );
  }
}

function validateCommonHeaders(response, pathname, failures) {
  expectHeader(
    response,
    "access-control-allow-origin",
    manifest.headers.accessControlAllowOrigin,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "cross-origin-resource-policy",
    manifest.headers.crossOriginResourcePolicy,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "content-security-policy",
    manifest.headers.contentSecurityPolicy,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "x-content-type-options",
    manifest.headers.xContentTypeOptions,
    pathname,
    failures,
  );
  validateHsts(response, pathname, failures);
}

async function validateErrorResponse(
  response,
  pathname,
  expectedHtml,
  failures,
  { requireExactBody = false, requireEmptyBody = false } = {},
) {
  if (response.status !== 404) {
    failures.push(`${pathname}: expected 404, found ${response.status}`);
    return;
  }
  expectHeader(
    response,
    "content-type",
    manifest.errorDocument.contentType,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "cache-control",
    manifest.errorDocument.cacheControl,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "access-control-allow-origin",
    manifest.headers.accessControlAllowOrigin,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "cross-origin-resource-policy",
    manifest.errorDocument.crossOriginResourcePolicy,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "content-security-policy",
    manifest.headers.contentSecurityPolicy,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "x-content-type-options",
    manifest.headers.xContentTypeOptions,
    pathname,
    failures,
  );
  expectHeader(
    response,
    "permissions-policy",
    manifest.headers.permissionsPolicy,
    pathname,
    failures,
  );
  expectHeader(response, "referrer-policy", "no-referrer", pathname, failures);
  expectHeader(response, "x-frame-options", "DENY", pathname, failures);
  expectHeader(
    response,
    "x-robots-tag",
    "noindex, nofollow",
    pathname,
    failures,
  );
  validateHsts(response, pathname, failures);

  const missingData = Buffer.from(await response.arrayBuffer());
  if (requireEmptyBody && missingData.length !== 0) {
    failures.push(`${pathname}: HEAD response must not include a body`);
  }
  const missingHtml = normalizedText(missingData);
  if (requireExactBody && missingHtml !== expectedHtml) {
    failures.push(`${pathname}: custom 404 body does not match 404.html`);
  }
}

async function validateHeadResponse(
  response,
  pathname,
  contentType,
  cacheControl,
  failures,
) {
  if (response.status !== 200) {
    failures.push(
      `${pathname} with HEAD: expected 200, found ${response.status}`,
    );
    return;
  }
  expectHeader(response, "content-type", contentType, pathname, failures);
  expectHeader(response, "cache-control", cacheControl, pathname, failures);
  validateCommonHeaders(response, pathname, failures);

  const body = await response.arrayBuffer();
  if (body.byteLength !== 0) {
    failures.push(`${pathname}: HEAD response must not include a body`);
  }
}

async function validateOnce() {
  const failures = [];
  const origin = new URL(manifest.origin);
  const expectedErrorHtml = normalizedText(
    await readFile(path.join(root, manifest.errorDocument.path)),
  );

  await validateCertificate(
    origin.hostname,
    manifest.monitoring.minimumCertificateValidityDays,
    failures,
  );

  const rootResponse = await request(origin, "/");
  if (rootResponse.status !== 301) {
    failures.push(`/: expected 301, found ${rootResponse.status}`);
  }
  expectHeader(rootResponse, "location", manifest.rootRedirect, "/", failures);
  expectHeader(
    rootResponse,
    "content-security-policy",
    manifest.headers.contentSecurityPolicy,
    "/",
    failures,
  );
  expectHeader(
    rootResponse,
    "permissions-policy",
    manifest.headers.permissionsPolicy,
    "/",
    failures,
  );
  validateHsts(rootResponse, "/", failures);

  const redirectPath = `/${manifest.resources[0].path}`;
  const httpOrigin = new URL(manifest.origin);
  httpOrigin.protocol = "http:";
  const httpResponse = await request(httpOrigin, redirectPath);
  if (![301, 308].includes(httpResponse.status)) {
    failures.push(
      `${redirectPath} over HTTP: expected 301 or 308, found ${httpResponse.status}`,
    );
  }
  expectHeader(
    httpResponse,
    "location",
    new URL(redirectPath, manifest.origin).href,
    `${redirectPath} over HTTP`,
    failures,
  );

  const markerPath = `/${manifest.deploymentMarker.path}`;
  const markerResponse = await request(origin, markerPath);
  if (markerResponse.status !== 200) {
    failures.push(
      `${markerPath}: expected 200 deployment marker, found ${markerResponse.status}`,
    );
  } else {
    expectHeader(
      markerResponse,
      "content-type",
      manifest.deploymentMarker.contentType,
      markerPath,
      failures,
    );
    expectHeader(
      markerResponse,
      "cache-control",
      manifest.deploymentMarker.cacheControl,
      markerPath,
      failures,
    );
    validateCommonHeaders(markerResponse, markerPath, failures);
    try {
      const marker = JSON.parse(await markerResponse.text());
      if (marker.version !== 1) {
        failures.push(
          `${markerPath}: expected marker version 1, found ${JSON.stringify(marker.version)}`,
        );
      }
      if (!/^[0-9a-f]{40}$/i.test(marker.commit ?? "")) {
        failures.push(
          `${markerPath}: deployment commit is not a full commit SHA`,
        );
      } else if (
        expectedDeploymentSha &&
        marker.commit.toLowerCase() !== expectedDeploymentSha.toLowerCase()
      ) {
        failures.push(
          `${markerPath}: production is at ${marker.commit}, expected ${expectedDeploymentSha}`,
        );
      }
      if (!Number.isFinite(Date.parse(marker.deployedAt))) {
        failures.push(`${markerPath}: deployedAt is not a valid timestamp`);
      }
      const expectedSource =
        process.env.HOSTING_PROVIDER === "cloudflare-pages"
          ? "cloudflare-pages"
          : "github-pages-actions";
      if (marker.source !== expectedSource) {
        failures.push(
          `${markerPath}: expected source ${expectedSource}, found ${JSON.stringify(marker.source)}`,
        );
      }
    } catch (error) {
      failures.push(
        `${markerPath}: invalid deployment marker JSON (${error.message})`,
      );
    }
  }

  for (const resource of manifest.resources) {
    const pathname = `/${resource.path}`;
    const response = await request(origin, pathname);
    if (response.status !== 200) {
      failures.push(`${pathname}: expected 200, found ${response.status}`);
      continue;
    }
    expectHeader(
      response,
      "content-type",
      resource.contentType,
      pathname,
      failures,
    );
    expectHeader(
      response,
      "cache-control",
      resource.cacheControl,
      pathname,
      failures,
    );
    validateCommonHeaders(response, pathname, failures);

    const liveData = Buffer.from(await response.arrayBuffer());
    const localData = await readFile(path.join(root, resource.path));
    const matches = isTextResource(resource)
      ? normalizedText(liveData) === normalizedText(localData)
      : liveData.equals(localData);
    if (!matches) {
      failures.push(
        `${pathname}: deployed content does not match the committed file`,
      );
    }
  }

  const headResourcePaths = [
    "favicon.svg",
    "favicon-32x32.png",
    "robots.txt",
    "site.webmanifest",
  ];
  for (const relativePath of headResourcePaths) {
    const resource = manifest.resources.find(
      (candidate) => candidate.path === relativePath,
    );
    if (!resource) {
      failures.push(
        `HEAD validation target is missing from the manifest: ${relativePath}`,
      );
      continue;
    }
    const pathname = `/${relativePath}`;
    await validateHeadResponse(
      await request(origin, pathname, "HEAD"),
      pathname,
      resource.contentType,
      resource.cacheControl,
      failures,
    );
  }

  const markerHeadPath = `/${manifest.deploymentMarker.path}`;
  await validateHeadResponse(
    await request(origin, markerHeadPath, "HEAD"),
    markerHeadPath,
    manifest.deploymentMarker.contentType,
    manifest.deploymentMarker.cacheControl,
    failures,
  );

  const missingPath = `/missing-asset-${Date.now()}.png`;
  const missingResponse = await request(origin, missingPath);
  await validateErrorResponse(
    missingResponse,
    missingPath,
    expectedErrorHtml,
    failures,
    { requireExactBody: true },
  );

  await validateErrorResponse(
    await request(origin, missingPath, "HEAD"),
    missingPath,
    expectedErrorHtml,
    failures,
    { requireEmptyBody: true },
  );

  for (const relativePath of manifest.nonPublicPaths) {
    const pathname = `/${relativePath}`;
    await validateErrorResponse(
      await request(origin, pathname),
      pathname,
      expectedErrorHtml,
      failures,
    );
  }

  return failures;
}

let finalFailures = [];
for (let attempt = 1; attempt <= attempts; attempt += 1) {
  try {
    finalFailures = await validateOnce();
  } catch (error) {
    finalFailures = [`Unexpected live validation error: ${error.message}`];
  }
  if (!finalFailures.length) break;
  if (attempt < attempts) {
    console.warn(
      `Live validation attempt ${attempt}/${attempts} failed; retrying in ${retryDelayMs}ms.`,
    );
    await new Promise((resolve) => setTimeout(resolve, retryDelayMs));
  }
}

if (finalFailures.length) {
  console.error(
    `Live asset validation failed:\n\n${finalFailures.map((failure) => `- ${failure}`).join("\n")}`,
  );
  process.exitCode = 1;
} else {
  console.log(
    `Validated production freshness, ${manifest.resources.length} live resources, ${manifest.nonPublicPaths.length} non-public paths, deployed content, GET and HEAD behavior, redirects, TLS, HSTS, MIME types, caching, CORS, CSP, and the custom 404.`,
  );
}
