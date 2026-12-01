'use strict';

/**
 * `cogito-page:`, the scheme a page of the project's gallery is read through.
 *
 * `cogito-page://<id>/<path>` is a file of the page's latest version and
 * `cogito-page://<id>/@<n>/<path>` one of version n; an empty path is the page's entry. Each
 * page is its own origin (`cogito-page://<id>`), so its storage is its own and no page can
 * read another. The bytes come from the core (host.js), never from disk here.
 *
 * Pure: no Electron. The contract is cogito-lab research/2026-12-01-artifacts/DESIGN.md
 * (sections 2, 3 and 8).
 */

const SCHEME = 'cogito-page';

/** Electron's privileged entry, registered with `cogito-file` in one call before ready.
 * Never bypassCSP, corsEnabled or allowServiceWorkers. */
const PRIVILEGED = Object.freeze({
  scheme: SCHEME,
  privileges: Object.freeze({ standard: true, secure: true, supportFetchAPI: true, codeCache: true, stream: true }),
});

/** A page id, also the URL's host: 10 of [a-z0-9]. */
const PAGE_ID = /^[a-z0-9]{10}$/;
/** One part of a published path (DESIGN section 2). */
const PART = /^[\p{L}\p{N}._\-~ ()+,]+$/u;
const MAX_PARTS = 8;
const MAX_PATH = 255;
const MAX_VERSION = 1_000_000_000;

/** The hosts a page may load from, by use (the core's list, DESIGN section 3). */
const CDN_SCRIPT_HOSTS = Object.freeze(['cdnjs.cloudflare.com', 'cdn.jsdelivr.net', 'unpkg.com', 'cdn.tailwindcss.com', 'code.jquery.com']);
const STYLE_HOSTS = Object.freeze([...CDN_SCRIPT_HOSTS, 'fonts.googleapis.com']);
const FONT_HOSTS = Object.freeze(['fonts.gstatic.com', 'cdnjs.cloudflare.com', 'cdn.jsdelivr.net', 'unpkg.com']);
const ANY_HOST = Object.freeze([...new Set([...STYLE_HOSTS, ...FONT_HOSTS])]);
/** Every host a page may load from, for any use. */
const ALLOWED_HOSTS = ANY_HOST;

/** The hosts allowed for each webRequest resource type; a type not listed loads nothing
 * over https. `other` is what Chromium calls a preload or a source it cannot type. */
const HOSTS_BY_TYPE = Object.freeze({
  script: new Set(CDN_SCRIPT_HOSTS),
  stylesheet: new Set(STYLE_HOSTS),
  font: new Set(FONT_HOSTS),
  other: new Set(ANY_HOST),
});

/** Schemes a page's requests may use besides https to the hosts above. */
const LOCAL_SCHEMES = new Set([`${SCHEME}:`, 'data:', 'blob:', 'about:']);

/** The policy every page is served with when the core's answer carries none (the core's
 * `PAGE_CSP`, the same string). */
const PAGE_CSP =
  "default-src 'none'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com https://cdn.tailwindcss.com https://code.jquery.com; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com; font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com; img-src 'self' data: blob:; media-src 'self' data: blob:; connect-src 'self'; worker-src 'self' blob:; frame-src 'self' blob: data:; child-src 'self' blob:; form-action 'none'; base-uri 'self'; object-src 'none'; frame-ancestors 'self'";

const isPageId = (value) => typeof value === 'string' && PAGE_ID.test(value);

/** `'latest'`, or a version number from 1. */
function isVersion(value) {
  return value === 'latest' || (Number.isInteger(value) && value >= 1 && value <= MAX_VERSION);
}

/** Whether `parts` is a published path (DESIGN section 2). */
function validParts(parts) {
  if (!parts.length || parts.length > MAX_PARTS || parts.join('/').length > MAX_PATH) return false;
  return parts.every((part) => part !== '..' && PART.test(part) && !/^[.@ ]/.test(part));
}

/** The URL of `path` in version `version` of page `id`. Throws on anything else. */
function pageUrl(id, version = 'latest', path = '') {
  if (!isPageId(id)) throw new Error('bad page id');
  if (!isVersion(version)) throw new Error('bad version');
  const parts = path ? String(path).split('/') : [];
  if (parts.length && !validParts(parts)) throw new Error('bad path');
  const at = version === 'latest' ? '' : `@${version}/`;
  return `${SCHEME}://${id}/${at}${parts.map(encodeURIComponent).join('/')}`;
}

/**
 * `url` as `{id, version, path}`, where `version` is `'latest'` or a number and `path` is ''
 * for the entry; null when it is not a page URL. The query and fragment are the page's own.
 */
function parsePageUrl(url) {
  let parsed;
  try {
    parsed = new URL(String(url));
  } catch {
    return null;
  }
  if (parsed.protocol !== `${SCHEME}:` || parsed.username || parsed.password || parsed.port) return null;
  const id = parsed.hostname;
  if (!isPageId(id)) return null;
  let parts;
  try {
    parts = parsed.pathname.replace(/^\//, '').split('/').map(decodeURIComponent);
  } catch {
    return null;
  }
  let version = 'latest';
  const head = /^@([1-9]\d{0,9})$/.exec(parts[0] || '');
  if (head) {
    version = Number(head[1]);
    if (version > MAX_VERSION) return null;
    parts = parts.slice(1);
  }
  if (parts.length === 1 && parts[0] === '') parts = [];
  if (parts.length === 0) return { id, version, path: '' };
  if (!validParts(parts)) return null;
  return { id, version, path: parts.join('/') };
}

/** Whether `url` is page `id`'s own origin; a blob: URL counts by the origin inside it. */
function sameOrigin(url, id) {
  let parsed;
  try {
    parsed = new URL(String(url));
  } catch {
    return false;
  }
  if (parsed.protocol === 'blob:') return sameOrigin(parsed.pathname, id);
  return parsed.protocol === `${SCHEME}:` && parsed.hostname === id && !parsed.username && !parsed.password && !parsed.port;
}

/**
 * Whether a page's request may go out: `cogito-page:`, `data:`, `blob:` and `about:`, or
 * https to a host allowed for its resource type (`script`, `stylesheet`, `font`, `other`).
 * `pageId`, when known, is the page that asked: it may read only its own origin.
 */
function allowRequest(url, resourceType = '', pageId = null) {
  let parsed;
  try {
    parsed = new URL(String(url));
  } catch {
    return false;
  }
  if (LOCAL_SCHEMES.has(parsed.protocol)) {
    if (parsed.protocol === `${SCHEME}:` && pageId) return parsed.hostname === pageId;
    return true;
  }
  if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
  if (parsed.port && parsed.port !== '443') return false;
  const hosts = HOSTS_BY_TYPE[resourceType];
  return Boolean(hosts && hosts.has(parsed.hostname));
}

/** An http(s) address a page tried to reach, worth offering to the person, or null. */
function offerable(url) {
  if (typeof url !== 'string' || url.length > 2048) return null;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (!parsed.hostname || parsed.username || parsed.password) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

module.exports = {
  SCHEME,
  PRIVILEGED,
  PAGE_ID,
  PAGE_CSP,
  CDN_SCRIPT_HOSTS,
  STYLE_HOSTS,
  FONT_HOSTS,
  ALLOWED_HOSTS,
  isPageId,
  isVersion,
  pageUrl,
  parsePageUrl,
  sameOrigin,
  allowRequest,
  offerable,
};
