"use strict";

function registerFirstLaunch(api) {
  const key = "ruohengOpenedFirstLaunch";
  let retry = null;
  let pending = false;

  async function openStart() {
    if (pending) return;
    pending = true;
    try {
      if ((await api.storage.local.get(key))[key] === true) return;
      let target;
      try {
        target = await api.windows.getLastFocused({windowTypes: ["normal"], populate: true});
      } catch {
        // The regular browser window can appear just after this install event.
      }
      if (!target || target.type !== "normal" || target.incognito || !Number.isInteger(target.id)) {
        if (!retry) {
          retry = window => {
            if (window.type !== "normal" || window.incognito) return;
            api.windows.onCreated.removeListener(retry);
            retry = null;
            void openStart();
          };
          api.windows.onCreated.addListener(retry);
        }
        return;
      }
      // Older images explicitly requested a tab on install. Firefox may already
      // have loaded the homepage, a command-line URL or a restored session.
      // Only count tabs, never inspect their URLs or replace the active one.
      if (target.tabs?.length) return;
      await api.tabs.create({windowId: target.id, url: api.runtime.getURL("start/index.html"), active: true});
      await api.storage.local.set({[key]: true});
    } catch {
      // The static fallback stays usable if the browser window could not be opened.
    } finally {
      pending = false;
    }
  }

  api.runtime.onInstalled.addListener(async info => {
    if (info.reason !== "install") return;
    try {
      if ((await api.storage.managed.get("showRuohengOnFirstInstall")).showRuohengOnFirstInstall !== true) return;
    } catch {
      return; // No system-managed permission: do not open tabs on manual installs.
    }
    await openStart();
  });
}

if (typeof module !== "undefined") module.exports = {registerFirstLaunch};
if (typeof browser !== "undefined") registerFirstLaunch(browser);
