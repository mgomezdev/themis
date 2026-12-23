// @vitest-environment node
/// <reference types="vite/client" />
// Consistency ratchets (docs/agent/styling.md): counts that may only go down.
//   - inline `style={{ … }}` blocks: layout/spacing/colour belong in app.css classes and the shared components (ui.tsx)
//   - literal `fontSize: 13`: sizes come from the type scale (`--fs-*` tokens / `.fs-*` classes)
//   - native `window.confirm(…)`: a destructive action confirms in place with `<ConfirmButton>` (ui.tsx)
// When you remove some, lower the budget to the new count (the "tight" test fails once it is 5 off); never raise one.
import { describe, expect, it } from 'vitest';

const sources = import.meta.glob<string>('./**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });
const isTest = (path: string) => /\.test\.tsx?$/.test(path) || path.startsWith('./test/');
const prod = Object.entries(sources).filter(([path]) => !isTest(path)).map(([, text]) => text);

const INLINE_STYLE = /style=\{\{/g;
const FONT_SIZE_LITERAL = /fontSize:\s*\d/g;
// window.confirm(anything), or a bare confirm( called with a string or template literal (not a local `confirm()` function)
const NATIVE_CONFIRM = /\bwindow\.confirm\(|(?<![.\w])confirm\(\s*['"`]/g;

const count = (texts: readonly string[], re: RegExp) => texts.reduce((n, t) => n + (t.match(re)?.length ?? 0), 0);

const BUDGETS = {
  inlineStyle: { re: INLINE_STYLE, budget: 1721 },
  fontSizeLiteral: { re: FONT_SIZE_LITERAL, budget: 335 },
  nativeConfirm: { re: NATIVE_CONFIRM, budget: 13 },
} as const;

describe('UI consistency ratchets', () => {
  for (const [name, { re, budget }] of Object.entries(BUDGETS)) {
    it(`${name} stays within its budget (${budget})`, () => {
      expect(count(prod, re)).toBeLessThanOrEqual(budget);
    });
    it(`${name} budget is tight: lower it when you remove some`, () => {
      expect(budget - count(prod, re)).toBeLessThan(5);
    });
  }

  it('can fail: each pattern counts what it should and nothing else', () => {
    expect(count(['<div style={{ flex: 1 }} /><b style={s} />'], INLINE_STYLE)).toBe(1);
    expect(count(["{ fontSize: 13, fontSize: 'var(--fs-sm)' }"], FONT_SIZE_LITERAL)).toBe(1);
    expect(count([
      "if (!window.confirm(msg)) return;",
      "if (!confirm('Delete?')) return;",
      "void confirm();",            // a component's own confirm() step
      "dialog.confirm('x')",       // a method on something else
    ], NATIVE_CONFIRM)).toBe(2);
  });
});
