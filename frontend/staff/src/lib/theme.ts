export type Theme = 'light' | 'dark';

// One key for all three apps: they share an origin, so a choice made in one
// carries over to the others.
const STORAGE_KEY = 'qna-theme';

export function getStoredTheme(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === 'light' || value === 'dark' ? value : null;
  } catch {
    return null;
  }
}

export function systemTheme(): Theme {
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

/** The theme in effect: the saved choice, otherwise the OS preference. */
export function resolveTheme(): Theme {
  return getStoredTheme() ?? systemTheme();
}

export function setTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Storage can be blocked (private mode); the choice then lasts until reload.
  }
}
