/* ctfd-vmforge Ã¢ÂÂ challenge VM widget (vanilla JS, no framework).
 *
 * Renders Start/Stop controls, the WireGuard config + QR, a live countdown,
 * and polls status for drift correction.  Attaches to the challenge view.
 *
 * The DOM is built with createElement (no innerHTML) so no markup is ever
 * parsed from a string Ã¢ÂÂ dynamic values go through textContent / value only.
 */
(function () {
  "use strict";

  var API = "/plugins/vmforge/api/vm";
  var WARN_SECONDS = 300; // 5 minutes

  function el(tag, props, children) {
    var node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (k) {
        if (k === "class") node.className = props[k];
        else if (k === "style") node.setAttribute("style", props[k]);
        else if (k === "text") node.textContent = props[k];
        else node.setAttribute(k, props[k]);
      });
    }
    (children || []).forEach(function (c) {
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "CSRF-Token": (window.init && window.init.csrfNonce) || "",
      },
      body: JSON.stringify(body || {}),
    }).then(function (r) {
      return r.json();
    });
  }

  function getJSON(url) {
    return fetch(url, { credentials: "same-origin" }).then(function (r) {
      return r.json();
    });
  }

  function VMWidget(container, challengeId) {
    this.root = container;
    this.challengeId = challengeId;
    this.timeRemaining = 0;
    this.countdownTimer = null;
    this.pollTimer = null;
    this.refs = {};
  }

  VMWidget.prototype.render = function () {
    var r = this.refs;
    r.start = el("button", { class: "btn btn-success pw-start", text: "Start Challenge VM" });
    r.stop = el("button", { class: "btn btn-danger pw-stop", style: "display:none;", text: "Stop VM" });
    r.spinner = el("span", { class: "pw-spinner", style: "display:none;", text: "ProvisioningÃ¢ÂÂ¦" });
    var controls = el("div", { class: "pw-controls" }, [r.start, r.stop, r.spinner]);

    // --- persistent per-user VPN config (ONE config for ALL challenges) ---
    r.vpnDl = el("a", {
      class: "btn btn-primary pw-vpn-dl",
      href: API + "/wg-config",
      download: "ctf-vpn.conf",
      text: "⬇ Download your VPN config",
    });
    r.vpnQrBtn = el("button", { class: "btn btn-secondary pw-vpn-qr-btn", text: "Show QR" });
    r.vpnQr = el("img", {
      class: "pw-vpn-qr",
      style: "display:none; max-width:220px; background:#fff; padding:6px; border-radius:4px; margin-top:8px;",
      alt: "VPN QR",
    });
    r.vpn = el("div", { class: "pw-vpn" }, [
      el("div", { class: "pw-row" }, [
        el("strong", { text: "🔑 Your VPN config — import it ONCE; it works for every challenge." }),
      ]),
      el("div", { class: "pw-row" }, [r.vpnDl, el("span", { text: " " }), r.vpnQrBtn]),
      r.vpnQr,
    ]);

    // --- per-challenge VM info ---
    r.vmIp = el("span", { class: "pw-vm-ip" });
    r.countdown = el("span", { class: "pw-countdown" });
    r.countdownRow = el("div", { class: "pw-row pw-countdown-row" }, [
      el("strong", { text: "Time left: " }),
      r.countdown,
    ]);
    r.info = el("div", { class: "pw-info", style: "display:none;" }, [
      el("div", { class: "pw-row" }, [
        el("strong", { text: "Target VM IP (attack this over the VPN): " }),
        r.vmIp,
      ]),
      r.countdownRow,
    ]);
    r.error = el("div", { class: "pw-error", style: "display:none;" });

    var widget = el("div", { class: "pw-vm-widget" }, [r.vpn, controls, r.info, r.error]);
    while (this.root.firstChild) this.root.removeChild(this.root.firstChild);
    this.root.appendChild(widget);

    var self = this;
    r.start.addEventListener("click", function () { self.start(); });
    r.stop.addEventListener("click", function () { self.stop(); });
    r.vpnQrBtn.addEventListener("click", function () {
      if (r.vpnQr.style.display === "none") {
        r.vpnQr.src = API + "/wg-qr?ts=" + Date.now();
        r.vpnQr.style.display = "block";
        r.vpnQrBtn.textContent = "Hide QR";
      } else {
        r.vpnQr.style.display = "none";
        r.vpnQrBtn.textContent = "Show QR";
      }
    });
    this.refreshStatus();
  };

  VMWidget.prototype.setError = function (msg) {
    this.refs.error.style.display = msg ? "block" : "none";
    this.refs.error.textContent = msg || "";
  };

  VMWidget.prototype.start = function () {
    var self = this;
    this.setError("");
    this.refs.spinner.style.display = "inline";
    this.refs.spinner.textContent = "Provisioning your VMâ¦ (up to ~2 min)";
    this.refs.start.disabled = true;
    postJSON(API + "/start", { challenge_id: this.challengeId })
      .then(function (data) {
        if (!data.success) {
          self.refs.spinner.style.display = "none";
          self.refs.start.disabled = false;
          self.setError(data.error || "Failed to start VM");
          return;
        }
        if (data.status === "running" && data.wg_config) {
          self.refs.spinner.style.display = "none";
          self.refs.start.disabled = false;
          self.showInfo(data);
          return;
        }
        // pending -> provisioning in the background; poll until ready
        self.pollUntilReady();
      })
      .catch(function (e) {
        self.refs.spinner.style.display = "none";
        self.refs.start.disabled = false;
        self.setError("Network error: " + e);
      });
  };

  VMWidget.prototype.pollUntilReady = function () {
    var self = this;
    self.refs.spinner.style.display = "inline";
    self.refs.start.disabled = true;
    if (self.readyTimer) clearInterval(self.readyTimer);
    self.readyTimer = setInterval(function () {
      getJSON(API + "/status?challenge_id=" + self.challengeId).then(function (data) {
        if (!data) return;
        if (data.status === "running" && data.wg_config) {
          clearInterval(self.readyTimer);
          self.readyTimer = null;
          self.refs.spinner.style.display = "none";
          self.refs.start.disabled = false;
          self.showInfo(data);
        } else if (data.status === "error" || data.status === "none") {
          clearInterval(self.readyTimer);
          self.readyTimer = null;
          self.refs.spinner.style.display = "none";
          self.refs.start.disabled = false;
          self.setError(data.error || "Provisioning failed â please try again.");
        }
      });
    }, 4000);
  };

  VMWidget.prototype.stop = function () {
    var self = this;
    postJSON(API + "/stop", { challenge_id: this.challengeId }).then(function () {
      self.hideInfo();
    });
  };

  VMWidget.prototype.showInfo = function (data) {
    this.refs.info.style.display = "block";
    this.refs.start.style.display = "none";
    this.refs.stop.style.display = "inline-block";
    this.refs.vmIp.textContent = data.vm_ip || "";
    this.timeRemaining = data.time_remaining || 0;
    this.startCountdown();
    this.startPolling();
  };

  VMWidget.prototype.hideInfo = function () {
    this.refs.info.style.display = "none";
    this.refs.start.style.display = "inline-block";
    this.refs.stop.style.display = "none";
    this.stopTimers();
  };

  VMWidget.prototype.fmt = function (secs) {
    if (secs <= 0) return "expired";
    var m = Math.floor(secs / 60);
    var s = secs % 60;
    return m + "m " + (s < 10 ? "0" : "") + s + "s";
  };

  VMWidget.prototype.startCountdown = function () {
    var self = this;
    this.stopCountdown();
    var tick = function () {
      self.refs.countdown.textContent = self.fmt(self.timeRemaining);
      if (self.timeRemaining <= 0) {
        self.refs.countdownRow.classList.add("expired");
        self.refs.countdown.textContent = "VM expired";
        self.stopTimers();
        return;
      }
      if (self.timeRemaining < WARN_SECONDS) {
        self.refs.countdownRow.classList.add("warning");
      } else {
        self.refs.countdownRow.classList.remove("warning");
      }
      self.timeRemaining -= 1;
    };
    tick();
    this.countdownTimer = setInterval(tick, 1000);
  };

  VMWidget.prototype.startPolling = function () {
    var self = this;
    this.stopPolling();
    this.pollTimer = setInterval(function () { self.refreshStatus(); }, 30000);
  };

  VMWidget.prototype.refreshStatus = function () {
    var self = this;
    return getJSON(API + "/status?challenge_id=" + this.challengeId).then(function (data) {
      if (!data || data.status === "none" || data.status === undefined) return;
      if (data.status === "pending") {
        // a provision is in progress (e.g. after page reload) â resume waiting
        if (!self.readyTimer) self.pollUntilReady();
        return;
      }
      if (data.status === "running") {
        if (typeof data.time_remaining === "number") {
          self.timeRemaining = data.time_remaining;
        }
        if (self.refs.info.style.display === "none" && data.wg_config) {
          self.showInfo(data);
        }
      } else {
        self.hideInfo();
      }
    });
  };

  VMWidget.prototype.stopCountdown = function () {
    if (this.countdownTimer) clearInterval(this.countdownTimer);
    this.countdownTimer = null;
  };
  VMWidget.prototype.stopPolling = function () {
    if (this.pollTimer) clearInterval(this.pollTimer);
    this.pollTimer = null;
  };
  VMWidget.prototype.stopTimers = function () {
    this.stopCountdown();
    this.stopPolling();
  };

  function init() {
    var mounts = document.querySelectorAll(".pw-vm-mount");
    mounts.forEach(function (mount) {
      if (mount.dataset.pwInit) return;
      mount.dataset.pwInit = "1";
      new VMWidget(mount, mount.dataset.challengeId).render();
    });
  }

  window.VmforgeVM = { init: init, VMWidget: VMWidget };

  // --- CTFd core-beta challenge API ---------------------------------------
  // The theme loads this script and then calls preRender/render/postRender
  // on CTFd._internal.challenge. We mount the VM widget in postRender (the
  // challenge view DOM, incl. .pw-vm-mount, exists by then) and provide the
  // standard flag-submit handler.
  try {
    var C = window.CTFd && CTFd._internal && CTFd._internal.challenge;
    if (C) {
      C.data = undefined;
      C.renderer = null;
      C.preRender = function () {};
      C.render = null;
      C.postRender = function () {
        setTimeout(init, 30);
      };
      C.submit = function (preview) {
        var challenge_id = parseInt(CTFd.lib.$("#challenge-id").val());
        var submission = CTFd.lib.$("#challenge-input").val();
        var body = { challenge_id: challenge_id, submission: submission };
        var params = {};
        if (preview) params["preview"] = true;
        return CTFd.api
          .post_challenge_attempt(params, body)
          .then(function (response) {
            return response;
          });
      };
    }
  } catch (e) {}

  // Fallback for safety: a debounced observer in case postRender isn't fired.
  var _pending = null;
  function scheduleInit() {
    if (_pending) return;
    _pending = setTimeout(function () {
      _pending = null;
      init();
    }, 60);
  }
  function boot() {
    init();
    try {
      new MutationObserver(scheduleInit).observe(document.documentElement, {
        childList: true,
        subtree: true,
      });
    } catch (e) {}
  }
  if (document.readyState !== "loading") {
    boot();
  } else {
    document.addEventListener("DOMContentLoaded", boot);
  }
})();
