// Without this, a script that can't load (offline, a blocked CDN) leaves an empty page (T-770). A plain script, not a
// module, so it still runs when the app's modules don't.
(function () {
  function show() {
    if (document.body.dataset.ready) return; // the app is up: its own messages take over
    var box = document.getElementById("load-failed");
    box.hidden = false;
    box.querySelector("button").onclick = function () { location.reload(); };
  }
  window.addEventListener("error", function (e) {
    if (e.target !== window && e.target.tagName !== "SCRIPT") return; // a missing picture or font doesn't stop the app
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", show);
    else show();
  }, true);
})();
