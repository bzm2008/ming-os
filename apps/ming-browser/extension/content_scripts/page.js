(() => {
  if (globalThis.mingPage) return;

  const ordinaryTypes = new Set(["text", "search"]);
  const privateHint = /(?:pass|secret|token|otp|verification|card|cvv|cvc|iban|account|email|phone|密码|验证码|银行卡|身份证|手机|邮箱)/i;
  const newId = () => Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
  const documentId = newId();
  let snapshot;
  let selectionSnapshot;
  let citationSnapshot;

  const REWRITE_TTL = 180000;
  const REWRITE_LIMIT = 1200;
  const sensitiveRewrite = /(?:pass|secret|token|otp|verification|credit|card|cvv|cvc|iban|pin|account|auth|email|phone|tax.?id|social.?security|routing|密码|验证码|银行卡|证件|身份证|手机|邮箱|口令|密钥|支付|登录|账号)/i;
  let rewriteSnapshot;
  let rewriteExpiry;

  function clearRewrite(id) {
    if (id && rewriteSnapshot?.id !== id) return;
    clearTimeout(rewriteExpiry);
    rewriteSnapshot = undefined;
  }

  function rewriteField(element) {
    if (!(element instanceof HTMLTextAreaElement || element instanceof HTMLInputElement) ||
        !editable(element) || element.getRootNode() !== document ||
        element.closest("[contenteditable], [role=combobox], [role=searchbox], [aria-hidden=true]")) return "";
    const label = fieldLabel(element);
    if (!label || /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(label) ||
        sensitiveRewrite.test([label, element.name, element.id, element.placeholder].join(" "))) return "";
    if (element.form && Array.from(element.form.elements).some(item =>
      item instanceof HTMLInputElement && (item.type === "password" || item.autocomplete === "one-time-code" ||
        /^cc-/.test(item.autocomplete)))) return "";
    return label;
  }

  function currentRewrite(id) {
    const target = rewriteSnapshot;
    if (!target || target.id !== id || target.href !== location.href ||
        Date.now() >= target.expires || document.activeElement !== target.field ||
        rewriteField(target.field) !== target.label || target.field.value !== target.value ||
        target.field.selectionStart !== target.start || target.field.selectionEnd !== target.end) return null;
    return target;
  }

  function editable(element) {
    return element.isConnected && !element.matches(":disabled, [readonly]") &&
      !element.closest("[inert]") && element.getClientRects().length > 0 &&
      getComputedStyle(element).visibility === "visible" &&
      (element instanceof HTMLTextAreaElement || ordinaryTypes.has(element.type));
  }

  function fieldLabel(element) {
    const label = Array.from(element.labels || [], item => item.innerText).join(" ").trim() ||
      element.getAttribute("aria-label") || element.placeholder || element.name || "";
    const hints = [label, element.name, element.id, element.autocomplete].join(" ");
    if (!label || privateHint.test(hints) || !["", "on", "off"].includes(element.autocomplete)) return "";
    return label.trim().slice(0, 120);
  }

  // Host names are restricted to DNS-style public names; this is not a DNS verdict.
  // Drop query and fragment, which commonly carry tokens or private anchors.
  function citationUrl() {
    const url = new URL(location.href);
    const labels = url.hostname.split(".");
    if (url.protocol !== "https:" || url.username || url.password || url.port ||
        labels.length < 2 || !labels.every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)) ||
        !/^[a-z][a-z0-9-]{1,62}$/.test(labels.at(-1)) ||
        ["localhost", "local", "internal", "test", "invalid", "example", "onion", "lan", "home"].includes(labels.at(-1))) return null;
    url.search = url.hash = "";
    return url.href.length <= 1200 ? url.href : null;
  }

  globalThis.mingPage = {
    captureRewrite() {
      clearRewrite();
      if (!["http:", "https:"].includes(location.protocol)) return {error: "rewrite_field"};
      const field = document.activeElement;
      const label = rewriteField(field);
      if (!label) return {error: "rewrite_field"};
      const {value, selectionStart: start, selectionEnd: end} = field;
      if (!Number.isInteger(start) || !Number.isInteger(end) || end <= start) return {error: "rewrite_select"};
      const text = value.slice(start, end);
      if (!text.trim()) return {error: "rewrite_select"};
      if (value.length > 16000 || Array.from(text).length > REWRITE_LIMIT) return {error: "rewrite_limit"};
      const id = newId();
      const multiline = field instanceof HTMLTextAreaElement;
      rewriteSnapshot = {id, href: location.href, field, label, value, start, end, multiline,
        expires: Date.now() + REWRITE_TTL};
      rewriteExpiry = setTimeout(() => clearRewrite(id), REWRITE_TTL);
      return {id, label, text};
    },

    rewriteSource(id) {
      const target = currentRewrite(id);
      return target ? {text: target.value.slice(target.start, target.end), multiline: target.multiline} : null;
    },

    clearRewrite,

    checkRewrite(id, replacement, apply = false) {
      const target = currentRewrite(id);
      if (apply) clearRewrite(id);
      if (!target) return {error: "rewrite_stale"};
      if (typeof replacement !== "string" || !replacement.trim() || Array.from(replacement).length > REWRITE_LIMIT ||
          /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(replacement.replace(/\n/g, "")) ||
          (!target.multiline && replacement.includes("\n"))) return {error: "rewrite_format"};
      const next = target.value.slice(0, target.start) + replacement + target.value.slice(target.end);
      if (target.field.maxLength >= 0 && next.length > target.field.maxLength) return {error: "rewrite_format"};
      if (!apply) {
        target.proposed = replacement;
        return {ok: true};
      }
      if (replacement !== target.proposed) return {error: "rewrite_stale"};
      const prototype = target.multiline ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      // Write only the value of the reviewed native control. Do not synthesize
      // input/change/submit events, click any element, or run page scripts.
      Object.getOwnPropertyDescriptor(prototype, "value").set.call(target.field, next);
      return target.field.value === next ? {ok: true} : {error: "rewrite_not_retained"};
    },

    citation() {
      const url = citationUrl();
      if (!url) return {error: "citation_unavailable"};
      const field = document.activeElement;
      if (field && (field.type === "password" || field.isContentEditable ||
          (["INPUT", "TEXTAREA"].includes(field.tagName) &&
           (!ordinaryTypes.has(field.type) || privateHint.test([field.name, field.id, field.autocomplete,
             field.placeholder, field.getAttribute?.("aria-label")].join(" ")))))) {
        return {error: "selection_sensitive"};
      }
      const selected = this.selection(false);
      if (!selected?.text) return {error: "selection_empty"};
      citationSnapshot = {id: selected.id, href: location.href};
      const title = Array.from(document.title.trim() || url).slice(0, 300).join("");
      return {id: selected.id, record: {
        schema: "os.ming.browser.citation.v1",
        source: {url, title}, quote: {text: selected.text, truncated: selected.truncated}
      }};
    },

    matchesCitation(id) {
      return Boolean(citationSnapshot?.id === id && citationSnapshot.href === location.href);
    },

    selection(remember = true) {
      if (remember) selectionSnapshot = undefined;
      if (!["http:", "https:"].includes(location.protocol)) return null;
      const selected = globalThis.getSelection()?.toString().trim() || "";
      let text = "";
      let length = 0;
      for (const character of selected) {
        if (length === 2000) break;
        text += character;
        length++;
      }
      if (!text) return {text};
      const id = newId();
      if (remember) selectionSnapshot = {id, href: location.href};
      return {id, text, truncated: text.length < selected.length};
    },

    matchesSelection(id) {
      return Boolean(selectionSnapshot?.id === id && selectionSnapshot.href === location.href);
    },

    collect(includeFields) {
      const url = new URL(location.href);
      if (!['http:', 'https:'].includes(url.protocol)) return null;
      const main = document.querySelector("main, [role=main], article") || document.body;
      const fields = [];
      if (includeFields) {
        for (const element of document.querySelectorAll("input, textarea")) {
          if (fields.length >= 20) break;
          if (!editable(element) || element.value) continue;
          const label = fieldLabel(element);
          if (label) fields.push({element, label});
        }
      }
      snapshot = {id: newId(), href: location.href, fields};
      return {
        documentId,
        id: snapshot.id,
        title: document.title.slice(0, 300),
        description: (document.querySelector('meta[name="description"], meta[property="og:description"]')
          ?.content || "").slice(0, 1500),
        text: (main?.innerText || "").trim().slice(0, 14000),
        fields: fields.map(({label}, index) => ({index, label}))
      };
    },

    matches(id) {
      return Boolean(snapshot && snapshot.id === id && snapshot.href === location.href);
    },

    fill(id, index, value) {
      if (!this.matches(id)) return false;
      const field = snapshot.fields[index];
      snapshot = null;
      if (!field || !editable(field.element) || field.element.value || fieldLabel(field.element) !== field.label ||
          typeof value !== "string" || !value.trim() || value.length > 500 ||
          (field.element.maxLength >= 0 && value.length > field.element.maxLength)) return false;
      const prototype = field.element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype :
        HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(prototype, "value").set.call(field.element, value);
      field.element.dispatchEvent(new Event("input", {bubbles: true}));
      field.element.dispatchEvent(new Event("change", {bubbles: true}));
      return true;
    }
  };
})();
