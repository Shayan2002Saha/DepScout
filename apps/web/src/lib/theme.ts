// The theme (DS-89): dark by default, light on request, remembered in this browser only (a
// preference, nothing personal). Set on <html> as data-theme, before the first render.
export type Theme = "dark" | "light";
const KEY = "depscout-theme";

export function storedTheme(): Theme {
  try {
    return window.localStorage.getItem(KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  try {
    window.localStorage.setItem(KEY, theme);
  } catch {
    // storage unavailable (private mode): the choice lasts for this page only
  }
}
