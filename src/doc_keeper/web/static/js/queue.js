/* Doc Keeper offline capture queue (IndexedDB).
 *
 * Classic script used by both the pages and the service worker (importScripts), so it never
 * touches the DOM. A capture is saved here BEFORE any network call, so a dropped connection or a
 * closed app loses nothing. Sending is idempotent: the server dedupes by capture id, so the page
 * and the service worker may both flush without creating duplicates.
 *
 * Capture statuses on the phone: draft (shared, not yet confirmed), queued, sending, rejected.
 * A capture is deleted from the phone once the server has accepted it.
 */
(function (root) {
  "use strict";

  var DB_NAME = "doc-keeper";
  var DB_VERSION = 1;
  var CHANNEL = "dk-queue";
  var poster = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel(CHANNEL) : null;
  var dbPromise = null;

  function asPromise(request) {
    return new Promise(function (resolve, reject) {
      request.onsuccess = function () { resolve(request.result); };
      request.onerror = function () { reject(request.error); };
    });
  }

  function finished(tx) {
    return new Promise(function (resolve, reject) {
      tx.oncomplete = function () { resolve(); };
      tx.onerror = tx.onabort = function () { reject(tx.error); };
    });
  }

  function db() {
    if (!dbPromise) {
      dbPromise = new Promise(function (resolve, reject) {
        var open = indexedDB.open(DB_NAME, DB_VERSION);
        open.onupgradeneeded = function () {
          var d = open.result;
          d.createObjectStore("captures", { keyPath: "id" });
          d.createObjectStore("pages", { keyPath: ["captureId", "seq"] });
        };
        open.onsuccess = function () { resolve(open.result); };
        open.onerror = function () { reject(open.error); };
      });
    }
    return dbPromise;
  }

  function pageRange(id) {
    return IDBKeyRange.bound([id, -Infinity], [id, Infinity]);
  }

  function notify() {
    if (poster) poster.postMessage({ type: "changed" });
  }

  function uuid() {
    if (root.crypto && root.crypto.randomUUID) return root.crypto.randomUUID();
    var b = root.crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
    var h = Array.prototype.map.call(b, function (x) { return (x + 256).toString(16).slice(1); }).join("");
    return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
  }

  function putCapture(tx, capture, files) {
    var pagesStore = tx.objectStore("pages");
    pagesStore.delete(pageRange(capture.id));
    tx.objectStore("captures").put({
      id: capture.id, source: capture.source || "camera", hints: capture.hints || {},
      status: capture.status || "queued", createdAt: capture.createdAt || Date.now(),
      attempts: 0, error: null
    });
    files.forEach(function (file, seq) {
      pagesStore.put({ captureId: capture.id, seq: seq, blob: file,
        name: file.name || "page-" + (seq + 1), type: file.type || "" });
    });
  }

  /* Save several captures in one transaction: all of them land on the phone or none do.
   * `replaces` (optional) is a capture removed in the same transaction, e.g. a shared draft that
   * was split into one capture per page. createdAt keeps the given order for sending. */
  async function saveAll(entries, replaces) {
    var d = await db();
    var tx = d.transaction(["captures", "pages"], "readwrite");
    if (replaces) {
      tx.objectStore("captures").delete(replaces);
      tx.objectStore("pages").delete(pageRange(replaces));
    }
    var now = Date.now();
    entries.forEach(function (entry, i) {
      putCapture(tx, Object.assign({ createdAt: now + i }, entry.capture), entry.files);
    });
    await finished(tx);
    notify();
  }

  function save(capture, files) {
    return saveAll([{ capture: capture, files: files }]);
  }

  async function list() {
    var d = await db();
    var all = await asPromise(d.transaction("captures").objectStore("captures").getAll());
    return all.sort(function (a, b) { return a.createdAt - b.createdAt; });
  }

  async function get(id) {
    var d = await db();
    return asPromise(d.transaction("captures").objectStore("captures").get(id));
  }

  async function pages(id) {
    var d = await db();
    return asPromise(d.transaction("pages").objectStore("pages").getAll(pageRange(id)));
  }

  async function update(id, patch) {
    var d = await db();
    var tx = d.transaction("captures", "readwrite");
    var store = tx.objectStore("captures");
    var current = await asPromise(store.get(id));
    if (current) store.put(Object.assign(current, patch));
    await finished(tx);
    notify();
  }

  async function remove(id) {
    var d = await db();
    var tx = d.transaction(["captures", "pages"], "readwrite");
    tx.objectStore("captures").delete(id);
    tx.objectStore("pages").delete(pageRange(id));
    await finished(tx);
    notify();
  }

  async function sha256Hex(blob) {
    var digest = await root.crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
    return Array.prototype.map.call(new Uint8Array(digest), function (x) {
      return (x + 256).toString(16).slice(1);
    }).join("");
  }

  async function send(base, capture) {
    var items = await pages(capture.id);
    if (!items.length) { await remove(capture.id); return "empty"; }
    var form = new FormData();
    form.append("client_id", capture.id);
    form.append("source", capture.source);
    form.append("hints", JSON.stringify(capture.hints || {}));
    for (var i = 0; i < items.length; i++) {
      form.append("files", items[i].blob, items[i].name);
      form.append("sha256", await sha256Hex(items[i].blob));
    }
    var response;
    try {
      response = await fetch(base + "/api/captures", { method: "POST", body: form, credentials: "same-origin" });
    } catch (err) {
      await update(capture.id, { status: "queued", attempts: (capture.attempts || 0) + 1, error: "No connection to the homelab" });
      return "offline";
    }
    if (response.ok) { await remove(capture.id); return "sent"; }
    if (response.status === 422) {
      var body = await response.json().catch(function () { return {}; });
      await update(capture.id, { status: "rejected", error: body.error || "The homelab refused this capture" });
      return "rejected";
    }
    await update(capture.id, { status: "queued", attempts: (capture.attempts || 0) + 1, error: "Homelab error " + response.status });
    return "retry";
  }

  var inFlight = null;

  function flush(base) {
    if (inFlight) return inFlight;
    inFlight = (async function () {
      var result = { sent: 0, pending: 0, rejected: 0 };
      try {
        var all = await list();
        for (var i = 0; i < all.length; i++) {
          var capture = all[i];
          if (capture.status !== "queued" && capture.status !== "sending") continue;
          await update(capture.id, { status: "sending" });
          var outcome = await send(base, capture);
          if (outcome === "sent") result.sent++;
          else if (outcome === "rejected") result.rejected++;
          else if (outcome !== "empty") {
            result.pending++;
            if (outcome === "offline") {  // no point trying the rest right now
              for (var j = i + 1; j < all.length; j++) if (all[j].status === "queued") result.pending++;
              break;
            }
          }
        }
      } finally {
        inFlight = null;
      }
      return result;
    })();
    return inFlight;
  }

  function onChange(callback) {
    if (typeof BroadcastChannel === "undefined") return;
    new BroadcastChannel(CHANNEL).onmessage = function () { callback(); };
  }

  root.DKQueue = {
    uuid: uuid, save: save, saveAll: saveAll, list: list, get: get, pages: pages, update: update,
    remove: remove, flush: flush, onChange: onChange
  };
})(self);
