import type { Config } from 'tailwindcss';

// Semantic colour tokens. The values live in src/index.css as CSS variables, one
// set per theme. The default palette is replaced (not extended), so a raw
// utility such as text-slate-100 compiles to nothing: components must use these.
const token = (name: string) => `rgb(var(--color-${name}) / <alpha-value>)`;

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    colors: {
      transparent: 'transparent',
      current: 'currentColor',
      canvas: token('canvas'),
      surface: {
        DEFAULT: token('surface'),
        muted: token('surface-muted'),
        hover: token('surface-hover'),
      },
      line: { DEFAULT: token('line'), input: token('line-input') },
      fg: { DEFAULT: token('fg'), muted: token('fg-muted'), subtle: token('fg-subtle') },
      accent: {
        DEFAULT: token('accent'),
        hover: token('accent-hover'),
        fg: token('accent-fg'),
        text: token('accent-text'),
        soft: token('accent-soft'),
        'soft-fg': token('accent-soft-fg'),
      },
      success: {
        DEFAULT: token('success'),
        soft: token('success-soft'),
        'soft-fg': token('success-soft-fg'),
        text: token('success-text'),
      },
      warning: {
        soft: token('warning-soft'),
        'soft-fg': token('warning-soft-fg'),
        text: token('warning-text'),
      },
      danger: {
        DEFAULT: token('danger'),
        hover: token('danger-hover'),
        fg: token('danger-fg'),
        text: token('danger-text'),
      },
      ring: token('ring'),
    },
    extend: {
      boxShadow: { card: 'var(--shadow-card)' },
      fontFamily: {
        sans: ['-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'Roboto', 'Helvetica', 'Arial', 'sans-serif'],
      },
    },
  },
  plugins: [],
} satisfies Config;
