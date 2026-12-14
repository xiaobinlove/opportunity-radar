export interface ListReturnContext {
  returnUrl: string;
  returnLabel: string;
  anchorAttr: "data-opp-id" | "data-theme-id";
  anchorId: string;
  scrollY: number;
  savedAt: number;
}

const RETURN_CTX_KEY = "radar:return-context";
const RESTORE_PREFIX = "radar:restore:";
const MAX_AGE_MS = 30 * 60 * 1000;

export function getCurrentRelativeUrl(): string {
  if (typeof window === "undefined") return "/";
  return `${window.location.pathname}${window.location.search}`;
}

export function saveListReturnContext(
  ctx: Omit<ListReturnContext, "savedAt">
): void {
  if (typeof window === "undefined") return;
  const payload: ListReturnContext = {
    ...ctx,
    savedAt: Date.now(),
  };
  try {
    window.sessionStorage.setItem(RETURN_CTX_KEY, JSON.stringify(payload));
    window.sessionStorage.setItem(
      `${RESTORE_PREFIX}${ctx.returnUrl}`,
      JSON.stringify(payload)
    );
  } catch {
    // Ignore storage quota or private mode failures
  }
}

export function readListReturnContext(
  allowedPrefixes: string[]
): ListReturnContext | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(RETURN_CTX_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as ListReturnContext;
    if (!parsed?.returnUrl || !parsed.returnUrl.startsWith("/") || parsed.returnUrl.startsWith("//")) {
      return null;
    }
    if (Date.now() - Number(parsed.savedAt || 0) > MAX_AGE_MS) {
      return null;
    }
    const matches = allowedPrefixes.some(
      (prefix) =>
        parsed.returnUrl === prefix ||
        parsed.returnUrl.startsWith(`${prefix}?`) ||
        parsed.returnUrl.startsWith(`${prefix}/`)
    );
    return matches ? parsed : null;
  } catch {
    return null;
  }
}

export function clearPendingRestores(): void {
  if (typeof window === "undefined") return;
  try {
    const keysToDelete: string[] = [];
    for (let i = 0; i < window.sessionStorage.length; i += 1) {
      const k = window.sessionStorage.key(i);
      if (k && (k === RETURN_CTX_KEY || k.startsWith(RESTORE_PREFIX))) {
        keysToDelete.push(k);
      }
    }
    for (const k of keysToDelete) {
      window.sessionStorage.removeItem(k);
    }
  } catch {
    // Ignore storage errors
  }
}

export function restoreListScrollAnchor(
  currentUrl: string,
  onHighlight?: (id: string) => void
): boolean {
  if (typeof window === "undefined") return false;
  const key = `${RESTORE_PREFIX}${currentUrl}`;
  let ctx: ListReturnContext | null = null;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return false;
    window.sessionStorage.removeItem(key);
    ctx = JSON.parse(raw) as ListReturnContext;
  } catch {
    return false;
  }
  if (!ctx || Date.now() - Number(ctx.savedAt || 0) > MAX_AGE_MS) {
    return false;
  }

  const runScroll = () => {
    const attrSelector = `[${ctx!.anchorAttr}="${ctx!.anchorId.replace(/"/g, '\\"')}"]`;
    const el = document.querySelector<HTMLElement>(attrSelector);
    if (el) {
      el.scrollIntoView({ block: "center", behavior: "auto" });
      if (onHighlight) {
        onHighlight(ctx!.anchorId);
      }
      return;
    }
    if (ctx && ctx.scrollY > 0) {
      window.scrollTo({ top: ctx.scrollY, behavior: "auto" });
    }
  };

  window.requestAnimationFrame(() => {
    window.requestAnimationFrame(runScroll);
  });
  return true;
}
