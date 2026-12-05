(() => {
  if (globalThis.mingPage) return;

  const ordinaryTypes = new Set(["text", "search"]);
  const privateHint = /(?:pass|secret|token|otp|verification|card|cvv|cvc|iban|account|email|phone|密码|验证码|银行卡|身份证|手机|邮箱)/i;
  const newId = () => Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
  const documentId = newId();
  let snapshot;
  let selectionSnapshot;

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

  globalThis.mingPage = {
    selection() {
      selectionSnapshot = undefined;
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
      selectionSnapshot = {id, href: location.href};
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
