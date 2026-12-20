import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LaminusTranslationsPage } from './LaminusTranslationsPage';
import { Reply, stubFetch } from '../test/fetchStub';
import { resetPluginStore } from '../api/plugins';

const SHIPPED = [
  { key: 'raft_first_layer_expansion', action: 'clamp', min: 0, note: 'Bambu -1 = auto' },
  { key: 'ensure_vertical_shell_thickness', action: 'map', values: { enabled: 'ensure_all' } },
];
const RULES = '/api/v1/plugins/laminus/translation-rules';

function routes(customized = false, rules: unknown[] = SHIPPED) {
  return {
    [`GET ${RULES}`]: { rules, defaults: SHIPPED, customized },
    'PUT /api/v1/plugins/laminus': { id: 'laminus' },
    'GET /api/v1/plugins': { plugins: [], selections: {} },
  };
}

const rows = () => screen.getAllByRole('row').slice(1);   // minus the header

describe('LaminusTranslationsPage', () => {
  afterEach(() => { resetPluginStore(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it('shows the rules in use with their details, and says they are the shipped defaults', async () => {
    stubFetch(routes());
    render(<LaminusTranslationsPage />);

    await screen.findByText('Using the shipped defaults.');
    expect(rows()).toHaveLength(2);
    expect(within(rows()[0]!).getByLabelText<HTMLInputElement>('Minimum').value).toBe('0');
    expect(within(rows()[1]!).getByLabelText<HTMLInputElement>('Value map').value).toBe('enabled=ensure_all');
    expect(screen.queryByRole('button', { name: 'Reset to defaults' })).toBeNull();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true);   // nothing changed yet
  });

  it('saves the whole edited list: an added map rule, a removed rule', async () => {
    const api = stubFetch(routes());
    const user = userEvent.setup();
    render(<LaminusTranslationsPage />);
    await screen.findByText('Using the shipped defaults.');

    await user.click(screen.getByRole('button', { name: 'Remove rule raft_first_layer_expansion' }));
    await user.click(screen.getByRole('button', { name: 'Add rule' }));
    const added = rows()[1]!;
    await user.type(within(added).getByLabelText('Setting key'), 'support_type');
    await user.selectOptions(within(added).getByRole('combobox'), 'map');
    await user.type(within(added).getByLabelText('Value map'), 'normal(auto)=normal(manual), tree=tree(auto)');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await screen.findByText('Saved');
    expect(api.to('PUT', '/api/v1/plugins/laminus')[0]!.body).toEqual({ settings: { translation_rules: [
      SHIPPED[1],
      { key: 'support_type', action: 'map', values: { 'normal(auto)': 'normal(manual)', tree: 'tree(auto)' } },
    ] } });
    expect(api.to('GET', RULES)).toHaveLength(2);   // reloaded after saving
  });

  it('resets customized rules to the defaults after confirming, by saving null', async () => {
    const api = stubFetch(routes(true, [{ key: 'k', action: 'drop' }]));
    const user = userEvent.setup();
    render(<LaminusTranslationsPage />);

    await user.click(await screen.findByRole('button', { name: 'Reset to defaults' }));
    expect(api.to('PUT', '/api/v1/plugins/laminus')).toHaveLength(0);   // asks in place first
    await user.click(screen.getByRole('button', { name: 'Reset' }));

    await screen.findByText('Defaults restored');
    expect(api.to('PUT', '/api/v1/plugins/laminus')[0]!.body).toEqual({ settings: { translation_rules: null } });
  });

  it('shows the server refusing an incomplete rule', async () => {
    stubFetch({ ...routes(), 'PUT /api/v1/plugins/laminus': new Reply(422, { detail: "clamp rule for 'k' needs min or max" }) });
    const user = userEvent.setup();
    render(<LaminusTranslationsPage />);
    await screen.findByText('Using the shipped defaults.');

    await user.click(screen.getByRole('button', { name: 'Add rule' }));
    await user.type(within(rows()[2]!).getByLabelText('Setting key'), 'k');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('needs min or max'));
  });

  it('keeps each row\'s own text when an earlier row is removed', async () => {
    stubFetch(routes());
    const user = userEvent.setup();
    render(<LaminusTranslationsPage />);
    await screen.findByText('Using the shipped defaults.');

    await user.click(screen.getByRole('button', { name: 'Remove rule raft_first_layer_expansion' }));

    expect(rows()).toHaveLength(1);
    expect(within(rows()[0]!).getByLabelText<HTMLInputElement>('Value map').value).toBe('enabled=ensure_all');
  });

  it('takes negative and decimal bounds as typed, drops fields of a previous action, and refuses a non-number', async () => {
    const api = stubFetch(routes(false, []));
    const user = userEvent.setup();
    render(<LaminusTranslationsPage />);
    await screen.findByText('Using the shipped defaults.');

    await user.click(screen.getByRole('button', { name: 'Add rule' }));
    const row = rows()[0]!;
    await user.type(within(row).getByLabelText('Setting key'), 'k');
    await user.selectOptions(within(row).getByRole('combobox'), 'rename');
    await user.type(within(row).getByLabelText('Rename to'), 'stale');
    await user.selectOptions(within(row).getByRole('combobox'), 'clamp');
    await user.type(within(row).getByLabelText('Minimum'), '-1');
    await user.type(within(row).getByLabelText('Maximum'), 'x');
    expect(within(row).getByLabelText<HTMLInputElement>('Minimum').value).toBe('-1');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.getByRole('alert').textContent).toContain('must be numbers');
    expect(api.to('PUT', '/api/v1/plugins/laminus')).toHaveLength(0);

    await user.clear(within(row).getByLabelText('Maximum'));
    await user.type(within(row).getByLabelText('Maximum'), '0.5');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved');
    expect(api.to('PUT', '/api/v1/plugins/laminus')[0]!.body).toEqual({ settings: { translation_rules: [
      { key: 'k', action: 'clamp', min: -1, max: 0.5 },
    ] } });
  });
});
