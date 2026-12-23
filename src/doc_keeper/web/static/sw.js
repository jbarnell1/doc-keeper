/* Doc Keeper service worker.
 *
 * - Pages and API calls always go to the network, so an outage shows as an honest error instead
 *   of a stale page (Listener ADR-037). Only versioned static assets are cached.
 * - The Android Share menu POSTs to /share-target; we keep the files on the phone as a draft and
 *   open the capture screen so the owner can confirm or add details.
 * - Background Sync and page messages flush the offline capture queue.
 * Works at any mount point: BASE comes from this script's own URL (/docs/sw.js -> /docs).
 */
var BASE = self.location.pathname.replace(/\/sw\.js$/, "");
var VERSION = new URL(self.location.href).searchParams.get("v") || "dev";
var CACHE = "dk-static-" + VERSION;

importScripts(BASE + "/static/js/queue.js?v=" + VERSION);

var PRECACHE = [
  "/static/css/app.css", "/static/js/app.js", "/static/js/queue.js", "/static/js/capture.js",
  "/static/js/ask.js", "/static/js/viewer.js",
  "/static/vendor/htmx.min.js", "/static/icons/icon.svg"
].map(function (p) { return BASE + p + "?v=" + VERSION; });

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE)
      .then(function (cache) { return cache.addAll(PRECACHE); })
      .catch(function () { /* an asset failing to precache must not block install */ })
      .then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k.indexOf("dk-static-") === 0 && k !== CACHE; })
        .map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

function absolute(path) {
  return new URL(BASE + path, self.location.origin).href;
}

async function handleShare(request) {
  var form;
  try {
    form = await request.formData();
  } catch (err) {
    return Response.redirect(absolute("/capture?error=" + encodeURIComponent("Could not read the shared files")), 303);
  }
  var files = form.getAll("files").filter(function (f) { return f && typeof f !== "string" && f.size > 0; });
  if (!files.length) return Response.redirect(absolute("/capture?shared=none"), 303);
  var id = self.DKQueue.uuid();
  var title = String(form.get("title") || "").trim();
  await self.DKQueue.save({ id: id, source: "share", hints: title ? { title: title } : {}, status: "draft" }, files);
  return Response.redirect(absolute("/capture?draft=" + id), 303);
}

self.addEventListener("fetch", function (event) {
  var url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  if (event.request.method === "POST" && url.pathname === BASE + "/share-target") {
    event.respondWith(handleShare(event.request));
    return;
  }
  if (event.request.method === "GET" && url.pathname.indexOf(BASE + "/static/") === 0) {
    event.respondWith(
      caches.match(event.request).then(function (hit) {
        return hit || fetch(event.request).then(function (response) {
          if (response.ok) {
            var copy = response.clone();
            caches.open(CACHE).then(function (cache) { cache.put(event.request, copy); });
          }
          return response;
        });
      })
    );
  }
  // Everything else: no respondWith, the browser goes to the network.
});

self.addEventListener("sync", function (event) {
  if (event.tag === "dk-upload") event.waitUntil(self.DKQueue.flush(BASE));
});

self.addEventListener("message", function (event) {
  if (event.data === "flush") event.waitUntil(self.DKQueue.flush(BASE));
});
