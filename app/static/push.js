/* Общий хелпер подписки на Web Push для виджета и админки.
   Использование: window.shaxPush.subscribe('admin') или ('client', bookingToken). */
(function () {
  "use strict";

  function urlBase64ToUint8Array(base64String) {
    const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = atob(base64);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  const api = {
    supported: "serviceWorker" in navigator && "PushManager" in window,
    notificationSupported: typeof Notification !== "undefined",

    isStandalone: function () {
      return (
        window.matchMedia("(display-mode: standalone)").matches ||
        window.navigator.standalone === true
      );
    },

    isIOS: function () {
      return /iphone|ipad|ipod/i.test(navigator.userAgent);
    },

    inIframe: function () {
      try { return window.self !== window.top; } catch (e) { return true; }
    },

    registerSW: async function () {
      if (!("serviceWorker" in navigator)) return null;
      return navigator.serviceWorker.register("/sw.js");
    },

    /* Включает уведомления на этом устройстве.
       Возвращает {ok: true} или {ok: false, reason: 'unsupported'|'iframe'|
       'ios-not-installed'|'not-configured'|'denied'|'server', message: '...'} */
    subscribe: async function (kind, bookingToken) {
      if (!this.supported || !this.notificationSupported) {
        return { ok: false, reason: "unsupported", message: "Браузер не поддерживает push-уведомления." };
      }
      if (this.inIframe()) {
        return { ok: false, reason: "iframe", message: "Откройте страницу в отдельной вкладке — из встроенного окна уведомления не включить." };
      }
      // iOS: push работает только в приложении, добавленном на экран «Домой»
      if (this.isIOS() && !this.isStandalone()) {
        return { ok: false, reason: "ios-not-installed", message: "Добавьте приложение на экран «Домой», откройте его и попробуйте снова." };
      }

      let cfg = null;
      try {
        const r = await fetch("/api/push/config");
        cfg = await r.json();
      } catch (e) { /* сеть */ }
      if (!cfg || !cfg.enabled || !cfg.public_key) {
        return { ok: false, reason: "not-configured", message: "Push не настроен на сервере (VAPID-ключи)." };
      }

      const reg = await this.registerSW();
      if (!reg) return { ok: false, reason: "unsupported", message: "Не удалось зарегистрировать service worker." };

      let perm = Notification.permission;
      if (perm === "default") {
        try { perm = await Notification.requestPermission(); } catch (e) { perm = "denied"; }
      }
      if (perm !== "granted") {
        return { ok: false, reason: "denied", message: "Уведомления запрещены. Разрешите их в настройках браузера и попробуйте снова." };
      }

      const key = urlBase64ToUint8Array(cfg.public_key);
      let sub = null;
      try {
        sub = await reg.pushManager.getSubscription();
        if (sub) {
          // если подписка была на другой ключ — пересоздаём
          const current = sub.options && sub.options.applicationServerKey;
          const wanted = key.buffer;
          if (!current || BufferCompare(new Uint8Array(current), key) !== 0) {
            await sub.unsubscribe();
            sub = null;
          }
        }
      } catch (e) { sub = null; }
      if (!sub) {
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      }

      const r = await fetch("/api/push/subscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          subscription: sub.toJSON(),
          kind: kind,
          booking_token: bookingToken || null,
        }),
      });
      if (!r.ok) {
        let detail = "Сервер не принял подписку.";
        try { const d = await r.json(); if (d && d.detail) detail = d.detail; } catch (e) {}
        return { ok: false, reason: "server", message: detail };
      }
      return { ok: true };
    },

    unsubscribe: async function () {
      try {
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.getSubscription();
        if (sub) {
          await fetch("/api/push/unsubscribe", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ endpoint: sub.endpoint }),
          });
          await sub.unsubscribe();
        }
      } catch (e) { /* ignore */ }
    },
  };

  function BufferCompare(a, b) {
    if (a.length !== b.length) return a.length - b.length;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i];
    return 0;
  }

  window.shaxPush = api;
})();
