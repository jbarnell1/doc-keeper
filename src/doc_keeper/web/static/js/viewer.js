/* Full-screen page viewer (ADR-049). Anything with data-view-doc="<id>" opens the document's
 * page pictures over the app: pinch or double tap to zoom, drag to move, swipe or use the
 * arrows to change page, and X, Escape or the phone's Back to close.
 *
 * The stage takes every touch itself (touch-action: none), so the browser never zooms the app
 * around the picture. The picture is placed with one transform: translate(x, y) scale(s),
 * where scale 1 fits the page to the screen. Zoomed in past what the reading-size picture can
 * show sharply, a sharper copy of that page replaces it. */
(function () {
  "use strict";
  var base = window.DK.base;
  var root = document.getElementById("viewer");
  if (!root) return;
  var stage = root.querySelector("[data-viewer-stage]");
  var img = root.querySelector("[data-viewer-img]");
  var note = root.querySelector("[data-viewer-note]");
  var hint = root.querySelector("[data-viewer-hint]");
  var titleEl = root.querySelector("[data-viewer-title]");
  var countEl = root.querySelector("[data-viewer-count]");
  var pager = root.querySelector("[data-viewer-pager]");
  var prevBtn = root.querySelector("[data-viewer-prev]");
  var nextBtn = root.querySelector("[data-viewer-next]");
  var closeBtn = root.querySelector("[data-viewer-close]");
  var download = root.querySelector("[data-viewer-download]");

  var MAX_SCALE = 8;
  var MIN_PINCH = 0.7;      // a pinch may go a little under "fit"; it springs back on release
  var DOUBLE_TAP_SCALE = 2.5;
  var DOUBLE_TAP_MS = 280;
  var TAP_SLOP = 10;        // px a finger may wander and still count as a tap
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  var doc = null;           // { id, pages: [{w, h}], limit, index, sharp: {} } while open
  var opener = null;        // what had focus, to give it back on close
  var request = 0;          // bumps on every open and page change; late loads check it
  var size = { w: 0, h: 0 };            // the stage
  var fit = { w: 0, h: 0 };             // the page at scale 1
  var view = { scale: 1, x: 0, y: 0 };  // x, y: the picture's top left corner on the stage
  var pointers = new Map();
  var touch = null;         // the gesture in progress
  var lastTap = null;
  var tapTimer = null;
  var glideFrame = 0;

  function isOpen() { return !root.hidden; }
  function pageUrl(n, kind) {
    return base + "/d/" + doc.id + "/page/" + n + (kind ? "?" + kind + "=1" : "");
  }

  /* ---- layout ---- */

  function measure() {
    var box = stage.getBoundingClientRect();
    size.w = box.width;
    size.h = box.height;
    var page = doc && doc.pages[doc.index];
    if (!page) return;
    var k = Math.min(size.w / page.w, size.h / page.h);
    fit.w = page.w * k;
    fit.h = page.h * k;
    img.style.width = fit.w + "px";
    img.style.height = fit.h + "px";
  }

  /* Keep the picture on screen: centered on an axis where it is smaller than the stage,
   * otherwise edge to edge with no gap. */
  function clamp() {
    var w = fit.w * view.scale, h = fit.h * view.scale;
    view.x = w <= size.w ? (size.w - w) / 2 : Math.min(0, Math.max(size.w - w, view.x));
    view.y = h <= size.h ? (size.h - h) / 2 : Math.min(0, Math.max(size.h - h, view.y));
  }

  function draw(animated, shift) {
    img.style.transition = animated && !calm ? "transform .2s ease-out, opacity .2s ease-out" : "none";
    img.style.transform = "translate(" + (view.x + (shift || 0)) + "px," + view.y + "px) scale(" + view.scale + ")";
    stage.classList.toggle("zoomed", view.scale > 1.01);
  }

  /* Change the scale so the point of the picture under (px, py) stays under it. */
  function zoomAt(px, py, scale) {
    var k = scale / view.scale;
    view.x = px - (px - view.x) * k;
    view.y = py - (py - view.y) * k;
    view.scale = scale;
  }

  function settle(animated) {
    view.scale = Math.min(MAX_SCALE, Math.max(1, view.scale));
    clamp();
    draw(animated);
    sharpen();
  }

  /* ---- pictures ---- */

  /* Fetch a picture, then show it, unless the viewer has moved on or ``still`` says no. */
  function load(src, mine, still, done) {
    var pre = new Image();
    pre.onload = function () {
      if (mine !== request || !doc || (still && !still())) return;
      img.src = src;
      if (done) done();
    };
    pre.src = src;
  }

  /* The reading-size picture is about as wide as a phone screen has pixels. Zoomed past
   * that, fetch the sharp copy of this page (rendered on first request, then cached). */
  function sharpen() {
    if (!doc) return;
    var index = doc.index, page = doc.pages[index];
    var shown = fit.w * view.scale * (window.devicePixelRatio || 1);
    if (doc.sharp[index] || shown < page.w * 1.15) return;
    doc.sharp[index] = "asked";
    load(pageUrl(index + 1, "sharp"), request, null, function () { doc.sharp[index] = "shown"; });
  }

  function show(index, from) {
    request += 1;
    cancelAnimationFrame(glideFrame);
    doc.index = index;
    var n = index + 1, total = doc.pages.length;
    view.scale = 1;
    measure();
    clamp();
    img.removeAttribute("src");
    img.hidden = false;
    if (doc.sharp[index] === "shown") {
      img.src = pageUrl(n, "sharp");  // already in the browser's cache
    } else {
      doc.sharp[index] = null;
      img.src = pageUrl(n, "thumb");  // a few KB: something to look at straight away
      // On a slow connection the sharp copy can arrive first; it stays.
      load(pageUrl(n), request, function () { return doc.sharp[index] !== "shown"; });
    }
    if (from && !calm) {  // slide in from the side the page came from
      img.style.transition = "none";
      img.style.opacity = "0";
      draw(false, from * size.w * 0.3);
      void img.offsetWidth;
      img.style.opacity = "1";
      draw(true);
    } else {
      img.style.opacity = "1";
      draw(false);
    }
    countEl.textContent = "Page " + n + " of " + total;
    prevBtn.disabled = index === 0;
    nextBtn.disabled = index === total - 1;
    pager.hidden = total < 2;
    // Keeper draws a limited number of pages; say so where a long manual stops.
    hint.textContent = "Keeper shows up to " + doc.limit + " pages here. Download the original if there are more.";
    hint.hidden = !(total >= doc.limit && index === total - 1);
    if (index + 1 < total) new Image().src = pageUrl(n + 1);  // warm the next page
  }

  function turn(step) {
    var next = doc.index + step;
    if (next < 0 || next >= doc.pages.length) return false;
    show(next, step);
    return true;
  }

  function say(message) {
    note.textContent = message;
    note.hidden = !message;
  }

  /* ---- open and close ---- */

  function background(inert) {
    Array.prototype.forEach.call(document.body.children, function (el) {
      if (el !== root && el.tagName !== "SCRIPT") el.inert = inert;
    });
    document.documentElement.classList.toggle("viewer-open", inert);
  }

  function open(id, page, title) {
    if (isOpen()) return;
    opener = document.activeElement;
    request += 1;
    var mine = request;
    doc = { id: id, pages: [], limit: 0, index: 0, sharp: {} };
    titleEl.textContent = title || "Document";
    countEl.textContent = "";
    download.href = base + "/d/" + id + "/original";
    img.hidden = true;
    pager.hidden = true;
    hint.hidden = true;
    root.classList.remove("bare");
    root.hidden = false;
    background(true);
    closeBtn.focus();
    // The phone's Back closes the viewer instead of leaving the page under it.
    history.pushState({ dkViewer: true }, "");
    say("Getting the pages ready…");
    fetch(base + "/d/" + id + "/pages").then(function (response) {
      if (!response.ok) throw response.status;
      return response.json();
    }).then(function (info) {
      if (mine !== request || !doc) return;
      if (!info.pages.length) throw 404;
      doc.pages = info.pages;
      doc.limit = info.limit;
      say("");
      show(Math.min(Math.max((page || 1) - 1, 0), info.pages.length - 1));
    }).catch(function (why) {
      if (mine !== request || !doc) return;
      say(why === 404
        ? "Keeper can't show this document as pictures. Use the download button above to open the original."
        : "Could not get the pages. Check the connection and try again.");
    });
  }

  function hide() {
    if (!isOpen()) return;
    request += 1;
    cancelAnimationFrame(glideFrame);
    clearTimeout(tapTimer);
    pointers.clear();
    touch = null;
    doc = null;
    root.hidden = true;
    img.removeAttribute("src");
    background(false);
    if (opener && opener.focus) opener.focus();
    opener = null;
  }

  function close() {
    if (history.state && history.state.dkViewer) history.back();  // popstate hides it
    else hide();
  }

  // Registered before htmx sets its own handler, and stopped here: Back only closed the
  // viewer, the page under it is as it was, so htmx has nothing to restore.
  window.addEventListener("popstate", function (event) {
    if (!isOpen()) return;
    event.stopImmediatePropagation();
    hide();
  }, true);

  document.addEventListener("click", function (event) {
    var source = event.target.closest("[data-view-doc]");
    if (!source) return;
    event.preventDefault();
    open(source.dataset.viewDoc, parseInt(source.dataset.viewPage, 10) || 1, source.dataset.viewTitle);
  });

  /* ---- touch, mouse and pen ---- */

  function spot(event) {
    var box = stage.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  }
  function pair() {
    var p = Array.from(pointers.values());
    return {
      x: (p[0].x + p[1].x) / 2,
      y: (p[0].y + p[1].y) / 2,
      d: Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) || 1
    };
  }

  stage.addEventListener("pointerdown", function (event) {
    if (!doc || !doc.pages.length || event.button > 0) return;
    cancelAnimationFrame(glideFrame);
    try { stage.setPointerCapture(event.pointerId); } catch (err) { /* the pointer is already gone */ }
    pointers.set(event.pointerId, spot(event));
    if (pointers.size === 1) {
      var at = spot(event);
      touch = { x0: at.x, y0: at.y, t0: event.timeStamp, moved: false, swipe: 0, vx: 0, vy: 0, t: event.timeStamp };
    } else if (pointers.size === 2 && touch) {
      touch.moved = true;
      touch.pinch = pair();
      touch.swipe = 0;
    }
  });

  stage.addEventListener("pointermove", function (event) {
    var was = pointers.get(event.pointerId);
    if (!was || !touch) return;
    var now = spot(event);
    var dx = now.x - was.x, dy = now.y - was.y;
    pointers.set(event.pointerId, now);
    if (pointers.size >= 2) {
      var before = touch.pinch, after = pair();
      touch.pinch = after;
      var scale = Math.min(MAX_SCALE, Math.max(MIN_PINCH, view.scale * after.d / before.d));
      zoomAt(before.x, before.y, scale);
      view.x += after.x - before.x;
      view.y += after.y - before.y;
      if (view.scale >= 1) clamp();
      draw(false);
      return;
    }
    if (!touch.moved && Math.hypot(now.x - touch.x0, now.y - touch.y0) < TAP_SLOP) return;
    touch.moved = true;
    var dt = Math.max(1, event.timeStamp - touch.t);
    touch.t = event.timeStamp;
    touch.vx = 0.7 * (dx / dt) + 0.3 * touch.vx;
    touch.vy = 0.7 * (dy / dt) + 0.3 * touch.vy;
    if (view.scale > 1.01) {
      view.x += dx;
      view.y += dy;
      clamp();
      draw(false);
    } else if (doc.pages.length > 1 && !touch.pinch) {
      // Fitted to the screen: a sideways drag turns the page. Dragging past either end resists.
      var edge = (touch.swipe > 0 && doc.index === 0) || (touch.swipe < 0 && doc.index === doc.pages.length - 1);
      touch.swipe += edge ? dx * 0.3 : dx;
      draw(false, touch.swipe);
    }
  });

  function glide(vx, vy) {
    var last = performance.now();
    function step(now) {
      var dt = Math.min(34, now - last);
      last = now;
      var x = view.x, y = view.y;
      view.x += vx * dt;
      view.y += vy * dt;
      clamp();
      draw(false);
      var decay = Math.exp(-dt / 300);
      vx *= decay;
      vy *= decay;
      var stuck = Math.abs(view.x - x) < 0.05 && Math.abs(view.y - y) < 0.05;
      if (!stuck && Math.hypot(vx, vy) > 0.02) glideFrame = requestAnimationFrame(step);
    }
    glideFrame = requestAnimationFrame(step);
  }

  function tap(at) {
    if (lastTap && performance.now() - lastTap.t < DOUBLE_TAP_MS &&
        Math.hypot(at.x - lastTap.x, at.y - lastTap.y) < 40) {
      clearTimeout(tapTimer);
      lastTap = null;
      if (view.scale > 1.01) view.scale = 1;
      else zoomAt(at.x, at.y, DOUBLE_TAP_SCALE);
      settle(true);
      return;
    }
    lastTap = { x: at.x, y: at.y, t: performance.now() };
    // One tap hides or shows the buttons, once it is clear a second tap is not coming.
    tapTimer = setTimeout(function () { root.classList.toggle("bare"); }, DOUBLE_TAP_MS);
  }

  function release(event) {
    if (!pointers.has(event.pointerId)) return;
    pointers.delete(event.pointerId);
    if (!touch) return;
    if (pointers.size === 1) {  // one finger lifted from a pinch: the other carries on as a drag
      touch.vx = touch.vy = 0;
      touch.t = event.timeStamp;
      return;
    }
    if (pointers.size) return;
    var done = touch;
    touch = null;
    if (done.pinch) {
      settle(true);
    } else if (!done.moved) {
      if (event.type === "pointerup" && event.timeStamp - done.t0 < 400) tap({ x: done.x0, y: done.y0 });
    } else if (view.scale > 1.01) {
      if (!calm && event.timeStamp - done.t < 80 && Math.hypot(done.vx, done.vy) > 0.15) glide(done.vx, done.vy);
    } else if (done.swipe) {
      var far = Math.abs(done.swipe) > Math.min(110, size.w * 0.22);
      var flick = Math.abs(done.swipe) > 24 && Math.abs(done.vx) > 0.45 && done.vx * done.swipe > 0;
      if (!((far || flick) && turn(done.swipe < 0 ? 1 : -1))) draw(true);
    }
  }
  stage.addEventListener("pointerup", release);
  stage.addEventListener("pointercancel", release);

  stage.addEventListener("wheel", function (event) {
    if (!doc || !doc.pages.length) return;
    event.preventDefault();
    var at = spot(event);
    var scale = Math.min(MAX_SCALE, Math.max(1, view.scale * Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015))));
    zoomAt(at.x, at.y, scale);
    settle(false);
  }, { passive: false });

  /* ---- buttons and keys ---- */

  closeBtn.addEventListener("click", close);
  prevBtn.addEventListener("click", function () { turn(-1); });
  nextBtn.addEventListener("click", function () { turn(1); });

  document.addEventListener("keydown", function (event) {
    if (!isOpen()) return;
    var key = event.key;
    if (key === "Escape") { event.preventDefault(); close(); return; }
    if (!doc || !doc.pages.length) return;
    if (key === "ArrowRight" || key === "PageDown") turn(1);
    else if (key === "ArrowLeft" || key === "PageUp") turn(-1);
    else if (key === "+" || key === "=" || key === "-" || key === "0") {
      var scale = key === "0" ? 1 : view.scale * (key === "-" ? 1 / 1.5 : 1.5);
      zoomAt(size.w / 2, size.h / 2, Math.min(MAX_SCALE, Math.max(1, scale)));
      settle(true);
    } else return;
    event.preventDefault();
  });

  window.addEventListener("resize", function () {
    if (!isOpen() || !doc || !doc.pages.length) return;
    measure();
    settle(false);
  });

  window.DK.viewer = { open: open, close: close };
})();
