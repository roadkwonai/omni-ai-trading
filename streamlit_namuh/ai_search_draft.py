"""Retain the native AI chat input draft when Streamlit remounts it."""
from __future__ import annotations

import streamlit as st


_BRIDGE = """<script>
(() => {
    const installed = Symbol.for("omni.ai-search.chat-draft");
    if (window[installed]) return;
    window[installed] = true;

    const prefixes = ["quick_liner", "api_liner"];
    const inputRoot = prefix => ".st-key-" + prefix + "_follow_up";
    const composerRoots = prefixes.map(inputRoot).join(", ");
    const drafts = new Map();
    const displayOnly = new WeakSet();
    const submitSelector = 'button[data-testid="stChatInputSubmitButton"]';
    const setValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
    let scheduled = false;

    const widget = element => prefixes.find(prefix => element.closest(inputRoot(prefix)));
    const inputFor = prefix => document.querySelector(inputRoot(prefix) + " textarea");

    function remember(event) {
        if (!(event.target instanceof HTMLTextAreaElement)) return;
        const key = widget(event.target);
        if (!key) return;
        if (event.target.value) drafts.set(key, event.target.value);
        else if (event.type === "input") drafts.delete(key);
    }

    function restore() {
        scheduled = false;
        for (const [key, draft] of drafts) {
            const input = inputFor(key);
            if (!input) continue;
            if (input.value && (!displayOnly.has(input) || input.value !== draft)) {
                if (input.value !== draft) drafts.set(key, input.value);
                displayOnly.delete(input);
                continue;
            }
            // Use the native setter so the React-controlled widget sees the change.
            setValue.call(input, draft);
            if (input.disabled) {
                displayOnly.add(input);
                continue;
            }
            displayOnly.delete(input);
            input.dispatchEvent(new Event("input", {bubbles: true}));
        }
    }

    function settle() {
        if (!drafts.size || scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => requestAnimationFrame(restore));
    }

    document.addEventListener("input", remember, true);
    document.addEventListener("focusout", remember, true);
    document.addEventListener("keydown", event => {
        if (!(event.target instanceof HTMLTextAreaElement) || event.key !== "Enter"
                || event.shiftKey || event.isComposing || event.keyCode === 229)
            return;
        const key = widget(event.target);
        if (!key || !event.target.value.trim()) return;
        const submit = event.target.closest(inputRoot(key)).querySelector(submitSelector);
        if (submit && !submit.disabled) drafts.delete(key);
    }, true);
    document.addEventListener("click", event => {
        if (!(event.target instanceof Element)) return;
        // The app can prefill the widget without a browser input or focus event.
        const settingsPrefix = prefixes.find(prefix =>
            event.target.closest(".st-key-" + prefix + "_provider_settings button"));
        if (settingsPrefix) {
            const input = inputFor(settingsPrefix);
            if (input?.value) drafts.set(settingsPrefix, input.value);
        }
        const submit = event.target.closest(submitSelector);
        if (submit && !submit.disabled) drafts.delete(widget(submit));
    }, true);

    new MutationObserver(records => {
        if (!drafts.size || scheduled) return;
        // Ignore updates from the dashboard's other controls and charts.
        const affectsComposer = records.some(record => {
            if (record.type === "attributes")
                return record.target instanceof HTMLTextAreaElement && widget(record.target);
            if (record.target instanceof Element && widget(record.target)) return true;
            return [...record.addedNodes].some(node =>
                node instanceof Element && (node.matches(composerRoots) || node.querySelector(composerRoots)));
        });
        if (affectsComposer) settle();
    }).observe(document.body, {
        subtree: true, childList: true, attributes: true, attributeFilter: ["disabled"],
    });
})();
</script>"""


def retain() -> None:
    st.html(_BRIDGE, unsafe_allow_javascript=True)
