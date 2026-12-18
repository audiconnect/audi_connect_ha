/* Common native DOM lifecycle for both Audi Connect panels. */
const DEFAULT_STYLESHEET = new URL("presentation.css", import.meta.url).href;

export function renderPanelContent(
  panel,
  html,
  stylesheet = DEFAULT_STYLESHEET,
) {
  if (!panel._panelContent) {
    const root = panel.shadowRoot;
    const doc = root.ownerDocument;
    const link = doc.createElement("link");
    const status = doc.createElement("p");
    const content = doc.createElement("div");
    link.rel = "stylesheet";
    link.href = stylesheet;
    status.className = "panel-load-status";
    status.setAttribute("role", "status");
    status.textContent = "Loading…";
    content.hidden = true;
    link.addEventListener("load", () => {
      status.hidden = true;
      content.hidden = false;
    });
    link.addEventListener("error", () => {
      content.hidden = true;
      status.hidden = false;
      status.textContent = "Unable to load Audi Connect. Reload the page.";
    });
    panel._panelContent = content;
    root.append(link, status, content);
  }
  panel._panelContent.innerHTML = html;
}
