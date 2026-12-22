import { useCallback, useEffect, useState } from 'react';
import { getStoredTheme, resolveTheme, setTheme, type Theme } from './theme';

export function useTheme(): { theme: Theme; toggle: () => void } {
  const [theme, setThemeState] = useState<Theme>(resolveTheme);

  useEffect(() => {
    // Follow the OS while the user has not chosen, and follow a choice made in
    // another tab or app.
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const sync = () => setThemeState(resolveTheme());
    const onStorage = (event: StorageEvent) => {
      if (event.key === 'qna-theme') {
        const stored = getStoredTheme();
        if (stored) document.documentElement.dataset.theme = stored;
        sync();
      }
    };
    media.addEventListener('change', sync);
    window.addEventListener('storage', onStorage);
    return () => {
      media.removeEventListener('change', sync);
      window.removeEventListener('storage', onStorage);
    };
  }, []);

  const toggle = useCallback(() => {
    const next: Theme = resolveTheme() === 'dark' ? 'light' : 'dark';
    setTheme(next);
    setThemeState(next);
  }, []);

  return { theme, toggle };
}
