// The signed-in person's own account in Settings. Loaded after app.js, which
// provides window.relayFlash.
(function () {
  "use strict";
  var csrf = document.querySelector("input[name=csrf_token]");
  var flash = window.relayFlash;
  if (!csrf || !flash) return;

  // Posts and gives the relay's JSON answer. Any failure shows its message
  // and rejects, so a caller only handles what worked.
  function post(url, body, btn) {
    btn.disabled = true;
    return fetch(url, { method: "POST", body: body, credentials: "same-origin", headers: { "X-CSRF-Token": csrf.value } })
      .then(function (r) { return r.json(); })
      .catch(function () { return { error: "Network error. Please try again." }; })
      .then(function (j) {
        btn.disabled = false;
        if (j.ok) return j;
        flash(j.error || "Something went wrong. Please try again.");
        throw new Error("refused");
      });
  }
  function ignore() {}   // post() has already said what went wrong

  // ── Photo ────────────────────────────────────────────────────────────
  // Cropped to a centered square and sent as a small JPEG, so the original's
  // size, format and location data never leave the browser.
  var SIDE = 256;
  function squareJpeg(file) {
    return createImageBitmap(file).then(function (bitmap) {
      var side = Math.min(bitmap.width, bitmap.height);
      var canvas = document.createElement("canvas");
      canvas.width = canvas.height = SIDE;
      var ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";   // behind a transparent picture
      ctx.fillRect(0, 0, SIDE, SIDE);
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, SIDE, SIDE);
      bitmap.close();
      return new Promise(function (resolve) { canvas.toBlob(resolve, "image/jpeg", 0.9); });
    });
  }
  // Every copy of the person's own avatar; without a URL, back to the initial.
  function showPhoto(url) {
    document.querySelectorAll("[data-my-avatar]").forEach(function (el) {
      var img = el.querySelector("img");
      if (!url) { if (img) img.remove(); return; }
      if (!img) { img = document.createElement("img"); img.alt = ""; el.appendChild(img); }
      img.src = url;
    });
  }
  var picker = document.getElementById("photo-picker");
  if (picker) {
    var input = picker.querySelector("input[type=file]");
    var choose = picker.querySelector("[data-photo-choose]");
    var clear = picker.querySelector("[data-photo-clear]");
    choose.addEventListener("click", function () { input.click(); });
    input.addEventListener("change", function () {
      var file = input.files[0];
      if (!file) return;
      squareJpeg(file).then(function (jpeg) {
        post(picker.dataset.saveUrl, jpeg, choose).then(function (j) {
          showPhoto(j.url);
          clear.hidden = false;
        }).catch(ignore);
      }, function () { flash("That file can't be opened as a picture."); });
      input.value = "";   // so the same file can be chosen again
    });
    clear.addEventListener("click", function () {
      post(picker.dataset.removeUrl, null, clear).then(function () {
        showPhoto(null);
        clear.hidden = true;
        choose.focus();
      }).catch(ignore);
    });
  }
})();
